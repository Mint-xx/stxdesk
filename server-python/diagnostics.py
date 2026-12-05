# -*- coding: utf-8 -*-
"""自检与一键修复。

商业远控软件最怕"看起来装好了、连上去按键不动"。所以这里把最容易坏
的 6 个环节全部做成可检测、可自动修复的项目，UI 上给一个「一键检查」。

检查项
------
1. 端口占用        信令端口能不能 bind（防火墙/残留进程）
2. 输入引擎        InputWorker 桌面切换、SendInput 是否成功
3. 屏幕捕获        mss 能否抓帧、分辨率是否正常
4. 剪贴板          读写是否正常
5. 开机自启        注册表项是否存在且指向正确路径
6. 防火墙规则      Windows 防火墙是否放通了本进程

修复动作
--------
* 端口被占用 → 找出占用进程并提示（不自动杀，避免误伤）
* 输入引擎失败 → 重新建 worker
* 自启缺失 → 写注册表（HKCU 不需要管理员）
* 防火墙被拦 → netsh advfirewall 加规则（需要管理员，失败会明确说明）
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import socket
import subprocess
import sys
import time
import typing as t
from pathlib import Path

log = logging.getLogger("diagnostics")

APP_NAME = "stxdesk"
REG_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
CREATE_NO_WINDOW = 0x08000000


def _run(args: t.List[str], timeout: float = 8.0) -> t.Tuple[int, str]:
    try:
        kw = {}
        if sys.platform == "win32":
            kw["creationflags"] = CREATE_NO_WINDOW
        p = subprocess.run(args, capture_output=True, timeout=timeout, **kw)
        out = b""
        for enc in ("gbk", "utf-8", "latin-1"):
            try:
                out = p.stdout.decode(enc)
                break
            except Exception:
                continue
        return p.returncode, out
    except Exception as e:
        return -1, str(e)


# ---------------------------------------------------------------- 1. 端口
def check_port(port: int, host: str = "0.0.0.0") -> dict:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, int(port)))
        s.close()
        return {"ok": True, "detail": "端口 %d 可用" % port}
    except OSError as e:
        # 如果是本进程已经在监听，那其实是正常的
        if getattr(e, "winerror", 0) == 10048:
            who = who_uses_port(port)
            return {"ok": False, "code": "in_use",
                    "detail": "端口 %d 已被占用%s" % (port, who),
                    "hint": "关闭占用进程，或在设置里换一个端口"}
        return {"ok": False, "code": "bind_fail", "detail": str(e)}


def who_uses_port(port: int) -> str:
    rc, out = _run(["netstat", "-ano", "-p", "TCP"])
    if rc != 0:
        return ""
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        local = parts[1]
        if local.endswith(":%d" % port):
            pid = parts[-1]
            if pid.isdigit() and pid != "0":
                name = ""
                try:
                    name = _process_name(int(pid))
                except Exception:
                    pass
                return "（PID %s %s）" % (pid, name)
    return ""


def _process_name(pid: int) -> str:
    rc, out = _run(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"])
    if rc == 0 and out:
        first = out.strip().splitlines()[0] if out.strip() else ""
        cells = [c.strip('"') for c in first.split('","')]
        if cells:
            return cells[0].strip('"')
    return ""


# ---------------------------------------------------------------- 2. 输入引擎
def check_input() -> dict:
    try:
        import input.input_engine as IE
        import input.input_worker as IW
    except Exception as e:
        return {"ok": False, "code": "import", "detail": "输入模块导入失败: %s" % e,
                "hint": "打包时 input_engine / input_worker 必须进 hiddenimports"}

    try:
        worker = IW.InputWorker(IE)
        st = worker.status()
        ok_desktop = bool(st.get("desktop_ok"))

        if not ok_desktop:
            detail = "无法切到输入桌面: %s" % st.get("desktop_err")
            worker.stop()
            return {"ok": False, "code": "desktop", "detail": detail,
                    "hint": "若当前在锁屏/切换用户界面，解锁后再试"}

        # ★ 必须在 worker 线程里调。
        #   主线程（尤其是已创建过窗口/GDI 对象的线程）上 SetThreadDesktop
        #   必然失败，SendInput 跟着返回 0，err=5 —— 这就是"自检误报
        #   输入坏掉"的根因。
        #
        # ★ 而且不能只测 SendInput。SendInput 在某些环境（服务会话、
        #   部分沙箱/无 UIAccess 场景）会稳定返回 err=5，但 PostMessage
        #   兜底完全可用 —— 用户能正常操作。所以这里测**整条降级链**：
        #   press_key 内部依次尝试 SendInput → keybd_event → PostMessage。
        # ★ 用 F13 当探针：VK_F13(0x7C) 在标准键盘上不存在，
        #   任何程序都不会响应它，但注入链路是完整走一遍的。
        #   （scrolllock 不在 input_engine 的 VK 表里，不能用。）
        ok_call, packed = worker.call(IE.press_key, "f13", timeout=4.0)
        if isinstance(packed, tuple):
            inner_ok, inner_method = packed
        else:
            inner_ok, inner_method = bool(ok_call), str(packed)

        detail = "desktop=%s method=%s tid=%s" % (
            st.get("desktop_name"), inner_method, st.get("thread_id"))
        worker.stop()

        if not inner_ok:
            return {"ok": False, "code": "inject",
                    "detail": "全部注入策略失败: %s" % inner_method,
                    "hint": "检查是否有安全软件拦截；或以管理员身份运行"}
        # 走的是降级链（非 SendInput）时给个提示，但不判失败
        note = ""
        if "postmessage" in str(inner_method):
            note = "（当前用 PostMessage 兜底，功能正常；" \
                   "以管理员身份运行可切回 SendInput）"
        return {"ok": True, "detail": detail + note}
    except Exception as e:
        return {"ok": False, "code": "exception", "detail": str(e)}


# ---------------------------------------------------------------- 3. 抓屏
def check_screen() -> dict:
    try:
        import mss
        import numpy as np
        with mss.mss() as sct:
            mons = sct.monitors
            if len(mons) < 2:
                return {"ok": False, "code": "no_monitor",
                        "detail": "未检测到显示器"}
            shot = sct.grab(mons[1])
            arr = np.frombuffer(shot.rgb, dtype=np.uint8)
            if arr.size != shot.width * shot.height * 3:
                return {"ok": False, "code": "bad_frame",
                        "detail": "帧数据大小不符"}
        return {"ok": True,
                "detail": "%d 台显示器，主屏 %dx%d" % (
                    len(mons) - 1, shot.width, shot.height)}
    except Exception as e:
        return {"ok": False, "code": "exception", "detail": str(e)}


# ---------------------------------------------------------------- 4. 剪贴板
def check_clipboard() -> dict:
    try:
        import pyperclip
        original = pyperclip.paste()
        probe = "stxdesk-probe-%d" % int(time.time())
        pyperclip.copy(probe)
        back = pyperclip.paste()
        # 还原，别把用户的剪贴板弄丢
        try:
            if original:
                pyperclip.copy(original)
        except Exception:
            pass
        if back != probe:
            return {"ok": False, "code": "mismatch",
                    "detail": "写入后读回不一致"}
        return {"ok": True, "detail": "读写正常"}
    except Exception as e:
        return {"ok": False, "code": "exception", "detail": str(e)}


# ---------------------------------------------------------------- 5. 自启
def exe_path() -> str:
    """当前可执行文件路径。PyInstaller 打包后是 exe，否则是 python。"""
    if getattr(sys, "frozen", False):
        return sys.executable
    return os.path.abspath(sys.argv[0])


def startup_command() -> str:
    """开机自启命令行。

    ★ 必须用 VBS 包装而不是 `python.exe app.py`：
      裸命令行会闪一个黑框，用户会以为中毒。VBS 用 WScript.Shell.Run
      带窗口模式 0，完全静默。
    """
    exe = exe_path()
    if getattr(sys, "frozen", False):
        return '"%s" --tray' % exe
    py = sys.executable
    return '"%s" "%s" --tray' % (py, exe)


def check_startup() -> dict:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN) as k:
            try:
                val, _ = winreg.QueryValueEx(k, APP_NAME)
            except FileNotFoundError:
                return {"ok": False, "code": "missing",
                        "detail": "未设置开机自启",
                        "hint": "点「修复」写入 HKCU\\...\\Run"}
        want = startup_command()
        if os.path.normcase(val.strip()) != os.path.normcase(want.strip()):
            return {"ok": False, "code": "stale",
                    "detail": "自启路径已失效（程序被移动过？）",
                    "hint": "点「修复」重写", "current": val, "expect": want}
        return {"ok": True, "detail": "已随系统启动"}
    except Exception as e:
        return {"ok": False, "code": "exception", "detail": str(e)}


def fix_startup(enable: bool = True) -> dict:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN, 0,
                            winreg.KEY_SET_VALUE) as k:
            if enable:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ,
                                  startup_command())
                return {"ok": True, "detail": "已写入开机自启"}
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass
            return {"ok": True, "detail": "已取消开机自启"}
    except Exception as e:
        return {"ok": False, "detail": str(e)}


# ---------------------------------------------------------------- 6. 防火墙
def check_firewall(port: int) -> dict:
    rc, out = _run(["netsh", "advfirewall", "show", "rule",
                    "name=%s" % APP_NAME])
    if rc == 0 and APP_NAME in out:
        return {"ok": True, "detail": "防火墙规则已存在"}
    return {"ok": False, "code": "no_rule",
            "detail": "未添加防火墙规则（首次连接时 Windows 可能弹窗）",
            "hint": "点「修复」自动添加；需要管理员权限"}


def fix_firewall(port: int) -> dict:
    if not is_admin():
        return {"ok": False, "detail": "需要管理员权限",
                "hint": "右键以管理员身份运行后重试"}
    exe = exe_path()
    rc, out = _run(["netsh", "advfirewall", "firewall", "add", "rule",
                    "name=%s" % APP_NAME, "dir=in", "action=allow",
                    "program=%s" % exe, "enable=yes"])
    if rc != 0:
        return {"ok": False, "detail": out.strip() or "netsh 失败"}
    # 信令端口也放通（UDP 用于 WebRTC，TCP 用于信令）
    for proto in ("TCP", "UDP"):
        _run(["netsh", "advfirewall", "firewall", "add", "rule",
              "name=%s-%s-%d" % (APP_NAME, proto, port), "dir=in",
              "action=allow", "protocol=%s" % proto, "localport=%d" % port])
    return {"ok": True, "detail": "已添加防火墙规则"}


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ---------------------------------------------------------------- 汇总
CHECKS = ("port", "input", "screen", "clipboard", "startup", "firewall")


def run_all(port: int = None, include_firewall: bool = True) -> dict:
    from config import CFG
    port = int(port or CFG.get("port"))
    results: t.Dict[str, dict] = {}

    def _wrap(name, fn, *a, **kw):
        t0 = time.time()
        try:
            r = fn(*a, **kw)
        except Exception as e:
            r = {"ok": False, "code": "crash", "detail": str(e)}
        r["ms"] = int((time.time() - t0) * 1000)
        r["name"] = name
        results[name] = r

    _wrap("port", check_port, port)
    _wrap("input", check_input)
    _wrap("screen", check_screen)
    _wrap("clipboard", check_clipboard)
    _wrap("startup", check_startup)
    if include_firewall:
        _wrap("firewall", check_firewall, port)

    failed = [k for k, v in results.items() if not v.get("ok")]
    return {
        "ok": not failed,
        "failed": failed,
        "total": len(results),
        "passed": len(results) - len(failed),
        "results": results,
        "admin": is_admin(),
        "exe": exe_path(),
        "port": port,
    }


def auto_fix(port: int = None) -> dict:
    """一键修复能自动处理的部分。跑完再自检一次。"""
    from config import CFG
    port = int(port or CFG.get("port"))
    actions = []

    r = check_startup()
    if not r.get("ok"):
        actions.append(("startup", fix_startup(True)))

    # 端口被占用不自动杀进程（太危险），只报告
    pr = check_port(port)
    if not pr.get("ok"):
        actions.append(("port", pr))

    if not check_firewall(port).get("ok"):
        actions.append(("firewall", fix_firewall(port)))

    after = run_all(port)
    return {
        "actions": [{"item": k, "result": v} for k, v in actions],
        "after": after,
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(run_all(), ensure_ascii=False, indent=2))
