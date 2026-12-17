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
    def enumerate_input(self) -> list[LoopbackDevice]: ...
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

    def enumerate_input(self) -> list[LoopbackDevice]:
        try:
            wasapi = self._pyaudio.get_host_api_info_by_type(
                self._module.paWASAPI
            )
            host_api_index = int(wasapi["index"])
            default_index = int(wasapi["defaultInputDevice"])
            devices: list[LoopbackDevice] = []
            for device_index in range(int(wasapi["deviceCount"])):
                info = self._pyaudio.get_device_info_by_host_api_device_index(
                    host_api_index,
                    device_index,
                )
                if int(info["maxInputChannels"]) <= 0:
                    continue
                if bool(info.get("isLoopbackDevice", False)):
                    continue
                index = int(info["index"])
                devices.append(
                    LoopbackDevice(
                        index=index,
                        name=str(info["name"]),
                        host_api=str(wasapi["name"]),
                        input_channels=int(info["maxInputChannels"]),
                        sample_rate=float(info["defaultSampleRate"]),
                        is_default=index == default_index,
                    )
                )
            return devices
        except Exception as exc:
            raise DeviceError(
                f"Could not enumerate WASAPI input devices: {exc}"
            ) from exc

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


def enumerate_input_devices(
    adapter: AudioDeviceAdapter | None = None,
) -> list[LoopbackDevice]:
    selected = PyAudioWPatchAdapter() if adapter is None else adapter
    try:
        devices = selected.enumerate_input()
        if not devices:
            raise DeviceError(
                "No WASAPI input devices were found. Enable a microphone in "
                "Windows and try again."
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


def resolve_input_device(
    devices: Iterable[LoopbackDevice],
    selection: str,
) -> LoopbackDevice:
    device_list = list(devices)
    if not device_list:
        raise DeviceError("No WASAPI input devices are available")

    if selection.lower() == "default":
        matches = [device for device in device_list if device.is_default]
        if len(matches) != 1:
            raise DeviceError(
                "Could not resolve exactly one default WASAPI input device"
            )
        return matches[0]

    matches = [device for device in device_list if device.name == selection]
    if not matches:
        raise DeviceError(
            f"Configured microphone device {selection!r} was not found. "
            "Run python tools/list_devices.py to see exact device names."
        )
    if len(matches) > 1:
        raise DeviceError(
            f"Configured device name {selection!r} matches multiple input "
            "devices; change config.toml to an exact unambiguous name."
        )
    return matches[0]
