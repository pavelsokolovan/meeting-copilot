"""WASAPI loopback device discovery and selection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Protocol


class DeviceError(Exception):
    """An actionable audio-device discovery or selection error."""


@dataclass(frozen=True, slots=True)
class LoopbackDevice:
    index: int
    name: str
    host_api: str
    input_channels: int
    sample_rate: float
    is_default: bool = False


class AudioDeviceAdapter(Protocol):
    def enumerate_loopback(self) -> list[LoopbackDevice]: ...
    def close(self) -> None: ...


class PyAudioWPatchAdapter:
    """Lazy PyAudioWPatch adapter; native initialization occurs only on use."""

    def __init__(self) -> None:
        try:
            import pyaudiowpatch as pyaudio
        except ImportError as exc:
            raise DeviceError(
                "PyAudioWPatch is unavailable. On Windows install it with "
                'python -m pip install -e ".[audio]"'
            ) from exc

        try:
            self._pyaudio = pyaudio.PyAudio()
        except Exception as exc:
            raise DeviceError(f"Could not initialize PortAudio: {exc}") from exc
        self._module = pyaudio

    @property
    def module(self):
        return self._module

    def enumerate_loopback(self) -> list[LoopbackDevice]:
        try:
            default = self._pyaudio.get_default_wasapi_loopback()
            default_index = int(default["index"])
            devices: list[LoopbackDevice] = []
            for info in self._pyaudio.get_loopback_device_info_generator():
                host_api_index = int(info["hostApi"])
                try:
                    host_api = str(
                        self._pyaudio.get_host_api_info_by_index(host_api_index)[
                            "name"
                        ]
                    )
                except Exception:
                    host_api = "WASAPI"
                index = int(info["index"])
                devices.append(
                    LoopbackDevice(
                        index=index,
                        name=str(info["name"]),
                        host_api=host_api,
                        input_channels=int(info["maxInputChannels"]),
                        sample_rate=float(info["defaultSampleRate"]),
                        is_default=index == default_index,
                    )
                )
            return devices
        except Exception as exc:
            raise DeviceError(f"Could not enumerate WASAPI loopback devices: {exc}") from exc

    def close(self) -> None:
        pyaudio = getattr(self, "_pyaudio", None)
        if pyaudio is not None:
            try:
                pyaudio.terminate()
            finally:
                self._pyaudio = None


def enumerate_devices(adapter: AudioDeviceAdapter | None = None) -> list[LoopbackDevice]:
    selected = PyAudioWPatchAdapter() if adapter is None else adapter
    try:
        devices = selected.enumerate_loopback()
        if not devices:
            raise DeviceError(
                "No WASAPI loopback devices were found. Select an active "
                "Windows output device and try again."
            )
        return devices
    finally:
        selected.close()


def resolve_loopback_device(
    devices: Iterable[LoopbackDevice],
    selection: str,
) -> LoopbackDevice:
    device_list = list(devices)
    if not device_list:
        raise DeviceError("No WASAPI loopback devices are available")

    if selection.lower() == "default":
        matches = [device for device in device_list if device.is_default]
        if len(matches) != 1:
            raise DeviceError(
                "Could not resolve exactly one default WASAPI loopback device"
            )
        return matches[0]

    matches = [device for device in device_list if device.name == selection]
    if not matches:
        raise DeviceError(
            f"Configured audio output device {selection!r} was not found. "
            "Run python tools/list_devices.py to see exact device names."
        )
    if len(matches) > 1:
        raise DeviceError(
            f"Configured device name {selection!r} matches multiple loopback "
            "devices; change config.toml to an exact unambiguous name."
        )
    return matches[0]
