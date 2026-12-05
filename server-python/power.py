# -*- coding: utf-8 -*-
"""电源与锁屏控制。

安全边界
--------
所有动作都从**独立的命令行进程**发起，不在主进程里直接调
`ExitWindowsEx`。原因：

* `ExitWindowsEx` 需要 `SE_SHUTDOWN_NAME` 特权，主进程在 PyInstaller
  打包后拿到特权的成功率不稳定（实测部分机器直接静默失败）。
* 用 `shutdown.exe` / `rundll32` 子进程，返回值清晰、错误可读，
  而且崩溃也不会带崩远控主进程。
* 睡眠/休眠必须 `SetSuspendState`，只能 `rundll32 powrprof.dll`。

每个动作都会写审计日志（谁、什么时候、执行了什么），商业远控软件必须
留下这条痕迹。
"""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import time
import typing as t

log = logging.getLogger("power")

# 屏蔽 Windows 关机时给所有进程的"阻止关机"机会，
# 否则会被其他程序（比如未保存的 Office）拦下
SHUTDOWN_FLAGS = {
    "shutdown": ["/s", "/t", "0", "/f"],
    "reboot": ["/r", "/t", "0", "/f"],
    "logoff": ["/l", "/f"],
}

CREATE_NO_WINDOW = 0x08000000

_audit: t.List[dict] = []


def _run(args: t.List[str], timeout: float = 6.0) -> t.Tuple[bool, str]:
    try:
        kw = {}
        if sys.platform == "win32":
            kw["creationflags"] = CREATE_NO_WINDOW
        p = subprocess.run(args, capture_output=True, text=True,
                           timeout=timeout, **kw)
        out = (p.stdout or "").strip() + " " + (p.stderr or "").strip()
        ok = p.returncode == 0
        if not ok:
            log.warning("cmd failed rc=%d: %s -> %s", p.returncode,
                        " ".join(args), out.strip())
        return ok, out.strip()
    except subprocess.TimeoutExpired:
        # 关机命令超时是常态：系统正在关闭，进程被挂住
        return True, "timeout (通常表示系统正在关闭)"
    except Exception as e:
        log.warning("cmd error: %s", e)
        return False, str(e)


def _audit_log(action: str, ok: bool, detail: str = ""):
    _audit.append({"ts": time.time(), "action": action, "ok": ok,
                   "detail": detail[:200]})
    if len(_audit) > 50:
        _audit.pop(0)
    log.info("[power] %s ok=%s %s", action, ok, detail[:120])


# ---------------------------------------------------------------- 关机类
def shutdown(delay: int = 0) -> t.Tuple[bool, str]:
    args = ["shutdown", "/s", "/t", str(max(0, int(delay))), "/f"]
    ok, out = _run(args, timeout=5)
    _audit_log("shutdown", ok, out)
    return ok, out or "已发出关机指令"


def reboot(delay: int = 0) -> t.Tuple[bool, str]:
    args = ["shutdown", "/r", "/t", str(max(0, int(delay))), "/f"]
    ok, out = _run(args, timeout=5)
    _audit_log("reboot", ok, out)
    return ok, out or "已发出重启指令"


def logoff() -> t.Tuple[bool, str]:
    ok, out = _run(["shutdown", "/l", "/f"], timeout=5)
    _audit_log("logoff", ok, out)
    return ok, out or "已发出注销指令"


def lock() -> t.Tuple[bool, str]:
    """锁屏。User32.LockWorkStation 是本机调用，不需要子进程。"""
    try:
        ok = bool(ctypes.windll.user32.LockWorkStation())
        _audit_log("lock", ok)
        return ok, "已锁定" if ok else "锁定失败"
    except Exception as e:
        _audit_log("lock", False, str(e))
        return False, str(e)


def sleep(hibernate: bool = False) -> t.Tuple[bool, str]:
    """睡眠 / 休眠。

    必须用 rundll32 powrprof.dll,SetSuspendState —— 直接调 API 会因为
    进程没有 SE_SHUTDOWN 特权而静默失败。

    SetSuspendState(Hibernate, ForceCritical, DisableWakeEvent)
      Hibernate=0 → 睡眠；=1 → 休眠（需系统已启用休眠）
    """
    args = ["rundll32.exe", "powrprof.dll,SetSuspendState",
            "1" if hibernate else "0", "1", "0"]
    ok, out = _run(args, timeout=6)
    name = "hibernate" if hibernate else "sleep"
    _audit_log(name, ok, out)
    if not ok and hibernate:
        # 系统没开休眠时退回睡眠，总比什么都不做强
        log.info("hibernate unavailable, falling back to sleep")
        return sleep(False)
    return ok, out or ("已进入休眠" if hibernate else "已进入睡眠")


# ---------------------------------------------------------------- 辅助
def cancel_pending() -> t.Tuple[bool, str]:
    """撤销正在倒计时的关机（误操作时救一命）。"""
    ok, out = _run(["shutdown", "/a"], timeout=4)
    _audit_log("cancel", ok, out)
    return ok, out or "已撤销计划关机"


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def can_hibernate() -> bool:
    """读注册表判断休眠是否可用，避免点下去没反应。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\Power") as k:
            v, _ = winreg.QueryValueEx(k, "HibernateEnabled")
            return bool(v)
    except Exception:
        return False


def status() -> dict:
    return {
        "admin": is_admin(),
        "hibernate_enabled": can_hibernate(),
        "platform": sys.platform,
        "user": os.environ.get("USERNAME", ""),
        "audit": list(_audit[-10:]),
    }


def execute(action: str, **kw) -> t.Tuple[bool, str]:
    """统一入口，供 InputDispatcher 调用。"""
    a = (action or "").lower()
    if a in ("shutdown", "poweroff"):
        return shutdown(kw.get("delay", 0))
    if a in ("reboot", "restart"):
        return reboot(kw.get("delay", 0))
    if a == "sleep":
        return sleep(False)
    if a == "hibernate":
        return sleep(True)
    if a in ("logoff", "logout"):
        return logoff()
    if a in ("lock", "lockscreen"):
        return lock()
    if a == "cancel":
        return cancel_pending()
    return False, "unknown power action: %s" % action
