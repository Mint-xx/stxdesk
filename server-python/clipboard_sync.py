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
