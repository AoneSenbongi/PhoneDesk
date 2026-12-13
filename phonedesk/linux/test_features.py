# SPDX-License-Identifier: Apache-2.0
import asyncio
import base64
import importlib.util
import unittest
from unittest.mock import patch, Mock

from device_controls import connect_wifi, display_ids, endpoint, set_tethering
from pc_view import authorized, create_app, input_command, shared_page


class DeviceControlsTests(unittest.TestCase):
    def test_pair_then_connect(self):
        adb = Mock(side_effect=["Successfully paired", "connected to 192.168.1.1:5555"])
        connect_wifi(adb, "192.168.1.1:5555", "[fe80::1]:6256", "123456")
        self.assertEqual([call.args for call in adb.call_args_list], [
            ("pair", "[fe80::1]:6256", "123456"), ("connect", "192.168.1.1:5555"),
        ])

    def test_reject_options_and_false_success(self):
        with self.assertRaises(ValueError):
            endpoint("--help:22")
        with self.assertRaises(ValueError):
            endpoint("127.0.0.1:65536")
        adb = Mock(return_value="failed to connect to 127.0.0.1:5555")
        with self.assertRaises(RuntimeError):
            connect_wifi(adb, "127.0.0.1:5555", "", "")

    def test_display_list_from_scrcpy(self):
        text = "List of displays:\n    --display-id=0    (1080x2400)\n    --display-id=4    (1080x1200)"
        self.assertEqual(display_ids(text), [0, 4])

    def test_tethering_keeps_adb_function(self):
        for current, expected in [("mtp,adb", "rndis,adb"), ("rndis,adb", "mtp,adb")]:
            with self.subTest(current=current):
                adb = Mock(return_value=current)
                set_tethering(adb, "USB123")
                adb.assert_called_with("-s", "USB123", "shell", "svc", "usb", "setFunctions", expected)


class PcViewTests(unittest.TestCase):
    def test_existing_app_page_and_protocol(self):
        page = shared_page()
        self.assertTrue(page.startswith("<!doctype html>"))
        self.assertIn("/input?t=", page)
        self.assertIn("/view?t=", page)

    def test_origin_and_token_checks(self):
        self.assertTrue(authorized("abc", "abc", "http://localhost:8796"))
        self.assertFalse(authorized("abc", "abc", "https://example.com"))
        self.assertFalse(authorized("abc", "def", None))

    def test_casts_actions_without_shell_parsing(self):
        text = base64.b64encode("日本語".encode()).decode()
        self.assertEqual(input_command(f"key:{text}", 1920, 1080), ["type", "--", "日本語"])
        self.assertEqual(input_command("touch:1,0,1,1", 1920, 1080),
                         ["mousemove", "1919", "1079", "click", "1"])
        self.assertEqual(input_command("move:-15,20", 1920, 1080),
                         ["mousemove_relative", "--", "-15", "20"])
        self.assertIsNone(input_command("move:0,513", 1920, 1080))
        self.assertIsNone(input_command("touch:0,1,nan,0", 1920, 1080))
        self.assertIsNone(input_command("special:--help", 1920, 1080))


@unittest.skipUnless(importlib.util.find_spec("aiohttp"), "requires aiohttp")
class PcViewHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_loopback_page_and_authorized_websocket(self):
        from aiohttp.test_utils import TestClient, TestServer

        async def run_command(*args, **_):
            received.set_result(args)

        received = asyncio.get_running_loop().create_future()
        app = create_app("test-token", ":0", 1920, 1080)
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/?t=wrong")
            self.assertEqual(response.status, 403)
            response = await client.get("/?t=test-token", headers={"Origin": "https://example.com"})
            self.assertEqual(response.status, 403)
            response = await client.get("/?t=test-token")
            self.assertEqual(response.status, 200)
            self.assertEqual(await response.text(), shared_page())
            with patch("pc_view.command", run_command):
                async with client.ws_connect("/input?t=test-token") as socket:
                    await socket.send_str("special:13")
                    action = await asyncio.wait_for(received, 3)
                    self.assertEqual(action, ("xdotool", "key", "Return"))
