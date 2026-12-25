"""Kibi in her own transparent window on the desktop, outside any browser or OBS.

    python -m backseat.desktop            # connect to Backseat on this PC
    python -m backseat.desktop --scale .7 # smaller

Browsers can't make a window see-through, so this draws the face itself into a Windows
"layered" window: real per-pixel transparency, always on top. Drag her by the face; right-click
for Close. It is an overlay like the OBS one: only the newest overlay plays, so don't run both
on the same stream. Needs: pip install -e ".[desktop]"
"""
from __future__ import annotations

import argparse
import array
import asyncio
import ctypes
import logging
import threading
import time
from ctypes import wintypes

import aiohttp
from PIL import Image, ImageChops

from .face import SS, H, W, Face, FaceState

log = logging.getLogger("backseat.desktop")

# ---------- Win32 plumbing (ctypes, no extra packages) ----------
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WS_POPUP = 0x80000000
WS_EX_LAYERED, WS_EX_TOPMOST, WS_EX_TOOLWINDOW = 0x80000, 0x8, 0x80
WM_DESTROY, WM_NCHITTEST, WM_NCRBUTTONUP, WM_RBUTTONUP = 0x0002, 0x0084, 0x00A5, 0x0205
HTCAPTION, PM_REMOVE, ULW_ALPHA, AC_SRC_ALPHA = 2, 1, 2, 1
TPM_RETURNCMD, TPM_RIGHTBUTTON, MF_STRING = 0x100, 0x2, 0


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_byte), ("BlendFlags", ctypes.c_byte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_byte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.CreateWindowExW.restype = wintypes.HWND
user32.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                       ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                       wintypes.COLORREF, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]
user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  wintypes.HWND, wintypes.LPVOID]
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
                                   wintypes.HANDLE, wintypes.DWORD]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]


def premultiplied_bgra(img: Image.Image) -> bytes:
    """Windows wants blue-green-red-alpha with colour already multiplied by alpha."""
    r, g, b, a = img.split()
    return Image.merge("RGBA", (ImageChops.multiply(b, a), ImageChops.multiply(g, a),
                                ImageChops.multiply(r, a), a)).tobytes()


WS_EX_TRANSPARENT = 0x20


class LayeredWindow:
    def __init__(self, width: int, height: int, click_through: bool = False):
        self.width, self.height = width, height
        self.closed = False
        self._proc = WNDPROC(self._wndproc)  # keep a reference: Windows calls it
        hinst = kernel32.GetModuleHandleW(None)
        cls = WNDCLASSW(lpfnWndProc=self._proc, hInstance=hinst, lpszClassName="BackseatFace",
                        hCursor=user32.LoadCursorW(None, ctypes.c_void_p(32646)))  # four-way "move" cursor
        user32.RegisterClassW(ctypes.byref(cls))
        area = wintypes.RECT()
        user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)  # work area, above the taskbar
        self.x, self.y = area.right - width - 24, area.bottom - height
        # Like AIRI's overlay (Electron setIgnoreMouseEvents): with click_through the mouse never stops at her.
        ex = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | (WS_EX_TRANSPARENT if click_through else 0)
        self.hwnd = user32.CreateWindowExW(ex, "BackseatFace", "Kibi",
                                           WS_POPUP, self.x, self.y, width, height, None, None, hinst, None)
        user32.ShowWindow(self.hwnd, 4)  # show without taking focus
        self.screen_dc = user32.GetDC(None)
        self.mem_dc = gdi32.CreateCompatibleDC(self.screen_dc)
        header = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=width, biHeight=-height,
                                  biPlanes=1, biBitCount=32, biCompression=0)
        self.bits = ctypes.c_void_p()
        self.bitmap = gdi32.CreateDIBSection(self.mem_dc, ctypes.byref(header), 0, ctypes.byref(self.bits), None, 0)
        gdi32.SelectObject(self.mem_dc, self.bitmap)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_NCHITTEST:
            hit = user32.DefWindowProcW(hwnd, msg, wparam, lparam)
            return HTCAPTION if hit == 1 else hit  # drag the window by the face
        if msg in (WM_NCRBUTTONUP, WM_RBUTTONUP):
            menu = user32.CreatePopupMenu()
            user32.AppendMenuW(menu, MF_STRING, 1, "Close Kibi")
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            if user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None) == 1:
                user32.DestroyWindow(hwnd)
            user32.DestroyMenu(menu)
            return 0
        if msg == WM_DESTROY:
            self.closed = True
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def pump(self) -> None:
        msg = wintypes.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def show(self, img: Image.Image) -> None:
        data = premultiplied_bgra(img)
        ctypes.memmove(self.bits, data, len(data))
        rect = wintypes.RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(rect))  # keep wherever she was dragged
        blend = BLENDFUNCTION(0, 0, 255, AC_SRC_ALPHA)
        user32.UpdateLayeredWindow(self.hwnd, self.screen_dc, ctypes.byref(wintypes.POINT(rect.left, rect.top)),
                                   ctypes.byref(wintypes.SIZE(self.width, self.height)), self.mem_dc,
                                   ctypes.byref(wintypes.POINT(0, 0)), 0, ctypes.byref(blend), ULW_ALPHA)


