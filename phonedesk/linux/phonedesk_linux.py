import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from device_controls import DeviceHelpers, connect_wifi, display_ids, is_usb, set_tethering


def usb_devices(output, *, include_wifi=False):
    devices = {}
    for line in output.splitlines():
        serial, separator, details = line.partition("\t")
        if not separator:
            columns = line.split(maxsplit=1)
            if len(columns) < 2:
                continue
            serial, details = columns
        fields = details.split()
        if not fields:
            continue
        state = "no permissions" if fields[:2] == ["no", "permissions"] else fields[0]
        if state not in {"device", "offline", "unauthorized", "no permissions"}:
            continue
        if serial.startswith("emulator-") or (not include_wifi and not is_usb(serial, fields)):
            continue
        model = next((field[6:] for field in fields[1:] if field.startswith("model:")), "")
        devices[serial] = (model.replace("_", " ") or serial, state)
    return devices


class Mirror:
    def __init__(self, launch):
        self.launch = launch
        self.devices = {}
        self.process = None
        self.serial = None
        self.requested = None
        self.suppressed = set()
        self.stop_deadline = None
        self.error = ""

    def stop(self):
        if self.process is not None and self.stop_deadline is None:
            if self.process.poll() is None:
                self.process.terminate()
            self.stop_deadline = time.monotonic() + 2

    def open(self, serial, *, restart=False):
        if self.devices.get(serial, ("", ""))[1] != "device":
            return
        if self.serial == serial and self.stop_deadline is None and not restart:
            return
        self.suppressed.discard(serial)
        self.requested = serial
        if self.process is not None:
            self.stop()
        else:
            self.refresh(self.devices)

    def refresh(self, devices, *, allow_start=True):
        self.devices = devices
        self.suppressed.intersection_update(devices)
        if self.process is not None:
            code = self.process.poll()
            if code is None:
                if devices.get(self.serial, ("", ""))[1] != "device":
                    self.stop()
                if self.stop_deadline is not None and time.monotonic() >= self.stop_deadline:
                    self.process.kill()
                return
            if devices.get(self.serial, ("", ""))[1] == "device":
                self.suppressed.add(self.serial)
                if code != 0 and self.stop_deadline is None:
                    self.error = f"画面表示が終了しました（終了コード {code}）。端末でログを確認できます。"
            self.process = self.serial = self.stop_deadline = None

        if not allow_start:
            return
        if self.requested is not None:
            self.suppressed.discard(self.requested)
        ready = [
            serial for serial, (_, state) in devices.items()
            if state == "device" and serial not in self.suppressed
        ]
        serial = self.requested if self.requested in ready else next(iter(ready), None)
        self.requested = None
        if serial is None:
            return
        try:
            self.process = self.launch(serial)
        except OSError as error:
            self.suppressed.add(serial)
            self.error = f"画面表示を起動できませんでした。{error}"
        else:
            self.serial = serial
            self.error = ""


