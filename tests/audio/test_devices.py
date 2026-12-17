import pytest

from copilot.audio.devices import (
    DeviceError,
    LoopbackDevice,
    enumerate_devices,
    enumerate_input_devices,
    resolve_input_device,
    resolve_loopback_device,
)


class FakeAdapter:
    def __init__(self, devices):
        self.devices = devices
        self.closed = False

    def enumerate_loopback(self):
        return self.devices

    def enumerate_input(self):
        return self.devices

    def close(self):
        self.closed = True


def make_device(index, name, *, default=False):
    return LoopbackDevice(
        index=index,
        name=name,
        host_api="WASAPI",
        input_channels=2,
        sample_rate=48_000,
        is_default=default,
    )


def test_enumerate_empty():
    with pytest.raises(DeviceError, match="No WASAPI"):
        enumerate_devices(FakeAdapter([]))


def test_enumeration_adapter_cleanup():
    adapter = FakeAdapter([make_device(1, "Speakers", default=True)])
    devices = enumerate_devices(adapter)
    assert devices == adapter.devices
    assert adapter.closed


def test_default_resolution():
    devices = [
        make_device(1, "Speakers", default=True),
        make_device(2, "Headphones"),
    ]
    assert resolve_loopback_device(devices, "default").index == 1


def test_exact_name_resolution():
    devices = [make_device(1, "Headphones")]
    assert resolve_loopback_device(devices, "Headphones").index == 1


def test_missing_name_is_actionable():
    with pytest.raises(DeviceError, match="not found"):
        resolve_loopback_device([make_device(1, "Speakers")], "Missing")


def test_ambiguous_name_is_rejected():
    devices = [make_device(1, "USB"), make_device(2, "USB")]
    with pytest.raises(DeviceError, match="multiple"):
        resolve_loopback_device(devices, "USB")


def test_input_enumeration_and_default_resolution():
    adapter = FakeAdapter(
        [make_device(7, "Headset Microphone", default=True)]
    )

    assert enumerate_input_devices(adapter) == adapter.devices
    assert adapter.closed
    assert resolve_input_device(adapter.devices, "default").index == 7


def test_missing_input_device_names_the_selection():
    with pytest.raises(DeviceError, match="Missing microphone"):
        resolve_input_device(
            [make_device(1, "Headset")], "Missing microphone"
        )
