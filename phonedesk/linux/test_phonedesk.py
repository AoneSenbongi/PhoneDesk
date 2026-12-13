import unittest
from unittest.mock import Mock

from phonedesk_linux import Mirror, usb_devices


class UsbDevicesTests(unittest.TestCase):
    def test_detects_usb_with_both_adb_backends(self):
        output = """List of devices attached
ABC device usb:1-2 model:Pixel_8 transport_id:1
DEF device model:Other transport_id:2
10.0.0.2:5555 device model:Network transport_id:3
adb-ABC-example._adb-tls-connect._tcp device transport_id:4
emulator-5554 device transport_id:5
"""
        self.assertEqual(usb_devices(output), {
            "ABC": ("Pixel 8", "device"),
            "DEF": ("Other", "device"),
        })

    def test_preserves_authorization_and_permission_states(self):
        self.assertEqual(usb_devices(
            "ABC unauthorized usb:1-1\nDEF offline usb:1-2\nGHI no permissions\n"
        ), {
            "ABC": ("ABC", "unauthorized"),
            "DEF": ("DEF", "offline"),
            "GHI": ("GHI", "no permissions"),
        })


class MirrorTests(unittest.TestCase):
    def setUp(self):
        self.process = Mock()
        self.process.poll.return_value = None
        self.launch = Mock(return_value=self.process)
        self.mirror = Mirror(self.launch)
        self.devices = {"ABC": ("Phone", "device")}

    def test_close_suppresses_reopen_until_unplug(self):
        self.mirror.refresh(self.devices)
        self.assertEqual(self.mirror.serial, "ABC")
        self.process.poll.return_value = 0
        self.mirror.refresh(self.devices)
        self.mirror.refresh(self.devices)
        self.launch.assert_called_once_with("ABC")
        self.mirror.refresh({})
        self.process.poll.return_value = None
        self.mirror.refresh(self.devices)
        self.assertEqual(self.launch.call_count, 2)

    def test_unauthorized_device_is_not_started(self):
        self.mirror.refresh({"ABC": ("Phone", "unauthorized")})
        self.launch.assert_not_called()
        self.mirror.refresh(self.devices)
        self.launch.assert_called_once_with("ABC")

    def test_adb_failure_does_not_start_a_session_from_a_stale_list(self):
        self.mirror.refresh(self.devices, allow_start=False)
        self.launch.assert_not_called()
        self.mirror.refresh(self.devices)
        self.launch.assert_called_once_with("ABC")

    def test_offline_device_can_reopen_after_reconnecting(self):
        self.mirror.refresh(self.devices)
        offline = {"ABC": ("Phone", "offline")}
        self.mirror.refresh(offline)
        self.process.terminate.assert_called_once()
        self.process.poll.return_value = 0
        self.mirror.refresh(offline)
        self.process.poll.return_value = None
        self.mirror.refresh(self.devices)
        self.assertEqual(self.launch.call_count, 2)

    def test_manual_switch_stops_old_mirror_before_starting_new_one(self):
        other = Mock()
        other.poll.return_value = None
        self.launch.side_effect = [self.process, other]
        devices = {**self.devices, "DEF": ("Second phone", "device")}
        self.mirror.refresh(devices)
        self.mirror.open("DEF")
        self.process.terminate.assert_called_once()
        self.launch.assert_called_once_with("ABC")
        self.process.poll.return_value = 0
        self.mirror.refresh(devices)
        self.launch.assert_called_with("DEF")
        self.assertEqual(self.mirror.serial, "DEF")

    def test_failed_launch_can_be_retried_manually(self):
        self.launch.side_effect = [FileNotFoundError("scrcpy"), self.process]
        self.mirror.refresh(self.devices)
        self.mirror.refresh(self.devices)
        self.launch.assert_called_once_with("ABC")
        self.assertIn("scrcpy", self.mirror.error)
        self.mirror.open("ABC")
        self.assertEqual(self.mirror.serial, "ABC")
        self.assertEqual(self.mirror.error, "")


if __name__ == "__main__":
    unittest.main()