def main():
    parser = argparse.ArgumentParser(description="PhoneDesk for Linux")
    parser.add_argument("--build-dir", type=Path, default=Path(__file__).resolve().parents[2] / "build-linux")
    parser.add_argument("--phone-view-apk", type=Path, help="PhoneDesk View APK")
    args = parser.parse_args()
    build = args.build_dir.resolve()
    scrcpy = build / "app" / "scrcpy"
    server = build / "server" / "scrcpy-server"
    adb = shutil.which("adb")
    if not adb:
        parser.error("adb が見つかりません。")
    if not os.access(scrcpy, os.X_OK) or not server.is_file():
        parser.error(f"{build} にscrcpyと対応するサーバーをビルドしてください。")

    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk
    except (ImportError, ValueError):
        parser.error("PyGObjectとGTK 3が必要です。")
    if not Gtk.init_check()[0]:
        parser.error("デスクトップセッションに接続できません。")

    env = {
        **os.environ, "ADB": adb, "SCRCPY_SERVER_PATH": str(server),
        "SCRCPY_ICON_DIR": str(Path(__file__).resolve().parents[2] / "app" / "data"),
    }
    display_selection = {}
    wifi_identity = {}
    pc_audio = True

    def adb_run(*command, timeout=8):
        result = subprocess.run(
            [adb, *command], env=env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout, check=True,
        )
        return result.stdout.strip()

    def launch(serial):
        return subprocess.Popen([
            str(scrcpy), "--serial", serial, "--keyboard=uhid",
            "--no-clipboard-autosync", "--window-title=PhoneDesk",
            f"--display-id={display_selection.get(serial, 0)}",
            "--shortcut-mod=lalt", *([] if pc_audio else ["--no-audio"]),
        ], env=env)

    def detect():
        output = adb_run("devices", "-l", timeout=5)
        devices = usb_devices(output)
        wireless = {
            serial: info for serial, info in usb_devices(output, include_wifi=True).items()
            if serial not in devices
        }
        for serial in wifi_identity.keys() - wireless.keys():
            del wifi_identity[serial]
        for serial, info in wireless.items():
            if info[1] == "device" and serial not in wifi_identity:
                try:
                    wifi_identity[serial] = adb_run("-s", serial, "shell", "getprop", "ro.serialno", timeout=2)
                except (OSError, subprocess.SubprocessError):
                    pass
            if wifi_identity.get(serial) not in devices:
                devices[serial] = info
        return devices

    def list_displays(serial):
        result = subprocess.run(
            [str(scrcpy), "--serial", serial, "--list-displays"], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=10, check=True,
        )
        return display_ids(result.stdout) or [0]

    helpers = DeviceHelpers(
        adb, adb_run, server,
        Path(__file__).resolve().parent.parent / "runtime-assets" / "phonedesk-power.jar",
    )
    mirror = Mirror(launch)
    window = Gtk.Window(title="PhoneDesk")
    window.set_default_size(360, -1)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=16)
    window.add(box)
    devices = Gtk.ComboBoxText()
    box.pack_start(devices, False, False, 0)
    button = Gtk.Button(label="画面を表示")
    box.pack_start(button, False, False, 0)
    tabs = Gtk.Notebook()
    tabs.set_no_show_all(True)
    box.pack_start(tabs, False, False, 0)
    details = Gtk.Expander(label="詳細")
    box.pack_start(details, False, False, 0)
    controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6)
    details.add(controls)
    actions = Gtk.Box(spacing=4)
    controls.pack_start(actions, False, False, 0)
    extra_actions = Gtk.Box(spacing=4)
    controls.pack_start(extra_actions, False, False, 0)
    wifi = Gtk.Grid(column_spacing=6, row_spacing=4)
    controls.pack_start(wifi, False, False, 0)
    destination = Gtk.Entry(placeholder_text="接続先 IP:ポート", hexpand=True)
    pairing = Gtk.Entry(placeholder_text="ペア設定 IP:ポート", hexpand=True)
    code = Gtk.Entry(placeholder_text="6桁コード", visibility=False, max_length=6, width_chars=9)
    wifi.attach(destination, 0, 0, 2, 1)
    wifi.attach(pairing, 0, 1, 1, 1)
    wifi.attach(code, 1, 1, 1, 1)
    connect = Gtk.Button(label="WiFiデバッグ接続")
    wifi.attach(connect, 0, 2, 2, 1)
    notice = Gtk.Label(xalign=0, wrap=True)
    controls.pack_start(notice, False, False, 0)
    status = Gtk.Label(xalign=0, wrap=True)
    box.pack_start(status, False, False, 0)
    detection_error = ""
    operations = ThreadPoolExecutor(max_workers=1)
    action = None
    selected_for_tabs = None
    tab_task = None
    rebuilding_tabs = False
    share_process = share_serial = None
    helper_owner = None

    def submit(operation):
        nonlocal action
        if action is None:
            notice.set_text("処理中…")
            action = operations.submit(operation)

    def selected_action(operation):
        serial = devices.get_active_id()
        if mirror.devices.get(serial, ("", ""))[1] == "device":
            submit(lambda: operation(serial))

    def key_action(key):
        def operation(serial):
            if pc_audio and shutil.which("wpctl"):
                subprocess.run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@",
                                "5%-" if key == "25" else "5%+", "--limit", "1.0"],
                               timeout=4, check=True)
                return "PCの音量を変更しました。"
            adb_run("-s", serial, "shell", "input", "keyevent", key)
            return "スマホの音量を変更しました。"
        selected_action(operation)

    for title, mode in [("点灯", "on"), ("消灯", "off"), ("ロック", "lock")]:
        control = Gtk.Button(label=title)
        actions.pack_start(control, False, False, 0)
        control.connect("clicked", lambda _, mode=mode: selected_action(lambda serial: helpers.power(serial, mode)))
    for title, key in [("音量−", "25"), ("音量＋", "24")]:
        control = Gtk.Button(label=title)
        extra_actions.pack_start(control, False, False, 0)
        control.connect("clicked", lambda _, key=key: key_action(key))
    rotate = Gtk.Button(label="右回転／元に戻す")
    extra_actions.pack_start(rotate, False, False, 0)
    rotate.connect("clicked", lambda _: selected_action(helpers.rotate))
    keyboard = Gtk.Button(label="キーボード設定")
    controls.pack_start(keyboard, False, False, 0)
    keyboard.connect("clicked", lambda _: selected_action(lambda serial: (
        adb_run("-s", serial, "shell", "am", "start", "-a", "android.settings.HARD_KEYBOARD_SETTINGS")
        and "スマホでキーボード設定を開きました。"
    )))
    audio = Gtk.CheckButton(label="PCから音を出す", active=True)
    controls.pack_start(audio, False, False, 0)

    def toggle_audio(control):
        nonlocal pc_audio
        pc_audio = control.get_active()
        if mirror.serial is not None:
            mirror.open(mirror.serial, restart=True)

    audio.connect("toggled", toggle_audio)
    screenshot = Gtk.Button(label="スクショ")
    tether = Gtk.Button(label="USBテザリング")
    share = Gtk.Button(label="PC画面を共有")
    for control in [screenshot, tether, share]:
        controls.pack_start(control, False, False, 0)
    screenshot.connect("clicked", lambda _: selected_action(lambda serial: (
        adb_run("-s", serial, "shell", "input", "keycombination", "-t", "100", "26", "25")
        or "端末に撮影操作を送りました。"
    )))
    tether.connect("clicked", lambda _: selected_action(lambda serial: set_tethering(adb_run, serial)))

    def connect_clicked(_):
        target, pair, pin = destination.get_text(), pairing.get_text(), code.get_text()
        code.set_text("")

        def operation():
            connect_wifi(adb_run, target, pair, pin)
            return "WiFiデバッグに接続しました。"
        submit(operation)

    connect.connect("clicked", connect_clicked)

    def stop_share():
        if share_process is not None and not share_process.stdin.closed:
            share_process.stdin.close()

    def share_clicked(_):
        nonlocal share_process, share_serial
        if share_process is not None:
            stop_share()
            return
        serial = devices.get_active_id()
        if not is_usb(serial or "") or mirror.devices.get(serial, ("", ""))[1] != "device":
            return
        if not os.environ.get("DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland" or os.environ.get("WAYLAND_DISPLAY"):
            notice.set_text("PC画面共有にはX11デスクトップが必要です。")
            return
        command = [sys.executable, str(Path(__file__).with_name("pc_view.py")), adb, serial]
        if args.phone_view_apk:
            command.append(str(args.phone_view_apk.resolve()))
        try:
            share_process = subprocess.Popen(command, stdin=subprocess.PIPE, env=env)
        except OSError:
            notice.set_text("PC画面共有を開始できませんでした。")
        else:
            share_serial = serial
            share.set_label("共有を停止")
            notice.set_text("スマホでPhoneDesk Viewを開いています。")

    share.connect("clicked", share_clicked)

    def select_display(_, page, __):
        if rebuilding_tabs:
            return
        serial = devices.get_active_id()
        if serial is not None:
            display_selection[serial] = int(page.get_name())
            mirror.open(serial, restart=True)

    tabs.connect("switch-page", select_display)

    def update_button(*_):
        selected = devices.get_active_id()
        button.set_sensitive(
            not detection_error and selected != mirror.serial
            and mirror.devices.get(selected, ("", ""))[1] == "device"
        )

    devices.connect("changed", update_button)
    button.connect("clicked", lambda _: mirror.open(devices.get_active_id()))
    window.connect("destroy", Gtk.main_quit)
    executor = ThreadPoolExecutor(max_workers=1)
    pending = None
    next_poll = 0

    def tick():
        nonlocal pending, next_poll, detection_error, action, tab_task
        nonlocal selected_for_tabs, rebuilding_tabs, share_process, share_serial, helper_owner
        latest = mirror.devices
        if pending is not None and pending.done():
            try:
                latest = pending.result()
                detection_error = ""
            except (OSError, subprocess.SubprocessError):
                detection_error = "ADBで端末を取得できませんでした。"
            pending = None
            next_poll = time.monotonic() + 2
        if pending is None and time.monotonic() >= next_poll:
            pending = executor.submit(detect)

        changed = latest != mirror.devices
        # On polling errors retain the last good device list without starting
        # sessions based on stale authorization state.
        mirror.refresh(latest, allow_start=not detection_error)
        if changed:
            selected = devices.get_active_id()
            devices.remove_all()
            for serial, (model, _) in latest.items():
                devices.append(serial, f"{model} ({serial})" if model != serial else serial)
            if not devices.set_active_id(selected or mirror.serial or "") and latest:
                devices.set_active(0)
        update_button()
        serial = devices.get_active_id()
        ready = latest.get(serial, ("", ""))[1] == "device" and not detection_error
        if action is not None and action.done():
            try:
                notice.set_text(action.result())
            except (ValueError, RuntimeError) as error:
                notice.set_text(str(error))
            except (OSError, subprocess.SubprocessError):
                notice.set_text("ADBの操作に失敗しました。接続状態を確認してください。")
            action = None
        actions.set_sensitive(ready and action is None)
        extra_actions.set_sensitive(ready and action is None)
        keyboard.set_sensitive(ready and action is None)
        screenshot.set_sensitive(ready and action is None)
        tether.set_sensitive(ready and is_usb(serial or "") and action is None)
        connect.set_sensitive(action is None)
        if share_process is not None:
            if share_process.poll() is not None:
                notice.set_text("PC画面共有を終了しました。" if share_process.returncode == 0
                                else "PC画面共有に失敗しました。ターミナルでログを確認してください。")
                share_process = share_serial = None
                share.set_label("PC画面を共有")
            elif share_serial != serial or (not detection_error and latest.get(share_serial, ("", ""))[1] != "device"):
                stop_share()
        share.set_sensitive(share_process is not None or (ready and is_usb(serial or "")))

        tab_serial = serial if ready else None
        if selected_for_tabs != tab_serial:
            selected_for_tabs = tab_serial
            tabs.hide()
            tabs.set_name("")
        if not detection_error and helper_owner != tab_serial:
            helper_owner = tab_serial
            operations.submit(helpers.stop_all, helper_owner)
        if tab_task and tab_task[1].done():
            owner, future = tab_task
            tab_task = None
            if owner == tab_serial:
                try:
                    ids = future.result()
                except (OSError, subprocess.SubprocessError):
                    ids = [0]
                rebuilding_tabs = True
                while tabs.get_n_pages():
                    tabs.remove_page(0)
                chosen = display_selection.get(owner, 0)
                for display_id in ids:
                    page = Gtk.Box(name=str(display_id))
                    page.show()
                    label = Gtk.Label(label=f"画面{display_id}")
                    label.show()
                    tabs.append_page(page, label)
                tabs.set_current_page(ids.index(chosen) if chosen in ids else 0)
                tabs.set_visible(len(ids) > 1)
                rebuilding_tabs = False
                tabs.set_name(owner)
        if tab_task is None and tab_serial and (tabs.get_name() != tab_serial or tabs.get_n_pages() == 0):
            tab_task = (tab_serial, operations.submit(list_displays, tab_serial))
        if not tab_serial:
            tabs.set_name("")
        state = latest.get(devices.get_active_id(), ("", ""))[1]
        message = {
            "device": "画面を表示できます。",
            "unauthorized": "スマホでUSBデバッグを許可してください。",
            "offline": "スマホがADBに応答していません。",
            "no permissions": "USBアクセス権限を確認してください。",
        }.get(state, "スマホをUSBで接続してください。")
        if mirror.serial:
            message = f"{latest.get(mirror.serial, (mirror.serial, ''))[0]} を表示中"
        status.set_text(detection_error or mirror.error or message)
        return True

    window.show_all()
    timer = GLib.timeout_add(200, tick)
    tick()
    try:
        Gtk.main()
    except KeyboardInterrupt:
        pass
    finally:
        GLib.source_remove(timer)
        executor.shutdown(wait=False, cancel_futures=True)
        stop_share()
        operations.shutdown(wait=True, cancel_futures=True)
        helpers.stop_all()
        if share_process is not None:
            try:
                share_process.wait(timeout=18)
            except subprocess.TimeoutExpired:
                share_process.terminate()
        if mirror.process is not None:
            mirror.stop()
            try:
                mirror.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                mirror.process.kill()
                mirror.process.wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
