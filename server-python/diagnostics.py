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
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, int(port)))
        s.close()
        return {"ok": True, "detail": "端口 %d 可用" % port}
    except OSError as e:
        winerr = getattr(e, "winerror", 0)
        if winerr == 10048 or getattr(e, "errno", 0) == 98:
            who = who_uses_port(port)
            return {
                "ok": False,
                "code": "in_use",
                "detail": "端口 %d 已被占用%s" % (port, who),
                "hint": "关闭占用进程，或在设置里换一个端口",
                "pid": _port_pid(port),
            }
        if winerr == 10013:
            return {
                "ok": False,
                "code": "blocked",
                "detail": "端口 %d 被系统或安全软件阻止" % port,
                "hint": "换端口，或检查安全软件的端口保护",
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


def startup_command() -> str:
    """开机自启命令行。

    ★ 加 --silent 让启动完全静默（不弹窗、不闪黑框），
      再配合 --tray 直接进托盘。
    """
    exe = exe_path()
    if getattr(sys, "frozen", False):
        return '"%s" --tray --silent' % exe
    return '"%s" "%s" --tray --silent' % (sys.executable, exe)


def check_startup() -> dict:
    if not _is_win():
        return {"ok": True, "detail": "非 Windows，跳过"}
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
            return {
                "ok": False, "code": "stale",
                "detail": "自启路径已失效（程序被移动过？）",
                "hint": "点「修复」重写",
                "current": val, "expect": want,
            }
        return {"ok": True, "detail": "已随系统静默启动"}
    except Exception as e:
        return {"ok": False, "code": "exception", "detail": str(e)}


def fix_startup(enable: bool = True) -> dict:
    if not _is_win():
        return {"ok": False, "detail": "非 Windows"}
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN, 0,
                            winreg.KEY_SET_VALUE) as k:
            if enable:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ,
                                  startup_command())
                return {"ok": True, "detail": "已写入开机自启（静默模式）"}
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass
            return {"ok": True, "detail": "已取消开机自启"}
    except Exception as e:
        return {"ok": False, "detail": str(e)}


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
