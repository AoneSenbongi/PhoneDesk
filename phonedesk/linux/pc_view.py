# SPDX-License-Identifier: Apache-2.0
"""X11 host backend for the existing PhoneDesk View Android app."""
import asyncio
import base64
import binascii
import hmac
import os
from pathlib import Path
import re
import secrets
import shutil
import sys

PORT = 8796
ORIGINS = {f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"}
APP = "com.phonedesk.view"
SPECIAL_KEYS = {
    "8": "BackSpace", "9": "Tab", "13": "Return", "27": "Escape",
    "37": "Left", "38": "Up", "39": "Right", "40": "Down", "46": "Delete",
}


def shared_page():
    # Keep the Android UI and its wire protocol identical to the Windows build.
    source = (Path(__file__).resolve().parent.parent / "src" / "PcView.cs").read_text(encoding="utf-8-sig")
    match = re.search(r'internal const string Html=@"((?:[^"]|"")*)";', source)
    if not match:
        raise ValueError("PhoneDesk ViewのHTMLが見つかりません。")
    return match[1].replace('""', '"')


def authorized(token, supplied, origin):
    return origin in ORIGINS | {None} and hmac.compare_digest(token.encode(), supplied.encode())


def input_command(line, width, height):
    kind, _, body = line.partition(":")
    try:
        if kind == "move":
            x, y = map(int, body.split(","))
            if -512 <= x <= 512 and -512 <= y <= 512:
                return ["mousemove_relative", "--", str(x), str(y)]
        elif kind == "touch":
            action, pointer, x, y = body.split(",")
            u, v = float(x), float(y)
            if action in {"0", "1", "2"} and 0 <= int(pointer) <= 100 and 0 <= u <= 1 and 0 <= v <= 1:
                result = ["mousemove", str(round(u * (width - 1))), str(round(v * (height - 1)))]
                return result + (["click", "1"] if action == "1" else [])
        elif kind == "click" and body in {"1", "2"}:
            return ["click", "1" if body == "1" else "3"]
        elif kind == "wheel":
            count = int(body)
            if 0 < abs(count) <= 10:
                return ["click", "--repeat", str(abs(count)), "4" if count > 0 else "5"]
        elif kind == "special" and body in SPECIAL_KEYS:
            return ["key", SPECIAL_KEYS[body]]
        elif kind == "key" and len(body) <= 4096:
            value = base64.b64decode(body, validate=True).decode("utf-8")
            if 0 < len(value) <= 32 and "\x00" not in value:
                return ["type", "--", value]
    except (ValueError, binascii.Error):
        pass
    return None


async def end_process(process):
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    await process.communicate()


async def command(*arguments, timeout=6):
    process = await asyncio.create_subprocess_exec(
        *arguments, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        await end_process(process)
        raise
    if process.returncode:
        raise RuntimeError(f"{Path(arguments[0]).name} が終了コード {process.returncode} を返しました。")
    return output.decode("utf-8", errors="replace").strip()


def create_app(token, display, width, height):
    from aiohttp import WSMsgType, web

    scale = min(1, 1440 / width, 810 / height)
    out_width, out_height = max(1, round(width * scale)), max(1, round(height * scale))
    page = shared_page()
    stream_lock = asyncio.Lock()
    input_lock = asyncio.Lock()

    async def authorize(request, handler):
        if not authorized(token, request.query.get("t", ""), request.headers.get("Origin")):
            raise web.HTTPForbidden()
        response = await handler(request)
        return response

    async def index(_):
        return web.Response(text=page, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def frames(request):
        if stream_lock.locked():
            raise web.HTTPConflict()
        async with stream_lock:
            process = await asyncio.create_subprocess_exec(
                "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "x11grab",
                "-framerate", "25", "-video_size", f"{width}x{height}", "-i", display,
                "-vf", f"scale={out_width}:{out_height}", "-c:v", "mjpeg", "-q:v", "5",
                "-f", "mpjpeg", "-boundary_tag", "phonedesk", "pipe:1",
                stdout=asyncio.subprocess.PIPE,
            )
            try:
                response = web.StreamResponse(headers={
                    "Content-Type": "multipart/x-mixed-replace; boundary=phonedesk",
                    "Cache-Control": "no-store",
                })
                await response.prepare(request)
                while data := await asyncio.wait_for(process.stdout.read(65536), 5):
                    await response.write(data)
                return response
            finally:
                await end_process(process)

    async def inputs(request):
        if input_lock.locked():
            raise web.HTTPConflict()
        async with input_lock:
            socket = web.WebSocketResponse(max_msg_size=8192)
            await socket.prepare(request)
            async for message in socket:
                if message.type == WSMsgType.TEXT:
                    action = input_command(message.data, width, height)
                    if action:
                        await command("xdotool", *action, timeout=2)
            return socket

    app = web.Application(middlewares=[web.middleware(authorize)])
    app.add_routes([web.get("/", index), web.get("/view", frames), web.get("/input", inputs)])
    return app


async def run(adb, serial, apk):
    from aiohttp import web

    display = os.environ.get("DISPLAY")
    if not display or os.environ.get("XDG_SESSION_TYPE") == "wayland" or os.environ.get("WAYLAND_DISPLAY"):
        raise RuntimeError("PC画面共有にはX11デスクトップが必要です。")
    for program in ("xdotool", "ffmpeg"):
        if not shutil.which(program):
            raise RuntimeError(f"{program} が必要です。")

    width, height = map(int, (await command("xdotool", "getdisplaygeometry")).split())
    token = secrets.token_hex(16)
    app = create_app(token, display, width, height)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
    await runner.setup()
    prefix = (adb, "-s", serial)
    reversed_port = launched = False
    try:
        await web.TCPSite(runner, "127.0.0.1", PORT).start()
        port = f"tcp:{PORT}"
        if apk:
            await command(*prefix, "install", "-r", apk, timeout=60)
        else:
            try:
                installed = await command(*prefix, "shell", "pm", "path", APP)
            except RuntimeError:
                installed = ""
            if not installed.startswith("package:"):
                raise RuntimeError("PhoneDesk Viewをインストールするか、--phone-view-apkでAPKを指定してください。")
        await command(*prefix, "reverse", "--no-rebind", port, port)
        reversed_port = True
        await command(*prefix, "shell", "am", "force-stop", APP)
        launched = True
        result = await command(*prefix, "shell", "am", "start", "-n", f"{APP}/.MainActivity", "--es", "token", token)
        if "Error:" in result:
            raise RuntimeError("PhoneDesk Viewを起動できませんでした。")
        await asyncio.Future()
    finally:
        try:
            await runner.cleanup()
        finally:
            if reversed_port:
                try:
                    await command(*prefix, "reverse", "--remove", f"tcp:{PORT}")
                except (OSError, RuntimeError, TimeoutError):
                    pass
            if launched:
                try:
                    await command(*prefix, "shell", "am", "force-stop", APP)
                except (OSError, RuntimeError, TimeoutError):
                    pass


async def share_until_closed(adb, serial, apk):
    reader = asyncio.StreamReader()
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin,
    )
    sharing = asyncio.create_task(run(adb, serial, apk))
    closing = asyncio.create_task(reader.read())
    try:
        await asyncio.wait((sharing, closing), return_when=asyncio.FIRST_COMPLETED)
    finally:
        transport.close()
        closing.cancel()
        if not sharing.done():
            sharing.cancel()
        results = await asyncio.gather(sharing, closing, return_exceptions=True)
        if isinstance(results[0], Exception):
            raise results[0]


if __name__ == "__main__":
    try:
        asyncio.run(share_until_closed(*sys.argv[1:3], sys.argv[3] if len(sys.argv) > 3 else None))
    except (ImportError, OSError, RuntimeError, TimeoutError, ValueError) as error:
        sys.exit(str(error))
