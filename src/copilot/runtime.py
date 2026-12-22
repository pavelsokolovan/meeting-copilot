"""Thread-safe facade for the headless asyncio session runtime."""

from __future__ import annotations

import asyncio
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from collections.abc import Callable
import logging
from pathlib import Path
import threading
import time
from typing import Literal

from .config import AppConfig
from .event_bus import EventBus
from .events import ErrorEvent, SessionCleared, StatusChanged
from .llm.prompts import PromptError, load_prompt
from .llm.session_context import ContextDocument, SessionContext
from .session import ListeningSession


_logger = logging.getLogger("copilot.runtime")


class CoreRuntime:
    """Run all session work on a dedicated asyncio thread."""

    def __init__(
        self,
        config: AppConfig,
        config_path: str | Path,
        event_bus: EventBus,
        session_context: SessionContext | None = None,
        *,
        audio_source_factory: Callable | None = None,
        manager_factory: Callable | None = None,
        client_factory: Callable | None = None,
        device_enumerator: Callable | None = None,
        session_factory: Callable[..., ListeningSession] = ListeningSession,
        start_timeout_s: float = 45.0,
    ) -> None:
        self.config = config
        self.config_path = str(config_path)
        self.event_bus = event_bus
        self.session_context = session_context or SessionContext()
        self._session_options = {
            "audio_source_factory": audio_source_factory,
            "manager_factory": manager_factory,
            "client_factory": client_factory,
        }
        if device_enumerator is not None:
            self._session_options["device_enumerator"] = device_enumerator
        self._session_factory = session_factory
        self.start_timeout_s = max(5.0, start_timeout_s)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._session: ListeningSession | None = None
        self._command_lock: asyncio.Lock | None = None
        self._state_lock = threading.RLock()

    def start_thread(self) -> bool:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._ready.clear()
            _logger.info("Core event loop thread starting")
            self._thread = threading.Thread(
                target=self._run_loop,
                name="meeting-copilot-core",
                daemon=True,
            )
            self._thread.start()
        if not self._ready.wait(5):
            _logger.error("Core event loop did not start in time")
            return False
        return self._loop is not None and self._loop.is_running()

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._command_lock = asyncio.Lock()
        loop.call_soon(self._ready.set)
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()
            self._loop = None

    def _submit(self, coroutine) -> Future:
        loop = self._loop
        if loop is None or not loop.is_running():
            coroutine.close()
            future: Future = Future()
            future.set_exception(RuntimeError("Core runtime is not running."))
            return future
        try:
            return asyncio.run_coroutine_threadsafe(coroutine, loop)
        except RuntimeError as error:
            coroutine.close()
            future = Future()
            future.set_exception(error)
            return future

    def _set_session(self, session: ListeningSession | None) -> None:
        with self._state_lock:
            self._session = session

    def start_listening(
        self,
        *,
        transcript_enabled: bool | None = None,
        transcript_folder: str = "",
        mic_mode: str | None = None,
    ) -> Future:
        return self._submit(
            self._start_listening(
                transcript_enabled,
                transcript_folder,
                mic_mode,
            )
        )

    async def _start_listening(
        self,
        transcript_enabled: bool | None = None,
        transcript_folder: str = "",
        mic_mode: str | None = None,
    ) -> None:
        if self._command_lock is None:
            raise RuntimeError("Core runtime is not initialized.")
        started = time.monotonic()
        async with self._command_lock:
            if self._session is not None and self._session.manager is not None:
                return
            _logger.info("Listening start requested")
            self._set_session(None)
            transcript_options = {}
            if transcript_enabled is not None:
                transcript_options["transcript_enabled"] = transcript_enabled
            if transcript_folder:
                transcript_options["transcript_folder"] = transcript_folder
            if mic_mode is not None:
                transcript_options["mic_mode"] = mic_mode
            session = self._session_factory(
                self.config,
                self.config_path,
                self.event_bus,
                self.session_context,
                **transcript_options,
                **self._session_options,
            )
            self._set_session(session)
            try:
                await asyncio.wait_for(
                    session.start(),
                    timeout=self.start_timeout_s,
                )
                _logger.info(
                    "Listening start completed duration_s=%.3f",
                    time.monotonic() - started,
                )
            except asyncio.TimeoutError:
                _logger.error(
                    "Listening start timed out duration_s=%.3f phase=%s",
                    time.monotonic() - started,
                    getattr(session, "startup_phase", "unknown"),
                )
                if self._session is session:
                    try:
                        await asyncio.wait_for(session.abort(), timeout=5.0)
                    except Exception as cleanup_error:
                        _logger.error(
                            "Timed-out startup cleanup failed class=%s",
                            type(cleanup_error).__name__,
                        )
                self._set_session(None)
                raise
            except Exception as error:
                _logger.error(
                    "Listening start failed duration_s=%.3f phase=%s class=%s",
                    time.monotonic() - started,
                    getattr(session, "startup_phase", "unknown"),
                    type(error).__name__,
                )
                if self._session is session:
                    try:
                        await asyncio.wait_for(session.abort(), timeout=5.0)
                    except Exception as cleanup_error:
                        _logger.error(
                            "Failed startup cleanup failed class=%s",
                            type(cleanup_error).__name__,
                        )
                self._set_session(None)
                raise

    def cancel_start_listening(self) -> Future:
        """Cancel an in-progress listener start and return the runtime to idle."""
        return self._submit(self._cancel_start_listening())

    def restart_listening(self) -> Future:
        """Cancel a stuck start and immediately begin a new listening session."""
        return self._submit(self._restart_listening())

    async def _restart_listening(self) -> None:
        await self._cancel_start_listening()
        await self._start_listening()

    async def _cancel_start_listening(self) -> bool:
        session = self._session
        if session is None:
            return False
        self._set_session(None)
        try:
            await asyncio.wait_for(session.abort(), timeout=5.0)
        except Exception:
            _logger.warning("Listening startup cancellation did not complete cleanly")
        self.event_bus.publish(
            StatusChanged("session", "idle", "Listening start cancelled")
        )
        return True

    def stop_listening(self) -> Future:
        return self._submit(self._stop_listening())

    async def _stop_listening(self) -> None:
        if self._command_lock is None:
            return
        async with self._command_lock:
            session = self._session
            if session is None:
                return
            await session.stop()
            if self._session is session:
                self._set_session(None)

    def clear_session(self) -> Future:
        return self._submit(self._clear_session())

    async def _clear_session(self) -> None:
        if self._command_lock is None:
            raise RuntimeError("Core runtime is not initialized.")
        async with self._command_lock:
            session = self._session
            if session is None:
                self.session_context.clear()
            else:
                session.clear_session()
            self.event_bus.publish(SessionCleared())

    def restart(
        self,
        language: str | None = None,
        config: AppConfig | None = None,
    ) -> Future:
        return self._submit(self._restart(language, config))

    async def _restart(
        self,
        language: str | None,
        config: AppConfig | None,
    ) -> None:
        if self._command_lock is None:
            raise RuntimeError("Core runtime is not initialized.")
        async with self._command_lock:
            session = self._session
            if session is not None:
                await session.stop()
                self._set_session(None)
            if config is not None:
                self.config = config
            elif language is not None:
                self.config = self.config.model_copy(
                    update={
                        "stt": self.config.stt.model_copy(
                            update={"language": language}
                        )
                    }
                )
            new_session = self._session_factory(
                self.config,
                self.config_path,
                self.event_bus,
                self.session_context,
                **self._session_options,
            )
            self._set_session(new_session)
            try:
                await new_session.start()
            except Exception:
                self._set_session(None)
                raise

    def pause(self) -> Future:
        return self._submit(self._pause())

    async def _pause(self) -> bool:
        if self._session is not None:
            return self._session.pause()
        return False

    def resume(self) -> Future:
        return self._submit(self._resume())

    async def _resume(self) -> bool:
        if self._session is not None:
            return self._session.resume()
        return False

    def start_voice(self) -> Future:
        return self._submit(self._start_voice())

    async def _start_voice(self) -> bool:
        return bool(self._session and self._session.start_voice())

    def stop_voice(self) -> Future:
        async def stop() -> None:
            if self._session is not None:
                self._session.stop_voice()

        return self._submit(stop())

    def toggle_mic_muted(self) -> Future:
        async def toggle() -> bool:
            session = self._session
            return bool(session and session.toggle_mic_muted())

        return self._submit(toggle())

    def set_mic_mode(self, mode: str) -> Future:
        async def update() -> bool:
            session = self._session
            if session is None:
                return False
            return await session.set_mic_mode(mode)

        return self._submit(update())

    def set_transcript_enabled(self, enabled: bool, folder: str = "") -> Future:
        async def update() -> bool:
            session = self._session
            return bool(
                session
                and session.set_transcript_enabled(enabled, folder)
            )

        return self._submit(update())

    def retry_transcript(self) -> Future:
        async def retry() -> bool:
            session = self._session
            return bool(session and session.retry_transcript())

        return self._submit(retry())

    def force_answer(self) -> Future:
        async def force() -> bool:
            session = self._session
            return bool(session and session.aggregator and session.aggregator.trigger_manual())

        return self._submit(force())

    def cancel_answer(self, question_id: str | int | None = None) -> Future:
        return self._submit(self._cancel_answer(question_id))

    async def _cancel_answer(self, question_id: str | int | None) -> bool:
        if self._session is not None and self._session.service is not None:
            return self._session.service.cancel(question_id)
        return False

    def regenerate(
        self,
        style: Literal["same", "shorter", "longer"] = "same",
        question_id: str | int | None = None,
    ) -> Future:
        async def regenerate_answer() -> bool:
            session = self._session
            if session is None or session.service is None:
                return False
            return session.service.regenerate(style, question_id)

        return self._submit(regenerate_answer())

    def set_mode(self, mode: str) -> None:
        self._dispatch(self._set_mode(mode))

    def refresh_llm(self) -> Future:
        return self._submit(self._refresh_llm())

    async def _refresh_llm(self) -> bool:
        if self._command_lock is None:
            return False
        async with self._command_lock:
            session = self._session
            if session is None:
                return False
            return await session.refresh_answer_service()

    async def _set_mode(self, mode: str) -> None:
        if mode not in {
            "meeting_copilot",
            "sales",
            "language_helper",
            "interview_practice",
            "notes",
        }:
            self.event_bus.publish(ErrorEvent("llm", "Unsupported answer mode.", True))
            return
        try:
            prompt = load_prompt(self.config_path, mode)
            self.config = self.config.model_copy(
                update={
                    "llm": self.config.llm.model_copy(update={"mode": mode})
                }
            )
            if self._session is not None and self._session.service is not None:
                self._session.service.set_prompt(prompt)
        except (PromptError, ValueError) as error:
            self.event_bus.publish(ErrorEvent("llm", str(error), True))

    def set_documents(self, documents: tuple[ContextDocument, ...]) -> None:
        self._dispatch(self._set_documents(tuple(documents)))

    async def _set_documents(self, documents: tuple[ContextDocument, ...]) -> None:
        if self._session is not None:
            self._session.set_documents(documents)

    def switch_backend(self, target: str) -> Future:
        async def switch() -> None:
            session = self._session
            if session is None or session.manager is None:
                return
            try:
                await session.manager.switch_backend(target)
            except Exception as error:
                self.event_bus.publish(
                    ErrorEvent(
                        "stt",
                        f"Could not switch STT backend ({type(error).__name__}).",
                        True,
                    )
                )
                raise

        return self._submit(switch())

    def list_devices(self) -> Future:
        async def list_loopback_devices():
            from .audio.devices import enumerate_devices

            return await asyncio.to_thread(enumerate_devices)

        return self._submit(list_loopback_devices())

    def active_backend(self) -> str | None:
        with self._state_lock:
            session = self._session
            manager = session.manager if session is not None else None
            return manager.active_backend if manager is not None else None

    def manual_aggregator(self):
        with self._state_lock:
            session = self._session
            return session.aggregator if session is not None else None

    def answer_service(self):
        with self._state_lock:
            session = self._session
            return session.service if session is not None else None

    def shutdown(self, timeout_s: float = 5) -> bool:
        started = time.monotonic()
        deadline = time.monotonic() + max(0.0, timeout_s)
        loop = self._loop
        thread = self._thread
        if loop is None or thread is None:
            return True
        abort_completed = True
        if loop.is_running():
            future = asyncio.run_coroutine_threadsafe(self._abort_session(), loop)
            try:
                future.result(timeout=max(0.0, deadline - time.monotonic()))
            except FutureTimeoutError:
                abort_completed = False
                future.cancel()
            except Exception:
                abort_completed = False
            loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=max(0.0, deadline - time.monotonic()))
        exited = abort_completed and not thread.is_alive()
        if not exited:
            _logger.warning(
                "Core shutdown duration_s=%.3f",
                time.monotonic() - started,
            )
        self._thread = None if exited else thread
        return exited

    async def _abort_session(self) -> None:
        session = self._session
        self._set_session(None)
        if session is not None:
            await session.abort()

    def _dispatch(self, coroutine) -> None:
        loop = self._loop
        if loop is None or not loop.is_running():
            coroutine.close()
            return
        try:
            asyncio.run_coroutine_threadsafe(coroutine, loop)
        except RuntimeError:
            coroutine.close()