# ---------- audio with lip-sync ----------
class Speaker:
    """Plays one MP3 and reports its loudness over time, which moves the mouth."""

    RATE = 24000

    def __init__(self):
        self.envelope: list[float] = []
        self.started = 0.0
        self.device = None
        self.fake_until = 0.0

    def loudness(self) -> float:
        now = time.monotonic()
        if self.envelope:
            i = int((now - self.started) / 0.02)
            return self.envelope[i] if 0 <= i < len(self.envelope) else 0.0
        if now < self.fake_until:  # no audio: move the mouth for as long as the line would take
            return .35 + .35 * __import__("math").sin(now / .07)
        return 0.0

    def play(self, mp3: bytes) -> float:
        """Start playback; returns the clip length in seconds."""
        import miniaudio
        import numpy as np

        decoded = miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1,
                                   sample_rate=self.RATE)
        samples = array.array("h", decoded.samples)
        x = np.frombuffer(decoded.samples, dtype=np.int16).astype(np.float32) / 32768
        hop = int(self.RATE * 0.02)
        self.envelope = [min(1.0, float(np.sqrt(np.mean(x[i:i + hop] ** 2))) * 5) for i in range(0, len(x), hop)]

        def stream():
            pos = 0
            required = yield array.array("h")
            while pos < len(samples):
                chunk = samples[pos:pos + required]
                pos += required
                required = yield chunk
            while True:
                required = yield array.array("h", bytes(required * 2))  # silence until stopped

        self.device = miniaudio.PlaybackDevice(output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1,
                                               sample_rate=self.RATE)
        gen = stream()
        next(gen)
        self.started = time.monotonic()
        self.device.start(gen)
        return len(samples) / self.RATE

    def stop(self) -> None:
        if self.device:
            self.device.close()
            self.device = None
        self.envelope = []
        self.fake_until = 0.0


# ---------- talking to Backseat ----------
async def follow(url: str, state: FaceState, speaker: Speaker, stopped: threading.Event) -> None:
    base = url.rstrip("/")
    ws_url = base.replace("http://", "ws://") + "/ws"
    queue: asyncio.Queue = asyncio.Queue()
    generation = [0]

    async def perform(session, ws, line, mine):
        if mine != generation[0]:
            return
        state.expression, state.caption = line.get("emotion", "neutral"), line.get("text", "")
        state.look_at_chat = line.get("look") == "chat"
        length = float(line.get("estimate", 3))
        if line.get("audio"):
            try:
                async with session.get(base + line["audio"]) as resp:
                    audio = await resp.read()
                if mine != generation[0]:  # stopped while the audio was downloading
                    return
                length = speaker.play(audio)
            except Exception as exc:
                log.warning("couldn't play this line: %r", exc)
                speaker.fake_until = time.monotonic() + length
        elif not line.get("silent"):  # silent subtitles: lips stay still
            speaker.fake_until = time.monotonic() + length
        end = time.monotonic() + length
        while time.monotonic() < end and mine == generation[0] and not stopped.is_set():
            await asyncio.sleep(0.05)
        speaker.stop()
        state.caption, state.look_at_chat = "", False
        state.expression = "neutral"
        if not ws.closed:
            await ws.send_str("done:" + line["id"])

    async def worker(session, ws):
        while True:
            line, mine = await queue.get()
            await perform(session, ws, line, mine)

    async with aiohttp.ClientSession() as session:
        while not stopped.is_set():
            try:
                async with session.ws_connect(ws_url, heartbeat=20) as ws:
                    log.info("connected to %s", base)
                    task = asyncio.create_task(worker(session, ws))
                    try:
                        async for msg in ws:
                            data = msg.json() if msg.type == aiohttp.WSMsgType.TEXT else {}
                            if data.get("type") == "say":
                                queue.put_nowait((data, generation[0]))
                            elif data.get("type") == "stop":
                                generation[0] += 1
                                speaker.stop()
                                state.caption = ""
                            elif data.get("type") == "replaced":
                                generation[0] += 1
                                speaker.stop()
                                state.caption = "Another overlay took over. Close me from the right-click menu."
                                await asyncio.sleep(1e9)
                    finally:
                        task.cancel()
            except aiohttp.ClientError:
                state.caption = "Waiting for Backseat…"
            await asyncio.sleep(2)


def compose(face: Face, scale: float) -> Image.Image:
    head, bob = face.frame()
    w, h = round(W * scale), round(H * scale)
    caption_h = round(160 * scale) + 40
    canvas = Image.new("RGBA", (w + 40, h + caption_h), (0, 0, 0, 0))
    small = head.resize((w, h), Image.LANCZOS)
    canvas.alpha_composite(small, (20, max(0, round(4 + bob * scale))))
    box = face.caption_box(canvas.width)
    if box is not None:
        canvas.alpha_composite(box, ((canvas.width - box.width) // 2, min(h + 8, canvas.height - box.height)))
    return canvas


def main() -> int:
    parser = argparse.ArgumentParser(prog="backseat.desktop", description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", default="http://127.0.0.1:8765/")
    parser.add_argument("--scale", type=float, default=0.8, help="face size; 1.0 is 400 x 460 pixels")
    parser.add_argument("--chat", choices=["left", "right"], default="right", help="where chat is, for her glances")
    parser.add_argument("--click-through", action="store_true",
                        help="the mouse passes through her entirely (no dragging; stop her with Ctrl+C or the control page)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")

    state = FaceState(chat_side=-1 if args.chat == "left" else 1, caption="Waiting for Backseat…")
    speaker = Speaker()
    state.loudness = speaker.loudness
    face = Face(state)
    first = compose(face, args.scale)
    window = LayeredWindow(first.width, first.height, args.click_through)
    stopped = threading.Event()
    net = threading.Thread(target=lambda: asyncio.run(follow(args.url, state, speaker, stopped)), daemon=True)
    net.start()
    log.info("Kibi is on your desktop. Drag her by the face; right-click her to close.")
    try:
        while not window.closed:
            t0 = time.monotonic()
            window.pump()
            if window.closed:
                break
            window.show(compose(face, args.scale))
            time.sleep(max(0.0, 1 / 30 - (time.monotonic() - t0)))
    except KeyboardInterrupt:
        pass
    stopped.set()
    speaker.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
