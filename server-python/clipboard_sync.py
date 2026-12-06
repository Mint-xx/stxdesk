# -*- coding: utf-8 -*-
"""剪贴板双向同步。

设计要点
--------
1. **轮询，不挂钩子**。`SetWindowsHookEx(WH_CLIPBOARD)` 需要消息泵，
   在 PyInstaller + 多线程环境下极易挂死（旧项目踩过）。用 0.4s 轮询
   `GetClipboardSequenceNumber()`，CPU 开销可忽略，且绝不会卡住。
2. **回声抑制**。远端推过来的文本会被本机写入剪贴板，如果不做标记，
   下一次轮询又会把它当成"本机新复制"发回去，形成死循环。
   这里用 `_last_echo` 精确匹配内容 + 时间窗（2s）。
3. **大文本上限**。剪贴板偶尔会有几 MB 的富文本/图片 base64，
   DataChannel 单帧太大直接断。超过 512KB 截断并提示。
4. **只同步文本**。图片同步需要 JPEG 编码 + base64，体积大收益低，
   第三阶段不做，留 TODO。
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
import typing as t

log = logging.getLogger("clipboard")

MAX_TEXT = 512 * 1024        # 512KB
# ★ 图片同步上限（对标 CrossDesk 的图片剪贴板）
#
# 为什么必须设上限：一张 4K 截图 PNG 约 8~15 MB，Base64 后膨胀 33%
# 就是 20 MB。塞进 DataChannel 会：
#   · 占满 SCTP 缓冲区，键鼠事件被阻塞（表现为鼠标卡死）
#   · 分片重传耗时几秒，用户以为程序卡了
#   · 部分 ROM 的剪贴板本身对 >2MB 的数据截断
#
# 2 MB 能覆盖：普通截图（1080p PNG 约 1~2 MB）、小图标、二维码。
# 超过就跳过并记日志，不发。
MAX_IMAGE = 2 * 1024 * 1024
POLL_INTERVAL = 0.4
ECHO_WINDOW = 2.0


class ClipboardBridge:
    """监听本机剪贴板，通过回调推给控制端；也能接收控制端的内容写回本机。"""

    def __init__(self, on_local_copy: t.Callable[[str], None]):
        self._on_local = on_local_copy
        self._enabled = False
        self._thread: t.Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._last_hash = ""
        self._last_echo = ""
        self._last_echo_at = 0.0
        self._lock = threading.RLock()
        self._stats = {"sent": 0, "recv": 0, "skipped": 0, "errors": 0}
        self._backend = self._pick_backend()

    # ------------------------------------------------------------ 后端选择
    def _pick_backend(self) -> str:
        try:
            import pyperclip
            pyperclip.paste()      # 探一次，某些无剪贴板的会话会抛
            return "pyperclip"
        except Exception as e:
            log.warning("pyperclip unavailable (%s), fallback to win32", e)
        try:
            import win32clipboard  # noqa: F401
            return "win32"
        except Exception:
            log.warning("no clipboard backend available")
            return "none"

    def _read(self) -> str:
        try:
            if self._backend == "pyperclip":
                import pyperclip
                v = pyperclip.paste()
                return v if isinstance(v, str) else ""
            if self._backend == "win32":
                import win32clipboard as wc
                wc.OpenClipboard()
                try:
                    if wc.IsClipboardFormatAvailable(wc.CF_UNICODETEXT):
                        return wc.GetClipboardData(wc.CF_UNICODETEXT) or ""
                    return ""
                finally:
                    wc.CloseClipboard()
        except Exception as e:
            with self._lock:
                self._stats["errors"] += 1
            log.debug("clipboard read failed: %s", e)
        return ""

    def _write(self, text: str) -> bool:
        try:
            if self._backend == "pyperclip":
                import pyperclip
                pyperclip.copy(text)
                return True
            if self._backend == "win32":
                import win32clipboard as wc
                wc.OpenClipboard()
                try:
                    wc.EmptyClipboard()
                    wc.SetClipboardText(text, wc.CF_UNICODETEXT)
                finally:
                    wc.CloseClipboard()
                return True
        except Exception as e:
            with self._lock:
                self._stats["errors"] += 1
            log.warning("clipboard write failed: %s", e)
        return False

    # ------------------------------------------------------------ 图片（对标 CrossDesk）
    def read_image_png(self) -> bytes:
        """读取剪贴板里的图片，转成 PNG 字节。

        ★ 为什么用 ctypes 而不是 PIL.ImageGrab
        --------------------------------------
        `ImageGrab.grabclipboard()` 在无窗口会话会抛，
        且依赖 PIL 的 Windows 后端。ctypes 直接读 CF_DIB 更可控。

        ★ 为什么转 PNG 而不是直接传 DIB
        -------------------------------
        DIB 是原始像素（1080p 约 8 MB），PNG 压缩后 1~2 MB。
        DataChannel 带宽宝贵，必须压缩。

        失败返回 b""。
        """
        try:
            import ctypes
            import ctypes.wintypes as wt
            import io as _io

            u32 = ctypes.windll.user32
            k32 = ctypes.windll.kernel32

            CF_DIB = 8
            if not u32.IsClipboardFormatAvailable(CF_DIB):
                return b""
            if not u32.OpenClipboard(None):
                return b""
            try:
                h = u32.GetClipboardData(CF_DIB)
                if not h:
                    return b""
                ptr = k32.GlobalLock(h)
                if not ptr:
                    return b""
                try:
                    # BITMAPINFOHEADER 前 4 字节是 biSize
                    bi_size = ctypes.cast(
                        ptr, ctypes.POINTER(ctypes.c_uint32))[0]
                    # 估算总长度：header + 像素
                    hdr = ctypes.string_at(ptr, max(40, int(bi_size)))
                    bmih = wt.BITMAPINFOHEADER.from_buffer_copy(hdr[:40])
                    w = abs(bmih.biWidth)
                    hh = abs(bmih.biHeight)
                    bpp = max(1, bmih.biBitCount // 8)
                    stride = ((w * bmih.biBitCount + 31) // 32) * 4
                    total = int(bi_size) + stride * hh
                    raw = ctypes.string_at(ptr, total)
                finally:
                    k32.GlobalUnlock(h)
            finally:
                u32.CloseClipboard()

            # 用 PIL 把 DIB 转 PNG（PIL 已在打包依赖里）
            from PIL import Image
            img = Image.frombuffer(
                "RGBA" if bpp == 4 else "RGB",
                (w, hh), raw[int(bi_size):],
                "raw", ("BGRA" if bpp == 4 else "BGR"), stride, 1)
            if bmih.biHeight > 0:      # 正高度 = 自下而上
                img = img.transpose(Image.FLIP_TOP_BOTTOM)
            buf = _io.BytesIO()
            img.save(buf, format="PNG", optimize=False)
            out = buf.getvalue()
            if len(out) > MAX_IMAGE:
                log.info("clipboard image too large (%d > %d), skipped",
                         len(out), MAX_IMAGE)
                return b""
            log.info("clipboard image read: %dx%d -> %d bytes PNG",
                     w, hh, len(out))
            return out
        except Exception as e:
            log.debug("read_image_png failed: %s", e)
            return b""

    def write_image_png(self, data: bytes) -> bool:
        """把 PNG 字节写进 Windows 剪贴板（转成 CF_DIB）。

        必须转 DIB：Windows 剪贴板不认 PNG，只认 CF_DIB / CF_BITMAP。
        """
        if not data:
            return False
        if len(data) > MAX_IMAGE:
            log.info("skip writing image: %d > %d", len(data), MAX_IMAGE)
            return False
        try:
            import ctypes
            import io as _io
            from PIL import Image

            img = Image.open(_io.BytesIO(data)).convert("RGB")
            w, h = img.size
            # PIL 的 BMP 输出 = BITMAPFILEHEADER(14) + BITMAPINFOHEADER + 像素
            # CF_DIB 要的是去掉 14 字节文件头的部分
            buf = _io.BytesIO()
            img.save(buf, format="BMP")
            bmp = buf.getvalue()
            dib = bmp[14:]

            u32 = ctypes.windll.user32
            k32 = ctypes.windll.kernel32
            GMEM_MOVEABLE = 0x0002
            CF_DIB = 8

            if not u32.OpenClipboard(None):
                return False
            try:
                u32.EmptyClipboard()
                h = k32.GlobalAlloc(GMEM_MOVEABLE, len(dib))
                if not h:
                    return False
                ptr = k32.GlobalLock(h)
                if not ptr:
                    return False
                try:
                    ctypes.memmove(ptr, dib, len(dib))
                finally:
                    k32.GlobalUnlock(h)
                if not u32.SetClipboardData(CF_DIB, h):
                    return False
            finally:
                u32.CloseClipboard()
            log.info("clipboard image written: %dx%d", w, h)
            return True
        except Exception as e:
            log.warning("write_image_png failed: %s", e)
            return False

    # ------------------------------------------------------------ 生命周期
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="ClipboardBridge")
        self._thread.start()
        log.info("clipboard bridge started (backend=%s)", self._backend)

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.5)
            self._thread = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, on: bool):
        self._enabled = bool(on)
        if on:
            # 开启时先把当前内容记下来，避免立刻推一条旧内容
            self._last_hash = _digest(self._read())
            self.start()
        log.info("clipboard sync -> %s", "on" if on else "off")

    # ------------------------------------------------------------ 轮询
    def _loop(self):
        while not self._stop.is_set():
            try:
                if self._enabled:
                    self._tick()
            except Exception:
                log.exception("clipboard tick failed")
            self._stop.wait(POLL_INTERVAL)

    def _tick(self):
        text = self._read()
        if not text:
            return
        h = _digest(text)
        if h == self._last_hash:
            return
        self._last_hash = h

        # 回声抑制：就是刚才我们从远端写进来的那条
        now = time.time()
        if text == self._last_echo and now - self._last_echo_at < ECHO_WINDOW:
            with self._lock:
                self._stats["skipped"] += 1
            return

        if len(text) > MAX_TEXT:
            text = text[:MAX_TEXT]
            log.info("clipboard text truncated to %d chars", MAX_TEXT)

        with self._lock:
            self._stats["sent"] += 1
        log.debug("clipboard -> remote (%d chars)", len(text))
        try:
            self._on_local(text)
        except Exception as e:
            log.warning("push clipboard failed: %s", e)

    # ------------------------------------------------------------ 远端 → 本机
    def apply_remote(self, text: str) -> bool:
        """控制端复制的内容写进本机剪贴板。"""
        if not self._enabled:
            return False
        if not text or len(text) > MAX_TEXT:
            return False
        with self._lock:
            self._last_echo = text
            self._last_echo_at = time.time()
            self._last_hash = _digest(text)
            self._stats["recv"] += 1
        ok = self._write(text)
        log.debug("clipboard <- remote (%d chars) ok=%s", len(text), ok)
        return ok

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats, backend=self._backend,
                        enabled=self._enabled)


def _digest(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8", "ignore"), digest_size=8).hexdigest()
