# SPDX-License-Identifier: Apache-2.0
import ipaddress
import re
import select
import subprocess


def is_usb(serial, fields=()):
    # ADB's libusb backend omits the usb: field.
    return any(field.startswith("usb:") for field in fields) or (
        ":" not in serial and "._tcp" not in serial and not serial.startswith("emulator-")
    )


def endpoint(value):
    host, _, port = value.strip().rpartition(":")
    address = ipaddress.ip_address(host.strip("[]"))
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("ポート番号を確認してください。")
    host = str(address) if address.version == 4 else f"[{address}]"
    return f"{host}:{int(port)}"


def connect_wifi(adb, destination, pairing, code):
    destination = endpoint(destination)
    if pairing or code:
        pairing = endpoint(pairing)
        if not re.fullmatch(r"[0-9]{6}", code):
            raise ValueError("ペア設定コードは6桁で入力してください。")
        if "successfully paired" not in adb("pair", pairing, code).lower():
            raise RuntimeError("ペアリングに失敗しました。")
    result = adb("connect", destination).lower()
    if not result.startswith(("connected to ", "already connected to ")):
        raise RuntimeError("WiFiデバッグに接続できませんでした。")


def display_ids(output):
    return sorted({int(value) for value in re.findall(r"^\s+--display-id=(\d+)\b", output, re.M)})


def set_tethering(adb, serial):
    prefix = ("-s", serial, "shell", "svc", "usb")
    current = adb(*prefix, "getFunctions")
    enable = not re.search(r"\brndis\b", current, re.I)
    function = "rndis" if enable else "mtp"
    adb(*prefix, "setFunctions", f"{function},adb")
    return "USBテザリングを有効にしました。" if enable else "USBテザリングを無効にしました。"


class DeviceHelpers:
    def __init__(self, adb, invoke, server, jar):
        self.adb = adb
        self.invoke = invoke
        self.server = server
        self.jar = jar
        self.guards = {}

    def prepare(self, serial, mode):
        helper = f"/data/local/tmp/phonedesk-linux-{mode}.jar"
        self.invoke("-s", serial, "push", str(self.jar), helper)
        if mode == "power":
            server = "/data/local/tmp/phonedesk-linux-scrcpy.jar"
            self.invoke("-s", serial, "push", str(self.server), server)
            return f"CLASSPATH={server}:{helper}", "com.phonedesk.ScreenPower"
        return f"CLASSPATH={helper}", "com.phonedesk.RotationControl"

    def stop(self, serial, mode, *, keep_screen_off=False):
        guard = self.guards.pop((serial, mode), None)
        if guard is None:
            return
        try:
            if keep_screen_off and guard.poll() is None:
                guard.stdin.write(b"0")
                guard.stdin.flush()
        except BrokenPipeError:
            pass
        finally:
            guard.stdin.close()
            try:
                guard.wait(timeout=4)
            except subprocess.TimeoutExpired:
                guard.kill()
                guard.wait()
            guard.stdout.close()

    def stop_all(self, keep=None):
        for serial, mode in list(self.guards):
            if serial != keep:
                self.stop(serial, mode)

    def start_guard(self, serial, mode, argument, ready):
        classpath, cls = self.prepare(serial, mode)
        command = [self.adb, "-s", serial, "shell", "-T", classpath, "app_process", "/", cls]
        if argument:
            command.append(argument)
        guard = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.guards[serial, mode] = guard
        try:
            readable, _, _ = select.select([guard.stdout], [], [], 7)
            if not readable or guard.stdout.readline().strip() != ready:
                raise RuntimeError("端末の操作を開始できませんでした。")
        except BaseException:
            self.stop(serial, mode)
            raise

    def power(self, serial, mode):
        self.stop(serial, "power", keep_screen_off=mode != "on")
        if mode == "off":
            self.start_guard(serial, "power", "watch-off", b"OK watch-off")
        else:
            classpath, cls = self.prepare(serial, "power")
            self.invoke("-s", serial, "shell", classpath, "app_process", "/", cls, mode)
        return {"on": "スマホ本体を点灯しました。", "off": "スマホ本体を消灯しました。",
                "lock": "スマホをロックしました。"}[mode]

    def rotate(self, serial):
        guard = self.guards.get((serial, "rotation"))
        if guard is not None and guard.poll() is None:
            self.stop(serial, "rotation")
            return "回転設定を戻しました。"
        self.stop(serial, "rotation")
        self.start_guard(serial, "rotation", None, b"READY")
        return "スマホを横向きにしました。"
