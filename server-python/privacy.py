# -*- coding: utf-8 -*-
"""隐私模式：黑屏防窥 + 锁定本机键鼠。

黑屏怎么做才对
--------------
错误做法（网上常见的）：截一张纯黑图，全屏置顶显示。
  问题：用户按 Alt+F4 就没了；UAC 弹窗、任务管理器、Win+L 都能穿透；
        多显示器只盖住一个。

正确做法（ToDesk/向日葵的做法）：**切断显示器输出**。
  `SendMessage(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2)`
  2 = 关闭显示器，-1 = 开启。这个指令由系统电源管理器执行，
  优先级高于任何窗口，Alt+F4 关不掉，多显示器全部熄灭。

推流的取舍：
  关显示器**不影响** mss 抓屏 —— 桌面合成器还在跑，抓到的仍是正常画面。
  这正是我们要的效果：本机黑屏，远端正常看。

锁键盘鼠标
----------
用 `BlockInput(True)`。这是 User32 的全局阻塞，只能被同线程的
`BlockInput(False)` 解开，**或者按 Ctrl+Alt+Del**。所以必须：
  1. BlockInput 在专用线程里调，线程活着锁才在；线程一死自动解除。
  2. 提供一个 watchdog：会话断了、进程要退了，务必解除。
     （Ctrl+Alt+Del 是用户最后的逃生门，我们保留它 —— 这是安全底线，
       也是 Windows 的设计意图，绕过去会让人在真机上永远解不开。）
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
import typing as t

log = logging.getLogger("privacy")

u = ctypes.windll.user32
k32 = ctypes.windll.kernel32

HWND_BROADCAST = 0xFFFF
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170
MONITOR_OFF = 2
MONITOR_ON = -1

# 显示器电源规划（powercfg）方案 GUID
GUID_VIDEO_SUBGROUP = "7516b95f-f776-4464-8c53-06167f40cc99"
GUID_CONSOLELOCK = "8c7461ef-2b13-4829-bf35-728b02fd72a4"

_state = {
    "screen_off": False,
    "input_locked": False,
    "lock_thread": None,
    "since": 0.0,
}
_lock = threading.RLock()
_input_thread: t.Optional[threading.Thread] = None
_input_stop = threading.Event()


# ---------------------------------------------------------------- 屏幕
def screen_off() -> t.Tuple[bool, str]:
    """切断显示器输出。抓屏不受影响。"""
    try:
        u.SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER,
                       MONITOR_OFF)
        with _lock:
            _state["screen_off"] = True
            _state["since"] = time.time()
        log.info("monitor power off issued")
        return True, "本机屏幕已熄灭（推流正常）"
    except Exception as e:
        log.warning("screen_off failed: %s", e)
        return False, str(e)


def screen_on() -> t.Tuple[bool, str]:
    try:
        u.SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER,
                       MONITOR_ON)
        with _lock:
            _state["screen_off"] = False
        log.info("monitor power on issued")
        return True, "本机屏幕已点亮"
    except Exception as e:
        return False, str(e)


def prevent_display_sleep(enable: bool = True) -> t.Tuple[bool, str]:
    """会话期间阻止系统自动关屏/睡眠。

    远控最烦的就是"刚连上被控端自己睡过去了"。用 SetThreadExecutionState
    持续续命。注意这个标记随线程结束失效，所以要放在常驻线程里。
    """
    try:
        ES_CONTINUOUS = 0x80000000
        ES_DISPLAY_REQUIRED = 0x00000002
        ES_SYSTEM_REQUIRED = 0x00000001
        flags = ES_CONTINUOUS
        if enable:
            flags |= ES_DISPLAY_REQUIRED | ES_SYSTEM_REQUIRED
        k32.SetThreadExecutionState(ctypes.c_uint(flags))
        return True, "已阻止休眠" if enable else "已恢复自动休眠"
    except Exception as e:
        return False, str(e)


# ---------------------------------------------------------------- 键鼠
def _input_loop():
    """BlockInput 必须在调用它的线程还活着时持续生效。"""
    try:
        ok = bool(u.BlockInput(True))
        with _lock:
            _state["input_locked"] = ok
        log.info("BlockInput(True) -> %s (thread=%s)", ok,
                 threading.current_thread().name)
    except Exception as e:
        log.warning("BlockInput failed: %s", e)
        with _lock:
            _state["input_locked"] = False
        return

    # 挂着不动，等 stop 信号。线程一退，阻塞自动解除。
    while not _input_stop.wait(0.5):
        pass

    try:
        u.BlockInput(False)
    except Exception:
        pass
    with _lock:
        _state["input_locked"] = False
    log.info("BlockInput released")


def lock_input() -> t.Tuple[bool, str]:
    global _input_thread
    with _lock:
        if _state["input_locked"]:
            return True, "本机键鼠已锁定"
    _input_stop.clear()
    _input_thread = threading.Thread(target=_input_loop, daemon=True,
                                     name="PrivacyInputLock")
    _input_thread.start()
    time.sleep(0.25)
    with _lock:
        ok = _state["input_locked"]
    return (ok, "本机键鼠已锁定（Ctrl+Alt+Del 可强制解除）" if ok
            else "锁定失败：可能被安全软件拦截")


def unlock_input() -> t.Tuple[bool, str]:
    _input_stop.set()
    th = _input_thread
    if th and th.is_alive():
        th.join(timeout=1.5)
    try:
        u.BlockInput(False)
    except Exception:
        pass
    with _lock:
        _state["input_locked"] = False
    return True, "本机键鼠已解锁"


def is_input_locked() -> bool:
    with _lock:
        return bool(_state["input_locked"])


# ---------------------------------------------------------------- 组合
def privacy_on(black_screen: bool = True,
               lock_kb: bool = True) -> dict:
    out = {}
    if black_screen:
        ok, msg = screen_off()
        out["screen"] = msg
    if lock_kb:
        ok, msg = lock_input()
        out["input"] = msg
    prevent_display_sleep(True)
    return out


def privacy_off() -> dict:
    out = {}
    ok, msg = screen_on()
    out["screen"] = msg
    ok, msg = unlock_input()
    out["input"] = msg
    prevent_display_sleep(False)
    return out


def status() -> dict:
    with _lock:
        return {
            "screen_off": _state["screen_off"],
            "input_locked": _state["input_locked"],
            "since": _state["since"],
        }


# ---------------------------------------------------------------- 守护
_atexit_registered = False


def register_shutdown_guard():
    """进程退出时一定要解除锁定，否则用户被锁在门外。"""
    global _atexit_registered
    if _atexit_registered:
        return
    import atexit

    def _cleanup():
        try:
            screen_on()
        except Exception:
            pass
        try:
            _input_stop.set()
        except Exception:
            pass
        try:
            unlock_input()
        except Exception:
            pass
        try:
            prevent_display_sleep(False)
        except Exception:
            pass

    atexit.register(_cleanup)
    _atexit_registered = True


register_shutdown_guard()
