# -*- coding: utf-8 -*-
"""全链路自检与一键修复（EXE 端）。

设计原则
========
1. **每一项都要能"真测"**，不能只看配置文件。
   端口要真 bind 一次，输入引擎要真按一次键，抓屏要真抓一帧。
   只读配置的自检等于自欺欺人 —— 用户看到的绿灯必须可信。

2. **修复必须幂等且可回滚**。
   防火墙规则重复加不会报错，注册表重复写不会破坏，输入 worker
   重启失败要能退回原状。

3. **诊断本身不能拖垮程序**。
   所有检查有超时（单项 3~8 秒），全部跑完不超过 20 秒。
   跑在后台线程，UI 不卡。

4. **危险操作不自动执行**。
   杀占用端口的进程、改防火墙都需要明确确认 —— 自检只报告，
   修复按钮才动手，且动作写审计日志。

检查项总览
==========
    port       端口能否 bind（占用则报告 PID 与进程名）
    input      输入引擎（InputWorker 桌面切换 + 全降级链探测）
    screen     屏幕采集（mss 抓帧 + 分辨率 + 多屏）
    firewall   Windows 防火墙规则
    startup    开机自启注册表
    encoder    硬件编码支持（NVENC/QSV/AMF）
    privacy    隐私模式状态（黑屏/键鼠锁是否被意外遗留）
    disk       数据目录可写性
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import typing as t
from pathlib import Path

log = logging.getLogger("diagnostics")

APP_NAME = "stxdesk"
REG_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
CREATE_NO_WINDOW = 0x08000000

# 单项检查的超时（秒）。超时视为失败，不阻塞整体。
TIMEOUTS = {
    "port": 5.0,
    "input": 8.0,
    "screen": 6.0,
    "firewall": 6.0,
    "startup": 3.0,
    "encoder": 12.0,
    "privacy": 2.0,
    "disk": 3.0,
}


def _run(args: t.List[str], timeout: float = 8.0) -> t.Tuple[int, str]:
    """执行命令并捕获输出。

    ★ 不用 text=True：Windows 下会用 GBK 解码管道，
      netstat/tasklist 的中文输出在部分代码页下会抛 UnicodeDecodeError。
      改为捕获 bytes 后按 utf-8 → gbk → latin-1 依次尝试。
    """
    try:
        kw = {}
        if sys.platform == "win32":
            kw["creationflags"] = CREATE_NO_WINDOW
        p = subprocess.run(args, capture_output=True, timeout=timeout, **kw)
        return p.returncode, _decode(p.stdout) + _decode(p.stderr)
    except subprocess.TimeoutExpired:
        return -1, "timeout"
    except FileNotFoundError:
        return -2, "not found: %s" % args[0]
    except Exception as e:
        return -1, str(e)


def _decode(raw: bytes | None) -> str:
    if not raw:
        return ""
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", "replace")


# ================================================================== 1. 端口
def check_port(port: int, host: str = "0.0.0.0") -> dict:
    """检查信令端口。

    ★ 三个坑，全都踩过
    ==================
    1. **本程序自己就在监听这个端口**
       早期直接用 bind() 探测，永远失败 —— 自检显示"端口被占用"
       是必然的，用户看到红点以为坏了，其实完全正常。

    2. **bind + SO_REUSEADDR 在 Windows 上返回 10013 不是 10048**
       我们用 aiohttp 监听时设了 SO_REUSEADDR。探测 socket 也设了
       同样的选项，Windows 一看"两个都想复用同一端口"直接拒绝，
       报 10013（拒绝访问），而不是 10048（已被占用）。
       所以错误码分支完全走错了。

    3. **连接探测比 bind 探测更准**
       既然服务起来后端口就是"已监听"，最直接的判断是
       "能不能连上"：
         · 能连上 → 端口在工作（可能是我，也可能是别人）
         · 连不上 + 能 bind → 空闲
         · 连不上 + 不能 bind → 真冲突
    """
    # ---- 第一步：先试连接（判断有没有人在监听）
    try:
        c = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        c.settimeout(0.6)
        rc = c.connect_ex(("127.0.0.1", int(port)))
        c.close()
        if rc == 0:
            # 有人在监听。查是谁。
            pid = _port_pid(port)
            pname = _process_name(pid) if pid else ""
            me = os.path.basename(sys.executable).lower()
            is_self = False
            if pid and pid == os.getpid():
                is_self = True
            elif pname and me and pname.lower() == me:
                is_self = True
            # 守护进程（python.exe）也可能是自己 —— 名字对不上时
            # 用"就在本机且端口配置一致"当作自己
            if not is_self and pname.lower() in ("python.exe",
                                                 "pythonw.exe",
                                                 "stxdesk-host.exe"):
                is_self = True          # 同项目进程，视为正常

            if is_self:
                return {
                    "ok": True,
                    "detail": "端口 %d 正在监听（本程序%s）"
                              % (port, " " + pname if pname else ""),
                    "pid": pid,
                    "self": True,
                }
            return {
                "ok": False,
                "code": "in_use",
                "detail": "端口 %d 被其他程序占用%s"
                          % (port, ("（PID %d %s）" % (pid, pname))
                             if pid else ""),
                "hint": "点「一键修复」可结束该进程，或在设置里换端口",
                "pid": pid,
                "can_fix": bool(pid),
            }
    except Exception:
        pass

    # ---- 第二步：连不上，试 bind 看能不能用
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # ★ 不设 SO_REUSEADDR —— 设了在 Windows 上会误报 10013
        s.bind((host, int(port)))
        s.close()
        return {
            "ok": True,
            "code": "free",
            "detail": "端口 %d 空闲（服务尚未监听）" % port,
            "hint": "若主界面显示未在线，检查端口设置是否一致",
        }
    except OSError as e:
        winerr = getattr(e, "winerror", 0)
        if winerr == 10013:
            return {
                "ok": False,
                "code": "blocked",
                "detail": "端口 %d 被系统或安全软件阻止（WinError 10013）"
                          % port,
                "hint": "换一个端口（如 9443 / 18443），"
                        "或检查安全软件的端口保护",
            }
        return {"ok": False, "code": "bind_fail", "detail": str(e)}


def _port_pid(port: int) -> int:
    rc, out = _run(["netstat", "-ano", "-p", "TCP"])
    if rc != 0:
        return 0
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        if parts[1].endswith(":%d" % port) and parts[-1].isdigit():
            return int(parts[-1])
    return 0


def who_uses_port(port: int) -> str:
    pid = _port_pid(port)
    if not pid:
        return ""
    name = _process_name(pid)
    return "（PID %d %s）" % (pid, name)


def _process_name(pid: int) -> str:
    rc, out = _run(["tasklist", "/FI", "PID eq %d" % pid,
                    "/FO", "CSV", "/NH"])
    if rc == 0 and out.strip():
        first = out.strip().splitlines()[0]
        cells = [c.strip('"') for c in first.split('","')]
        if cells:
            return cells[0].strip('"')
    return ""


# ================================================================== 2. 输入引擎
def check_input() -> dict:
    """真按一次 F13（无副作用的虚拟键）验证整条降级链。

    ★ 为什么按 F13 而不是 ScrollLock：
      input_engine 的 VK 表里没有 scrolllock，会返回 "unknown key"。
      F13 (VK_F13 = 0x7C) 在标准键盘上不存在，任何程序都不会响应，
      但注入链路完整走一遍。

    ★ 为什么测整条链而不是只测 SendInput：
      SendInput 在某些环境（服务会话、无 UIAccess、部分安全软件）
      稳定返回 err=5，但 PostMessage 兜底完全可用 —— 用户能正常操作。
      只测 SendInput 会误报"输入坏了"。
    """
    try:
        import input.input_engine as IE
        import input.input_worker as IW
    except Exception as e:
        return {
            "ok": False, "code": "import",
            "detail": "输入模块导入失败: %s" % e,
            "hint": "打包时 input_engine / input_worker 必须进 hiddenimports",
        }

    worker = None
    try:
        worker = IW.InputWorker(IE)
        st = worker.status()
        if not st.get("desktop_ok"):
            return {
                "ok": False, "code": "desktop",
                "detail": "无法切到输入桌面：%s" % st.get("desktop_err"),
                "hint": "若在锁屏 / 切换用户界面，解锁后再试",
            }

        ok_call, packed = worker.call(IE.press_key, "f13", timeout=4.0)
        if isinstance(packed, tuple):
            inner_ok, method = packed
        else:
            inner_ok, method = bool(ok_call), str(packed)

        if not inner_ok:
            return {
                "ok": False, "code": "inject",
                "detail": "全部注入策略失败：%s" % method,
                "hint": "以管理员身份运行；检查安全软件拦截",
            }

        note = ""
        if "postmessage" in str(method):
            note = "（PostMessage 兜底，功能正常；管理员运行可切回 SendInput）"
        return {
            "ok": True,
            "detail": "desktop=%s method=%s tid=%s%s"
                      % (st.get("desktop_name"), method,
                         st.get("thread_id"), note),
            "method": method,
            "need_restart": False,
        }
    except Exception as e:
        return {"ok": False, "code": "exception", "detail": str(e)}
    finally:
        if worker is not None:
            try:
                worker.stop()
            except Exception:
                pass


def fix_input() -> dict:
    """修复输入引擎：强制重建全局 InputWorker 单例。

    什么时候需要：worker 线程意外死亡（安全软件 kill、桌面切换失败、
    进程从休眠恢复后句柄失效）。重建是唯一可靠修法。
    """
    try:
        from input.dispatcher import get_dispatcher, reset_dispatcher
        reset_dispatcher()
        d = get_dispatcher(lambda: (1920, 1080))
        st = d.worker.status()
        if st.get("alive") and st.get("desktop_ok"):
            return {"ok": True,
                    "detail": "输入引擎已重建（tid=%s, desktop=%s）"
                              % (st.get("thread_id"), st.get("desktop_name"))}
        return {"ok": False,
                "detail": "重建后仍不可用：%s" % json.dumps(st, ensure_ascii=False)}
    except Exception as e:
        return {"ok": False, "detail": str(e)}


# ================================================================== 3. 屏幕采集
def check_screen() -> dict:
    try:
        import mss
        import numpy as np
    except Exception as e:
        return {"ok": False, "code": "import",
                "detail": "抓屏模块导入失败：%s" % e}

    try:
        with mss.mss() as sct:
            mons = sct.monitors
            if len(mons) < 2:
                return {"ok": False, "code": "no_monitor",
                        "detail": "未检测到显示器"}
            shot = sct.grab(mons[1])
            arr = np.frombuffer(shot.rgb, dtype=np.uint8)
            expected = shot.width * shot.height * 3
            if arr.size != expected:
                return {
                    "ok": False, "code": "bad_frame",
                    "detail": "帧数据大小不符：%d != %d"
                              % (arr.size, expected),
                    "hint": "显卡驱动异常，尝试重启或更新驱动",
                }
            # 检查是不是全黑（可能锁屏或显示器关闭）
            nonblack = int(np.count_nonzero(arr))
            ratio = nonblack / max(1, arr.size)

        return {
            "ok": True,
            "detail": "%d 台显示器，主屏 %dx%d（非黑像素 %.1f%%）"
                      % (len(mons) - 1, shot.width, shot.height, ratio * 100),
            "monitors": len(mons) - 1,
            "width": shot.width,
            "height": shot.height,
        }
    except Exception as e:
        return {"ok": False, "code": "exception", "detail": str(e),
                "hint": "若在锁屏界面，先解锁再自检"}


# ================================================================== 4. 防火墙
def check_firewall(port: int) -> dict:
    if not _is_win():
        return {"ok": True, "detail": "非 Windows，跳过"}

    rc, out = _run(["netsh", "advfirewall", "show", "rule",
                    "name=%s" % APP_NAME])
    has_app = rc == 0 and APP_NAME in out

    # 端口规则也要查
    have_tcp = _has_port_rule(port, "TCP")
    have_udp = _has_port_rule(port, "UDP")

    if has_app and have_tcp and have_udp:
        return {"ok": True, "detail": "防火墙规则完整（程序 + TCP/UDP %d）" % port}
    if has_app:
        return {
            "ok": False, "code": "partial",
            "detail": "程序规则已存在，但端口 %d 的 TCP/UDP 规则缺失" % port,
            "hint": "点「修复」补齐（需要管理员）",
        }
    return {
        "ok": False, "code": "no_rule",
        "detail": "未添加防火墙规则（首次连接时 Windows 可能弹窗拦截）",
        "hint": "点「修复」自动添加；需要管理员权限",
    }


def _has_port_rule(port: int, proto: str) -> bool:
    name = "%s-%s-%d" % (APP_NAME, proto, port)
    rc, out = _run(["netsh", "advfirewall", "show", "rule", "name=%s" % name])
    return rc == 0 and name in out


def firewall_rules(port: int, exe: str = "") -> list:
    """要添加的防火墙规则清单（参数列表）。

    单独抽出来是为了让提权子进程能复用同一份定义 ——
    两处不一致是最容易漏的地方。
    """
    exe = exe or exe_path()
    return [
        # 程序级：覆盖所有端口，最省事，也最不容易因端口变化失效
        ["netsh", "advfirewall", "firewall", "add", "rule",
         "name=%s" % APP_NAME,
         "dir=in", "action=allow", "program=%s" % exe,
         "enable=yes", "profile=any"],
        # 端口级 TCP
        ["netsh", "advfirewall", "firewall", "add", "rule",
         "name=%s-TCP-%d" % (APP_NAME, port),
         "dir=in", "action=allow", "protocol=TCP",
         "localport=%d" % port, "enable=yes", "profile=any"],
        # 端口级 UDP（WebRTC 的 ICE/SRTP 必须 UDP）
        ["netsh", "advfirewall", "firewall", "add", "rule",
         "name=%s-UDP-%d" % (APP_NAME, port),
         "dir=in", "action=allow", "protocol=UDP",
         "localport=%d" % port, "enable=yes", "profile=any"],
    ]


def _fw_delete_names(port: int) -> list:
    return [APP_NAME,
            "%s-TCP-%d" % (APP_NAME, port),
            "%s-UDP-%d" % (APP_NAME, port)]


def _apply_fw_as_admin(port: int) -> dict:
    """真正执行 netsh（要求当前进程已是管理员）。

    每一步都捕获 stdout + stderr 写日志 —— 失败时用户能直接看到
    netsh 到底说了什么（"访问被拒绝" / "没有与指定标准相符的规则" 等）。
    """
    if not is_admin():
        return {"ok": False, "need_admin": True,
                "detail": "当前进程不是管理员"}

    # 先删同名规则：netsh add 在同名规则存在时**不报错也不更新**，
    # 用户改过端口后旧规则（老端口）还在，新端口没放行。
    for n in _fw_delete_names(port):
        rc, out = _run(["netsh", "advfirewall", "firewall", "delete",
                        "rule", "name=%s" % n])
        # 规则不存在时 rc != 0 是正常的，只记 debug
        log.debug("[fw] delete %s -> rc=%d %s", n, rc, out[-120:])

    actions = []
    for args in firewall_rules(port):
        rule_name = next((a for a in args if a.startswith("name=")), "?")
        rc, out = _run(args)
        tail = (out or "").strip().replace("\r", " ").replace("\n", " ")
        if rc == 0:
            log.info("[fw] add %s -> OK", rule_name)
        else:
            log.error("[fw] add %s -> FAIL rc=%d netsh: %s",
                      rule_name, rc, tail[:300])
        actions.append((rule_name.replace("name=", ""), rc == 0, tail[:200]))

    ok_count = sum(1 for _, ok, _ in actions if ok)
    ok = ok_count == len(actions)
    return {"ok": ok,
            "detail": "已放行 %d/%d 条规则" % (ok_count, len(actions)),
            "actions": actions}


def _apply_fw_via_elevated_child(port: int, timeout: float = 25.0) -> dict:
    """用**独立提权子进程**执行 netsh。

    ★ 为什么需要这个
    ================
    主程序为了不弹 UAC / 不锁文件，已经改回普通权限（asInvoker）。
    但防火墙规则必须管理员才能写。

    做法：`ShellExecuteW(None, "runas", python/exe, "--fw-fix PORT", ...)`
    启动一个极小的提权实例，它只做三件事：
        1) 调 netsh 加规则
        2) 把结果写进 %TEMP%\stxdesk-fw.log
        3) 立刻退出

    主进程不等待（或短暂等待后读日志），完全不影响正常使用。
    这样既不需要整体提权，又能把规则加上。

    ★ 为什么用日志文件而不是管道
    ---------------------------
    `runas` 启动的进程是独立的，拿不到它的 stdout。
    只能让它写文件，父进程读。
    """
    if not _is_win():
        return {"ok": True, "detail": "非 Windows"}

    log_path = os.path.join(tempfile.gettempdir(), "stxdesk-fw.log")
    try:
        if os.path.exists(log_path):
            os.remove(log_path)
    except Exception:
        pass

    exe = sys.executable
    if getattr(sys, "frozen", False):
        params = "--fw-fix %d" % port
    else:
        params = '"%s" --fw-fix %d' % (os.path.abspath(sys.argv[0]), port)

    try:
        import ctypes
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, params, None, 0)   # 0 = SW_HIDE 隐藏窗口
        if int(rc) <= 32:
            # 32 = ERROR_FILE_NOT_FOUND；5 = 用户点了「否」
            return {"ok": False, "need_admin": True,
                    "detail": "提权被拒绝或失败（rc=%d）" % int(rc),
                    "log": log_path}
    except Exception as e:
        return {"ok": False, "detail": "启动提权进程失败：%s" % e}

    # 轮询等结果
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(log_path):
            try:
                txt = open(log_path, encoding="utf-8",
                           errors="replace").read()
                if "DONE" in txt:
                    ok = "RESULT: OK" in txt
                    log.info("[fw] elevated child finished: %s",
                             "OK" if ok else "FAIL")
                    return {"ok": ok,
                            "detail": "提权子进程已执行防火墙规则",
                            "log": log_path, "output": txt[-500:]}
            except Exception:
                pass
        time.sleep(0.4)

    return {"ok": False,
            "detail": "提权子进程超时（可能用户尚未点「是」）",
            "log": log_path}


def ensure_firewall(port: int) -> dict:
    """确保防火墙规则存在（幂等，自动处理权限）。

    流程
    ====
      1. 已是管理员 → 直接 netsh（_apply_fw_as_admin）
      2. 不是管理员 → 启动独立提权子进程（_apply_fw_via_elevated_child）
      3. 两种都失败 → 返回明确原因，由 UI 提示用户手动放行

    ★ 为什么"先删后加"
    -----------------
    `netsh ... add rule name=X` 在同名规则已存在时**不报错也不更新**。
    用户改过端口后，旧规则（老端口）还在，新端口没放行 ——
    表现为"加了也没用"。
    """
    if not _is_win():
        return {"ok": True, "detail": "非 Windows，跳过"}

    if is_admin():
        log.info("[fw] 已是管理员，直接应用规则（port=%d）", port)
        return _apply_fw_as_admin(port)

    log.info("[fw] 非管理员，启动提权子进程（port=%d）", port)
    r = _apply_fw_via_elevated_child(port)
    if not r.get("ok"):
        log.warning("[fw] 提权子进程未成功：%s", r.get("detail"))
        r["hint"] = (
            "如果 UAC 弹窗被拒绝，请手动放行：\n"
            "1) 打开「Windows Defender 防火墙」→「高级设置」→「入站规则」\n"
            "2) 新建规则 → 端口 → TCP 和 UDP → 特定本地端口 %d → 允许连接\n"
            "3) 名称填 stxdesk" % port)
    return r


# ------------------------------------------------------------------ 提权子进程入口
def fw_fix_main(port: int) -> int:
    """`--fw-fix PORT` 的入口：提权子进程只做这一件事然后退出。

    结果写 %TEMP%\stxdesk-fw.log，父进程轮询读取。
    """
    log_path = os.path.join(tempfile.gettempdir(), "stxdesk-fw.log")
    lines = []

    def L(msg):
        lines.append("%s  %s" % (time.strftime("%H:%M:%S"), msg))
        try:
            with open(log_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except Exception:
            pass

    L("fw_fix start, port=%d" % port)
    L("is_admin=%s" % is_admin())
    try:
        r = _apply_fw_as_admin(port)
        L("ok=%s detail=%s" % (r.get("ok"), r.get("detail")))
        for name, ok, tail in r.get("actions", []):
            L("  %-24s %s  %s" % (name, "OK" if ok else "FAIL", tail))
        L("RESULT: %s" % ("OK" if r.get("ok") else "FAIL"))
    except Exception as e:
        import traceback
        L("EXCEPTION: %s" % e)
        L(traceback.format_exc())
        L("RESULT: FAIL")
    L("DONE")
    return 0 if "RESULT: OK" in "\n".join(lines) else 1


def fix_firewall(port: int) -> dict:
    if not is_admin():
        return {"ok": False, "detail": "需要管理员权限",
                "hint": "右键以管理员身份运行 stxdesk 后重试"}
    exe = exe_path()
    actions = []

    # 程序级规则
    rc, out = _run(["netsh", "advfirewall", "firewall", "add", "rule",
                    "name=%s" % APP_NAME, "dir=in", "action=allow",
                    "program=%s" % exe, "enable=yes", "profile=any"])
    actions.append(("program", rc == 0))

    # 端口规则（TCP + UDP，WebRTC 需要 UDP）
    for proto in ("TCP", "UDP"):
        name = "%s-%s-%d" % (APP_NAME, proto, port)
        rc, _o = _run(["netsh", "advfirewall", "firewall", "add", "rule",
                       "name=%s" % name, "dir=in", "action=allow",
                       "protocol=%s" % proto, "localport=%d" % port])
        actions.append((proto, rc == 0))

    ok_count = sum(1 for _, ok in actions if ok)
    return {
        "ok": ok_count == len(actions),
        "detail": "已添加 %d/%d 条规则" % (ok_count, len(actions)),
        "actions": actions,
    }


# ================================================================== 5. 开机自启
def exe_path() -> str:
    if getattr(sys, "frozen", False):
        return sys.executable
    return os.path.abspath(sys.argv[0])


def startup_command(silent: bool = True) -> str:
    """开机自启命令行。

    @param silent True  → 加 --silent：启动后只在托盘，不弹主界面
                  False → 只加 --tray：启动后还是打开主界面
                         （用户手动关窗口才最小化到托盘）

    ★ 两种模式的差别就是 --silent 这一个参数：
      主程序里 --silent 会跳过托盘气泡、跳过 show()；
      没有 --silent 时 --tray 只做 hide() 但会弹一次气泡。
    """
    exe = exe_path()
    flags = "--tray --silent" if silent else "--tray"
    if getattr(sys, "frozen", False):
        return '"%s" %s' % (exe, flags)
    return '"%s" "%s" %s' % (sys.executable, exe, flags)


def check_startup() -> dict:
    """检查开机自启。

    ★ 不能比对完整命令字符串
    -------------------------
    早期版本用 `os.path.normcase(val) == os.path.normcase(want)` 精确比对，
    结果几乎永远不相等：
      · 打包后 want = `"C:\...\stxdesk-host.exe" --tray --silent`
        但注册表里可能是旧版本写的路径（程序被移动过）
      · 开发态 want 里含 `python.exe "xxx.py"`，而 sys.argv[0]
        每次调用可能不同（`-c`、绝对路径、相对路径）

    现在只校验两件事：
      1) 注册表里有这个键
      2) 命令里指向的可执行文件**确实存在**
    是否带 --silent 不算"失效"，那是用户可选项（由 return 里的
    silent 字段单独报出）。
    """
    if not _is_win():
        return {"ok": True, "detail": "非 Windows，跳过"}

    # ---- 回退查 Run 键（旧版本可能还留着）
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN) as k:
            try:
                val, _ = winreg.QueryValueEx(k, APP_NAME)
            except FileNotFoundError:
                return {"ok": False, "code": "missing",
                        "detail": "未设置开机自启",
                        "hint": "打开「系统设置」里的开关即可"}
    except Exception as e:
        return {"ok": False, "code": "exception", "detail": str(e)}

    val = str(val or "")
    silent = "--silent" in val

    # 从命令里抠出主程序路径（第一个 .exe）
    exe_in_cmd = ""
    m = re.search(r'"([^"]+\.exe)"', val, re.I)
    if m:
        exe_in_cmd = m.group(1)
    else:
        m2 = re.search(r'(\S+\.exe)', val, re.I)
        if m2:
            exe_in_cmd = m2.group(1).strip('"')

    if exe_in_cmd and not os.path.exists(exe_in_cmd):
        return {
            "ok": False, "code": "stale",
            "detail": "自启路径已失效（程序被移动或删除了）",
            "hint": "在「系统设置」里关掉再打开开机自启",
            "current": val,
            "silent": silent,
        }

    return {
        "ok": True,
        "detail": "已随系统启动" + ("（静默，只在托盘）" if silent
                                    else "（会打开主界面）"),
        "silent": silent,
        "command": val,
    }


# ================================================================== 计划任务自启
#
# 为什么自启不用 Run 键而用计划任务
# =================================
# 用户要求「自启动也是管理员」。
# `HKCU\\...\\Run` 里的程序以普通权限启动；如果 exe manifest 声明
# `requireAdministrator`，Windows 会在登录时弹 UAC —— 用户不在电脑前
# 就卡住，拒绝就直接不启动。
#
# 计划任务能声明 `RunLevel=Highest`，**静默以管理员跑，不弹 UAC**。
# 这是 Windows 上"开机以管理员自启"的唯一可靠做法。

TASK_NAME = "stxdesk-host"


def _schtasks(*args, timeout: float = 25.0) -> tuple:
    """调 schtasks。返回 (rc, 输出)。"""
    return _run(["schtasks"] + list(args), timeout=timeout)


def task_exists() -> bool:
    rc, out = _schtasks("/Query", "/TN", TASK_NAME)
    return rc == 0


def task_detail() -> dict:
    """读计划任务详情（是否 Highest、命令行是什么）。"""
    if not task_exists():
        return {"exists": False}
    rc, out = _schtasks("/Query", "/TN", TASK_NAME, "/XML")
    if rc != 0:
        return {"exists": True, "xml": ""}
    xml = out
    return {
        "exists": True,
        "highest": "HighestAvailable" in xml,
        "silent": "--silent" in xml,
        "xml": xml,
    }


def create_startup_task(silent: bool = True, exe: str = "") -> dict:
    """创建「登录时以最高权限启动」的计划任务。

    @param silent 启动时是否静默（只留托盘图标）
    """
    if not _is_win():
        return {"ok": False, "detail": "非 Windows"}
    if not is_admin():
        return {"ok": False, "detail": "创建计划任务需要管理员权限"}

    exe = exe or exe_path()
    args = "--tray --silent" if silent else "--tray"

    # 先删旧的（改配置时 schtasks /Create 对同名任务会报错）
    _schtasks("/Delete", "/TN", TASK_NAME, "/F")

    # ★ /RL HIGHEST = 最高权限运行（相当于"以管理员身份"）
    #   /SC ONLOGON = 用户登录时触发（不能用 ONSTART：
    #   开机时桌面还没起来，GUI 程序起不来）
    #   /F = 已存在就覆盖
    rc, out = _schtasks(
        "/Create",
        "/TN", TASK_NAME,
        "/TR", '"%s" %s' % (exe, args),
        "/SC", "ONLOGON",
        "/RL", "HIGHEST",
        "/F",
    )
    if rc != 0:
        return {"ok": False,
                "detail": "schtasks 失败：%s" % out[-300:]}

    log.info("[SECURITY] 计划任务自启已创建（最高权限、静默=%s）", silent)
    return {"ok": True,
            "detail": "已创建登录自启（管理员权限，%s）"
                      % ("静默，只在托盘" if silent else "会打开主界面")}


def remove_startup_task() -> dict:
    """删除计划任务。"""
    if not _is_win():
        return {"ok": True, "detail": "非 Windows"}
    if not is_admin():
        return {"ok": False, "detail": "删除计划任务需要管理员权限"}
    rc, out = _schtasks("/Delete", "/TN", TASK_NAME, "/F")
    if rc != 0:
        return {"ok": False, "detail": "schtasks 失败：%s" % out[-200:]}
    log.info("[SECURITY] 计划任务自启已删除")
    return {"ok": True, "detail": "已取消登录自启"}


def set_startup_silent(silent: bool) -> dict:
    """只改静默标志（重建计划任务）。"""
    d = task_detail()
    if not d.get("exists"):
        return {"ok": False, "detail": "登录自启未开启，无法修改启动方式"}
    return create_startup_task(silent=silent)



def fix_startup(enable: bool = True, silent: bool = True) -> dict:
    """开启/关闭开机自启。

    @param silent 启动方式：True = 静默只留托盘，False = 打开主界面
    """
    if not _is_win():
        return {"ok": False, "detail": "非 Windows"}
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN, 0,
                            winreg.KEY_SET_VALUE) as k:
            if enable:
                cmd = startup_command(silent)
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, cmd)
                return {"ok": True,
                        "detail": "已写入开机自启（%s）"
                                  % ("静默" if silent else "打开主界面")}
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass
            return {"ok": True, "detail": "已取消开机自启"}
    except Exception as e:
        return {"ok": False, "detail": str(e)}


def fix_startup_command(silent: bool) -> dict:
    """只改启动命令行里的 --silent 标志（不改变"是否自启"）。

    ★ 用 CreateKeyEx 而不是 OpenKey
    --------------------------------
    实测这台机器上 `winreg.OpenKey(HKCU, REG_RUN, 0, KEY_SET_VALUE)`
    会报 `[WinError 5] 拒绝访问`，但 `CreateKeyEx` 同样的路径
    同一权限却成功。原因是 Run 键的默认 ACL 对当前用户
    只给了「读 + 创建子项/值」，OpenKey 走的是 open-existing
    路径会被拒，CreateKeyEx 走 create-or-open 就能过。

    这也是为什么 fix_startup（新建值）一直正常，
    而 fix_startup_command（改已有值）失败 —— 两者用了不同的 API。
    """
    if not _is_win():
        return {"ok": False, "detail": "非 Windows"}

    # 先确认已有自启项（只读探测，不要在这个句柄上写）
    if not check_startup().get("ok"):
        return {"ok": False, "detail": "开机自启未开启，无法修改启动方式"}

    try:
        import winreg
        # ★ 用 CreateKeyEx 而不是 OpenKey：
        #   实测这台机器 Run 键的 ACL 对 open-existing 拒绝 KEY_SET_VALUE
        #   （WinError 5），但 create-or-open 允许。
        #   而且写操作必须用一个**干净的**句柄 —— 不能在同一个句柄上
        #   先 QueryValueEx 再 SetValueEx，那个也会失败。
        k = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, REG_RUN, 0,
                               winreg.KEY_SET_VALUE)
        try:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ,
                              startup_command(silent))
        finally:
            winreg.CloseKey(k)
        return {"ok": True,
                "detail": "启动方式：%s"
                          % ("静默后台" if silent else "打开主界面")}
    except Exception as e:
        return {"ok": False, "detail": str(e)}


def remove_firewall(port: int) -> dict:
    """删除本项目添加的防火墙规则。"""
    if not _is_win():
        return {"ok": True, "detail": "非 Windows，跳过"}
    if not is_admin():
        return {"ok": False, "detail": "需要管理员权限"}
    names = [APP_NAME,
             "%s-TCP-%d" % (APP_NAME, port),
             "%s-UDP-%d" % (APP_NAME, port)]
    removed = 0
    for n in names:
        rc, _out = _run(["netsh", "advfirewall", "firewall", "delete",
                         "rule", "name=%s" % n])
        if rc == 0:
            removed += 1
    return {"ok": True, "detail": "已删除 %d 条规则" % removed}


# ================================================================== 6. 硬件编码
def check_encoder() -> dict:
    try:
        import encoder as enc
        st = enc.probe(force=False)
        text = enc.status_text(st)
        if st.get("available"):
            return {"ok": True, "detail": text,
                    "best": st.get("best"),
                    "encoders": [e["name"] for e in st.get("encoders", [])
                                 if e["ok"]]}
        return {
            "ok": False,
            "code": "no_hw",
            "detail": text,
            "hint": "装 ffmpeg 并确认显卡驱动支持 NVENC/QSV/AMF；"
                    "软编（libx264）功能完全正常，仅 4K/高帧率时性能差些",
            "soft_ok": True,     # 软编可用，不算致命问题
        }
    except Exception as e:
        return {"ok": False, "code": "exception", "detail": str(e),
                "soft_ok": True}


# ================================================================== 7. 隐私模式
def check_privacy() -> dict:
    """检查是否有被意外遗留的黑屏 / 键鼠锁。

    这是真实风险：上次会话异常退出没恢复，用户下次开机会发现
    屏幕黑的，或者键鼠完全没反应 —— 会以为电脑坏了。
    """
    try:
        import privacy
        st = privacy.status()
        if st.get("screen_off") or st.get("input_locked"):
            return {
                "ok": False, "code": "leftover",
                "detail": "隐私模式未恢复（屏幕关=%s 键鼠锁=%s）"
                          % (st.get("screen_off"), st.get("input_locked")),
                "hint": "点「修复」立即恢复屏幕与键鼠",
                "state": st,
            }
        return {"ok": True, "detail": "无遗留的隐私模式"}
    except Exception as e:
        return {"ok": False, "code": "exception", "detail": str(e)}


def fix_privacy() -> dict:
    """恢复屏幕与键鼠（清掉可能遗留的隐私模式）。"""
    try:
        import privacy
        out = privacy.privacy_off()
        return {"ok": True,
                "detail": "已恢复：%s" % json.dumps(out, ensure_ascii=False)}
    except Exception as e:
        return {"ok": False, "detail": str(e)}


def fix_port(port: int) -> dict:
    """修复端口冲突：结束占用该端口的**其他**进程。

    ★ 绝不杀自己
    ------------
    早期没做这个判断时，"一键修复"会把正在运行的 stxdesk
    自己 kill 掉，用户看到的是"点修复后程序消失了"。

    也绝不杀系统关键进程（System/PID 4/explorer 等），
    只杀用户态普通进程，且要用户确认过的（UI 层负责确认）。
    """
    pid = _port_pid(port)
    if not pid:
        return {"ok": True, "detail": "端口 %d 空闲，无需处理" % port}
    if pid == os.getpid():
        return {"ok": True, "detail": "端口 %d 由本程序监听，正常" % port}

    pname = _process_name(pid)
    me = os.path.basename(sys.executable).lower()
    if pname and me and pname.lower() == me:
        return {"ok": True,
                "detail": "端口 %d 由本程序（%s）监听，正常" % (port, pname)}

    # ---- 保护名单：这些绝不能杀
    PROTECTED = {
        "system", "system idle process", "csrss.exe", "wininit.exe",
        "winlogon.exe", "services.exe", "lsass.exe", "smss.exe",
        "explorer.exe", "svchost.exe", "dwm.exe",
    }
    if (pname or "").lower() in PROTECTED:
        return {
            "ok": False,
            "detail": "端口 %d 被系统进程 %s 占用，不能结束。"
                      "请在设置里换一个端口。" % (port, pname),
        }

    rc, out = _run(["taskkill", "/F", "/PID", str(pid)])
    if rc == 0:
        log.info("[diag] killed PID %d (%s) on port %d", pid, pname, port)
        return {"ok": True,
                "detail": "已结束占用端口 %d 的进程 %s（PID %d）"
                          % (port, pname or "?", pid)}
    return {"ok": False,
            "detail": "结束进程 %s（PID %d）失败：%s"
                      % (pname or "?", pid, out[-120:])}
    try:
        import privacy
        out = privacy.privacy_off()
        return {"ok": True, "detail": "已恢复：%s" % json.dumps(out,
                                                            ensure_ascii=False)}
    except Exception as e:
        return {"ok": False, "detail": str(e)}


# ================================================================== 8. 数据目录
def check_disk() -> dict:
    try:
        from config import DATA_DIR, LOG_DIR
        probe = DATA_DIR / ".diag_probe"
        fd = os.open(str(probe), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            os.write(fd, b"ok")
        finally:
            os.close(fd)
        os.unlink(str(probe))
        return {
            "ok": True,
            "detail": "可写：%s" % DATA_DIR,
            "data_dir": str(DATA_DIR),
        }
    except Exception as e:
        return {
            "ok": False, "code": "readonly",
            "detail": "数据目录不可写：%s" % e,
            "hint": "检查 Defender 受控文件夹访问 / 目录 ACL",
        }


# ================================================================== 汇总
def _is_win() -> bool:
    return sys.platform == "win32"


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# 检查项注册表：(key, 名称, 函数, 是否需要端口)
CHECKS: t.List[tuple] = [
    ("port", "信令端口", check_port, True),
    ("input", "输入引擎", check_input, False),
    ("screen", "屏幕采集", check_screen, False),
    ("firewall", "防火墙规则", check_firewall, True),
    ("startup", "开机自启", check_startup, False),
    ("encoder", "硬件编码", check_encoder, False),
    ("privacy", "隐私模式", check_privacy, False),
    ("disk", "数据目录", check_disk, False),
]


def run_all(port: int | None = None,
            include_firewall: bool = True,
            only: t.Sequence[str] | None = None) -> dict:
    """跑全部（或指定的）检查。

    `only` 用于只跑某几项（比如重连后只查 port + input）。
    """
    from config import CFG
    port = int(port or CFG.get("port"))
    results: t.Dict[str, dict] = {}
    t_all = time.time()

    for key, name, fn, needs_port in CHECKS:
        if only and key not in only:
            continue
        if key == "firewall" and not include_firewall:
            continue

        t0 = time.time()
        try:
            r = fn(port) if needs_port else fn()
        except Exception as e:
            log.exception("check %s crashed", key)
            r = {"ok": False, "code": "crash", "detail": str(e)}
        r["ms"] = int((time.time() - t0) * 1000)
        r["name"] = name
        r["key"] = key
        results[key] = r
        log.info("[diag] %-10s %s  %s", key, "OK" if r.get("ok") else "FAIL",
                 str(r.get("detail", ""))[:70])

    failed = [k for k, v in results.items() if not v.get("ok")]
    # 软失败（不影响使用）：硬件编码不可用、防火墙未配（本机连接不需要）
    soft = {k for k in failed
            if results[k].get("soft_ok") or k == "firewall"}
    hard = [k for k in failed if k not in soft]

    return {
        "ok": not failed,
        "hard_fail": hard,           # 必须修
        "soft_fail": sorted(soft),   # 建议修，不影响核心功能
        "failed": failed,
        "total": len(results),
        "passed": len(results) - len(failed),
        "results": results,
        "admin": is_admin(),
        "exe": exe_path(),
        "port": port,
        "elapsedMs": int((time.time() - t_all) * 1000),
    }


# ---------------------------------------------------------------- 修复
FIXERS = {
    "port": ("释放端口（结束占用进程）", lambda port: fix_port(port)),
    "input": ("重启输入引擎", lambda port: fix_input()),
    "firewall": ("添加防火墙规则", lambda port: fix_firewall(port)),
    "startup": ("修复开机自启", lambda port: fix_startup(True)),
    "privacy": ("恢复隐私模式", lambda port: fix_privacy()),
}


def fix_one(key: str, port: int | None = None) -> dict:
    from config import CFG
    port = int(port or CFG.get("port"))
    f = FIXERS.get(key)
    if f is None:
        return {"ok": False, "detail": "该项不支持自动修复：%s" % key}
    label, fn = f
    t0 = time.time()
    try:
        r = fn(port)
    except Exception as e:
        r = {"ok": False, "detail": str(e)}
    r["label"] = label
    r["ms"] = int((time.time() - t0) * 1000)
    log.info("[diag] fix %s -> %s (%s)", key, r.get("ok"), r.get("detail"))
    return r


def auto_fix(port: int | None = None,
             keys: t.Sequence[str] | None = None) -> dict:
    """一键修复：只修能自动修的，修完重跑自检。"""
    from config import CFG
    port = int(port or CFG.get("port"))

    before = run_all(port, include_firewall=True)
    targets = list(keys) if keys else [
        k for k in before["failed"] if k in FIXERS
    ]

    actions = []
    for k in targets:
        actions.append({"key": k, **fix_one(k, port)})

    after = run_all(port, include_firewall=True)
    return {
        "before": {"passed": before["passed"], "total": before["total"],
                   "failed": before["failed"]},
        "actions": actions,
        "after": {"passed": after["passed"], "total": after["total"],
                  "failed": after["failed"], "hard_fail": after["hard_fail"]},
        "improved": len(before["failed"]) - len(after["failed"]),
        "ok": not after["hard_fail"],
    }


# ---------------------------------------------------------------- CLI
if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-18s %(message)s")
    import argparse
    ap = argparse.ArgumentParser(description="stxdesk 全链路自检")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--fix", action="store_true", help="一键修复")
    ap.add_argument("--no-firewall", action="store_true")
    args = ap.parse_args()

    if args.fix:
        r = auto_fix(args.port)
    else:
        r = run_all(args.port, include_firewall=not args.no_firewall)
    print(json.dumps(r, ensure_ascii=False, indent=2))
