# -*- coding: utf-8 -*-
"""stxdesk 被控端入口（全功能）。

线程模型
--------
    ┌─────────────────────────────┐
    │  Qt 主线程                  │  界面、托盘、对话框
    └──────────┬──────────────────┘
               │ run_coroutine_threadsafe / pyqtSignal
    ┌──────────▼──────────────────┐
    │  asyncio 线程（daemon）      │  aiohttp 信令 + aiortc 媒体
    └─────────────────────────────┘
    ┌─────────────────────────────┐
    │  InputWorker 线程            │  SetThreadDesktop 一次性
    └─────────────────────────────┘
    ┌─────────────────────────────┐
    │  采集线程 / 音频线程 / 剪贴板 │
    └─────────────────────────────┘

为什么把 asyncio 放后台线程：
  aiortc 的 recv() 靠 asyncio.sleep 控制帧节奏。Qt 的 event loop 不认
  asyncio，两者混跑必然有一方饿死（表现：画面卡在 1fps 或界面不响应）。
  分开之后 Qt 只读快照、只发指令，两边互不阻塞。

用法：
    python app.py               # 有界面 + 托盘
    python app.py --tray        # 直接最小化到托盘（开机自启用）
    python app.py --headless    # 无界面（服务器/调试）
    python app.py --inspect     # 打印配置
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from config import CFG, DATA_DIR, LOG_DIR, RESOURCE_DIR, VERSION
from config import _safe_mkdir

log = logging.getLogger("app")


# ------------------------------------------------------------------ DPI
def set_dpi_aware():
    """声明 per-monitor DPI 感知。

    ★ 不做这一步的后果：
      Windows 会对进程做 DPI 虚拟化，1024×768 的假坐标空间里我们拿到
      的是缩放后的值，而 mss 抓屏拿到的是物理像素 —— 两者不一致，
      远端点哪都偏。150% 缩放时偏移能到几百像素。
    """
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2（Win8.1+）
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return True
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
            return True
        except Exception:
            return False


# ------------------------------------------------------------------ 日志
def setup_logging(level: str | None = None):
    """配置日志。

    ★ windowed（console=False）的 exe 里 `sys.stdout` 和 `sys.stderr`
      都是 **None**。如果直接把 None 交给 StreamHandler：
        · Python 3.10 会在 emit 时抛 AttributeError（被 logging 吞掉，
          只打一句 "--- Logging error ---"），日志看起来"完全没输出"
        · 更糟的是部分环境直接卡在构造阶段，表现为双击无反应
      所以必须先判空，没有控制台就只写文件。
    """
    level = (level or CFG.get("log_level") or "INFO").upper()
    _safe_mkdir(LOG_DIR)
    fmt = "%(asctime)s %(levelname)-7s %(name)-22s %(message)s"
    root = logging.getLogger()
    if root.handlers:
        return

    handlers: list = []

    # 只有真有控制台时才加 StreamHandler
    if sys.stdout is not None and getattr(sys.stdout, "write", None):
        try:
            handlers.append(logging.StreamHandler(sys.stdout))
        except Exception:
            pass

    # 文件 handler 是唯一的可靠出口，必须成功（失败也不抛）
    try:
        handlers.append(logging.FileHandler(LOG_DIR / "stxdesk.log",
                                            encoding="utf-8"))
    except Exception as e:
        # 目录不可写是真实场景（Defender 受控文件夹、只读安装位置），
        # 退到临时目录再试一次
        try:
            import tempfile
            alt = Path(tempfile.gettempdir()) / "stxdesk" / "logs"
            alt.mkdir(parents=True, exist_ok=True)
            handlers.append(logging.FileHandler(alt / "stxdesk.log",
                                                encoding="utf-8"))
        except Exception:
            print("[app] file logging unavailable:", e)

    if not handlers:
        handlers.append(logging.NullHandler())

    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format=fmt,
        handlers=handlers,
    )
    for noisy in ("aiohttp", "aiortc", "aioice", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    # 把未捕获异常也写进日志文件（windowed 模式下这是唯一排障依据）
    def _excepthook(exc_type, exc, tb):
        logging.getLogger("app").critical(
            "uncaught exception", exc_info=(exc_type, exc, tb))
        try:
            sys.__excepthook__(exc_type, exc, tb)
        except Exception:
            pass

    sys.excepthook = _excepthook


# ------------------------------------------------------------------ asyncio 线程
class AsyncioService:
    """把 WebRtcHost 跑在独立线程里。"""

    def __init__(self, port: int | None = None):
        self.port = port
        self.loop: asyncio.AbstractEventLoop | None = None
        self.host = None
        self.thread: threading.Thread | None = None
        self.ready = threading.Event()
        self._stopping = False

    def start(self, timeout: float = 12.0):
        # Windows 上 proactor event loop 是默认值，但 aiohttp 的 UDP
        # 与 aiortc 的 socket 在 selector loop 上更稳，显式指定。
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name="AsyncioService")
        self.thread.start()
        self.ready.wait(timeout)
        return self.host is not None

    def _run(self):
        try:
            if sys.platform == "win32":
                asyncio.set_event_loop_policy(
                    asyncio.WindowsSelectorEventLoopPolicy())
        except Exception:
            pass
        loop = asyncio.new_event_loop()
        self.loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._main())
        except Exception:
            log.exception("asyncio service crashed")
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                loop.close()

    async def _main(self):
        from webrtc_server import WebRtcHost
        self.host = WebRtcHost(self.port)
        try:
            await self.host.start()
        except Exception as e:
            log.exception("host start failed: %s", e)
            self.ready.set()
            return
        self.ready.set()
        log.info("asyncio service running")
        try:
            await self.host.run_forever()
        except asyncio.CancelledError:
            pass
        finally:
            try:
                await self.host.stop()
            except Exception:
                pass
            log.info("asyncio service stopped")

    def stop(self):
        self._stopping = True
        if self.host and self.loop:
            try:
                asyncio.run_coroutine_threadsafe(
                    self._stop_host(), self.loop)
            except Exception:
                pass
        if self.loop:
            try:
                self.loop.call_soon_threadsafe(self.loop.stop)
            except Exception:
                pass

    async def _stop_host(self):
        try:
            if self.host:
                self.host._stop.set()
        except Exception:
            pass


# ------------------------------------------------------------------ 无界面模式
def run_headless(port: int | None = None, seconds: float = 0):
    async def _main():
        from webrtc_server import WebRtcHost
        host = WebRtcHost(port)
        await host.start()
        print("=" * 64)
        print(" stxdesk 被控端 v%s  (headless)" % VERSION)
        print(" 设备号 : %s" % CFG.device_id)
        print(" 访问码 : %s" % CFG.pin)
        print(" 信令   : http://127.0.0.1:%d/ws" % host.port)
        print("=" * 64)
        try:
            await host.run_forever(seconds)
        finally:
            await host.stop()

    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass


# ------------------------------------------------------------------ 主入口
# ==================================================================== 管理员
def is_admin() -> bool:
    """当前进程是否有管理员权限。"""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(extra_args: list | None = None) -> bool:
    """以管理员身份重新启动自己。

    ★ 为什么用 ShellExecuteW 的 "runas" 而不是 subprocess
    ----------------------------------------------------
    subprocess 无法触发 UAC 提权。"runas" 动词由 shell 处理，
    Windows 会弹 UAC 对话框。

    返回 True 表示已成功拉起提权实例（调用方应立即退出），
    False 表示用户拒绝了 UAC 或调用失败。
    """
    try:
        exe = sys.executable
        if getattr(sys, "frozen", False):
            # 打包后 sys.executable 就是 exe 本身
            params = " ".join(extra_args or sys.argv[1:])
        else:
            # 开发态：python.exe "app.py" ...
            params = '"%s" %s' % (
                os.path.abspath(sys.argv[0]),
                " ".join(extra_args or sys.argv[1:]),
            )
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, params, None, 1)   # 1 = SW_SHOWNORMAL
        # ShellExecuteW 返回值 > 32 表示成功
        return int(rc) > 32
    except Exception as e:
        log.warning("relaunch as admin failed: %s", e)
        return False


def ensure_admin(extra_args: list | None = None) -> bool:
    """确保以管理员运行。返回 True = 已是管理员/已成功提权。

    调用方约定
    ----------
        if not ensure_admin():
            return 1        # 用户拒绝 UAC，正常退出
        # 提权成功时本函数会拉起新实例，调用方应立即 return 0
    """
    if is_admin():
        return True

    log.warning("not running as administrator, requesting elevation")
    if relaunch_as_admin(extra_args):
        log.info("elevated instance launched, exiting current process")
        return False        # 当前进程要退出，由提权实例接手
    log.error("user declined UAC elevation")
    return False


def run_gui(port: int | None = None, start_hidden: bool = False,

            silent: bool = False) -> int:
    from PyQt5.QtCore import Qt, QTimer
    from PyQt5.QtGui import QIcon
    from PyQt5.QtWidgets import QApplication, QSystemTrayIcon

    from ui_main import MainWindow, _icon_path
    from window_lifecycle import CLOSE_TO_TRAY, WindowLifecycle

    app = QApplication(sys.argv[:1])
    app.setApplicationName("stxdesk")
    app.setApplicationDisplayName("stxdesk")
    app.setQuitOnLastWindowClosed(False)     # 关窗口不退出，最小化到托盘

    # ---- 自动确保防火墙规则（幂等）
    #
    # 用户反馈「每次打开都要手动点一下放行端口」。
    # 根因：只有手动勾开关才加规则；没加的话每次启动监听端口
    # 都会弹 Windows 安全警报，用户点「允许」只加临时规则，
    # 换个网络又弹。
    #
    # 这里在启动时静默补齐（先删同名再加，保证端口是最新的）。
    # 没有管理员权限则失败但不打扰 —— 下次以管理员身份启动会补上。
    #
    # 放线程里跑：netsh 要 1~2 秒，不能阻塞窗口显示。
    def _ensure_fw():
        try:
            import diagnostics
            from config import CFG
            r = diagnostics.ensure_firewall(int(CFG.get("port")))
            if not r.get("ok") and r.get("need_admin"):
                log.info("[fw] 需要管理员权限才能自动放行，跳过")
        except Exception as e:
            log.warning("[fw] auto ensure failed: %s", e)

    threading.Thread(target=_ensure_fw, daemon=True,
                     name="FwEnsure").start()
    ic = _icon_path()
    if ic:
        app.setWindowIcon(QIcon(ic))

    # 1) 起 asyncio 服务
    svc = AsyncioService(port)
    ok = svc.start()
    if not ok:
        log.warning("asyncio service failed to start; UI 仍可打开用于诊断")

    # 2) 主窗口
    win = MainWindow(svc.host)
    win.refresh_monitors()

    # 3) 把被控端统计推到 UI（1s 一次，走心跳计时器）
    def pump_stats():
        try:
            if svc.host and svc.host.manager.active:
                st = svc.host.manager.peer._last_stats
                if st:
                    win.sig_stats.emit(dict(st))
        except Exception:
            pass

    pump = QTimer()
    pump.timeout.connect(pump_stats)
    pump.start(1000)

    # 4) 窗口生命周期 + 托盘（关闭拦截 / 系统关机保护 / 彻底退出）
    quitting = {"done": False}

    def do_quit():
        if quitting["done"]:
            return
        quitting["done"] = True
        log.info("quit requested")
        try:
            import privacy
            privacy.privacy_off()
        except Exception:
            pass
        try:
            svc.stop()
        except Exception:
            pass
        app.quit()
        # 给 asyncio 线程 1.5s 收尾（关 socket、解绑端口）
        threading.Timer(1.5, lambda: os._exit(0)).start()

    life = WindowLifecycle(win, cfg=CFG, on_quit=do_quit)
    win.lifecycle = life
    if not life.start():
        log.warning("tray unavailable, close will quit directly")
        life.set_close_behavior(close_behavior_or_default())

    if start_hidden:
        # ★ 真正最小化到托盘：必须 hide()，只在构造时跳过 show() 是不够的 ——
        #   Qt 的 QMainWindow 默认 visible=False，但托盘起来之后如果有任何
        #   一次 show() 被间接触发（比如 error dialog 的父窗口），窗口就会
        #   冒出来。显式 hide() 才是确定行为。
        log.info("starting minimized to tray (silent=%s)", silent)

        if silent:
            # ★ --silent 要求「不弹托盘气泡」。
            #   开机自启场景下用户本来就知道程序会起，
            #   每次开机弹个气泡反而是骚扰。
            #   直接 hide() 就行，托盘图标本身就在。
            win.hide()
        else:
            # --tray（用户手动启动进托盘）才弹一次气泡，
            # 告诉他程序在哪儿，否则会以为没启动成功。
            win.hide()
            QTimer.singleShot(1200, lambda: (
                life.tray.showMessage(
                    "stxdesk",
                    "已在后台运行，右键托盘图标可显示主界面。",
                    QSystemTrayIcon.Information, 3000,
                ) if life.tray else None
            ))
    else:
        win.show()

    # 5) 启动即静默检查更新（不阻塞界面）
    #
    # ★ 发现新版本后弹带进度条的对话框，不跳浏览器。
    #   下载在工作线程里跑，进度通过 pyqtSignal 回主线程。
    def bg_update():
        try:
            import updater
            updater.cleanup_old()
            r = updater.auto_check(silent=True)
            if not (r.get("ok") and r.get("has_update")):
                return
            log.info("update available: %s -> %s",
                     r.get("current"), r.get("latest"))
            # 弹窗必须在主线程创建 → 用 QTimer.singleShot(0, ...) 回到主线程
            QTimer.singleShot(0, lambda: _show_update_dialog(win, r))
        except Exception as e:
            log.debug("update check skipped: %s", e)

    def _show_update_dialog(parent, info):
        try:
            from update_dialog import UpdateDialog
            dlg = UpdateDialog(parent, info)
            dlg.exec_()
        except Exception as e:
            log.warning("update dialog failed: %s", e)
            # 兜底：至少告知用户
            try:
                parent.sig_toast.emit(
                    "ok", "发现新版本 %s，请到 GitHub Releases 下载"
                    % info.get("latest"))
            except Exception:
                pass

    QTimer.singleShot(3500, lambda: threading.Thread(
        target=bg_update, daemon=True, name="UpdateCheck").start())

    # 6) Ctrl+C 也能退出（终端调试时）
    signal.signal(signal.SIGINT, lambda *a: life.quit_app())
    tick = QTimer()
    tick.timeout.connect(lambda: None)      # 让 Python 有机会处理信号
    tick.start(400)

    return app.exec_()


def close_behavior_or_default() -> str:
    from window_lifecycle import CLOSE_TO_TRAY
    return str(CFG.get("close_behavior") or CLOSE_TO_TRAY)



def main():
    # ★ 进入任何复杂逻辑之前，先落一行"我起来了"。
    #   windowed（console=False）打包后没有任何输出渠道，启动即退时
    #   用户完全看不到原因。这一行是唯一的排障锚点。
    _boot_trace("start", argv=sys.argv)
    try:
        _main_impl()
    except SystemExit:
        raise
    except BaseException as e:
        import traceback
        _boot_trace("fatal", error=str(e), tb=traceback.format_exc())
        raise


def _boot_trace(tag: str, **kw):
    """启动期兜底日志：不依赖 logging，直接 append 到文件。"""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        p = LOG_DIR / "boot.log"
        import datetime
        line = "%s [%s] %s\n" % (
            datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            tag,
            " ".join("%s=%s" % (k, v) for k, v in kw.items()),
        )
        with open(p, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def _main_impl():
    ap = argparse.ArgumentParser(
        description="stxdesk 被控端",
        epilog="无参数时启动 GUI + 托盘。",
    )
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--tray", action="store_true",
                    help="启动后最小化到托盘")
    ap.add_argument("--headless", action="store_true", help="无界面模式")
    ap.add_argument("--inspect", action="store_true", help="打印配置后退出")
    ap.add_argument("--seconds", type=float, default=0,
                    help="headless 下跑 N 秒")
    # ---- 安装器 / 快捷方式用
    ap.add_argument("--silent", action="store_true",
                    help="静默启动：不显示窗口、不弹任何提示（开机自启用）")
    ap.add_argument("--diagnose", action="store_true",
                    help="跑全链路自检并打印结果（不启动服务）")
    ap.add_argument("--fix", action="store_true",
                    help="配合 --diagnose 使用：自检后自动修复")
    ap.add_argument("--show-code", action="store_true",
                    help="打印设备号与访问码后退出")
    # ★ 提权子进程专用：只加防火墙规则然后退出
    #
    # 主程序是普通权限（asInvoker），写不了防火墙规则。
    # 需要时用 ShellExecuteW(..., "runas", ..., "--fw-fix PORT")
    # 拉起一个极小的提权实例，它只做这一件事。
    # 结果写 %TEMP%\stxdesk-fw.log，父进程轮询读取。
    ap.add_argument("--fw-fix", type=int, default=0, metavar="PORT",
                    help="（内部）以管理员身份添加防火墙规则后退出")
    args = ap.parse_args()

    # ---- --fw-fix：提权子进程入口，最先处理
    if args.fw_fix:
        try:
            import diagnostics
            return diagnostics.fw_fix_main(int(args.fw_fix))
        except Exception as e:
            try:
                import traceback
                p = os.path.join(tempfile.gettempdir(), "stxdesk-fw.log")
                with open(p, "w", encoding="utf-8") as f:
                    f.write("BOOT EXCEPTION: %s\n%s\nRESULT: FAIL\nDONE\n"
                            % (e, traceback.format_exc()))
            except Exception:
                pass
            return 1


    # ---- 这几个是"跑完就退"的运维命令，不需要 DPI / GUI
    if args.show_code:
        _boot_trace("show-code")
        try:
            # 无控制台时（windowed exe）用消息框显示
            if sys.stdout is None or not getattr(sys.stdout, "write", None):
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0,
                    "设备号：%s\n访问码：%s\n\n在手机 App 里输入即可连接。"
                    % (CFG.device_id, CFG.pin),
                    "stxdesk 接入码", 0x40)
            else:
                print("设备号：%s" % CFG.device_id)
                print("访问码：%s" % CFG.pin)
        except Exception as e:
            _boot_trace("show-code-failed", error=str(e))
        return 0

    if args.diagnose:
        _boot_trace("diagnose")
        import json as _json
        import diagnostics
        try:
            r = diagnostics.auto_fix(args.port) if args.fix \
                else diagnostics.run_all(args.port)
        except Exception as e:
            _boot_trace("diagnose-failed", error=str(e))
            return 1
        text = _json.dumps(r, ensure_ascii=False, indent=2)
        if sys.stdout is not None and getattr(sys.stdout, "write", None):
            print(text)
        else:
            # windowed exe：把结果写到文件并弹框告知路径
            try:
                from config import LOG_DIR
                p = LOG_DIR / "diagnose.json"
                p.write_text(text, encoding="utf-8")
                import ctypes
                summary = ("通过 %d/%d" % (r.get("passed", 0),
                                          r.get("total", 0)))
                if r.get("hard_fail"):
                    summary += "\n需处理：" + "、".join(r["hard_fail"])
                ctypes.windll.user32.MessageBoxW(
                    0, summary + "\n\n详细结果：" + str(p),
                    "stxdesk 自检", 0x40)
            except Exception:
                pass
        return 0 if not (r.get("hard_fail") or []) else 1

    # ---- 权限与防火墙：同步强制执行
    #
    # ★ 用户明确要求「程序默认以管理员权限打开，防火墙强制放行」
    #
    # build.spec 已加 uac_admin=True，所以双击启动就是管理员。
    # 这里在启动最前面**同步**执行 netsh（不用线程、不用异步），
    # 执行完立刻打印结果 —— 用户要能在日志里看到成功/失败。
    #
    # 为什么必须同步：
    #   如果放线程里异步跑，主窗口先显示出来了，用户看到"没放行"
    #   的假象；而同步跑虽然多花 1~2 秒，但保证服务开始监听时
    #   规则已经存在，不会漏掉第一个连接。
    _boot_trace("admin-check", admin=is_admin())

    if is_admin():
        try:
            import subprocess as _sp
            from config import CFG as _C
            _port = int(_C.get("port"))
            _exe = (sys.executable if getattr(sys, "frozen", False)
                    else os.path.abspath(sys.argv[0]))
            _CK = 0x08000000      # CREATE_NO_WINDOW
            _ok = 0
            _total = 0

            # 规则清单：程序级 + TCP + UDP
            _rules = [
                ["netsh", "advfirewall", "firewall", "add", "rule",
                 "name=stxdesk", "dir=in", "action=allow",
                 "program=%s" % _exe, "enable=yes", "profile=any"],
                ["netsh", "advfirewall", "firewall", "add", "rule",
                 "name=stxdesk-TCP-%d" % _port, "dir=in", "action=allow",
                 "protocol=TCP", "localport=%d" % _port,
                 "enable=yes", "profile=any"],
                ["netsh", "advfirewall", "firewall", "add", "rule",
                 "name=stxdesk-UDP-%d" % _port, "dir=in", "action=allow",
                 "protocol=UDP", "localport=%d" % _port,
                 "enable=yes", "profile=any"],
            ]
            # 先删同名（netsh add 对已存在的规则不报错也不更新）
            for _n in ("stxdesk", "stxdesk-TCP-%d" % _port,
                       "stxdesk-UDP-%d" % _port):
                try:
                    _sp.run(["netsh", "advfirewall", "firewall", "delete",
                             "rule", "name=%s" % _n],
                            capture_output=True, timeout=15,
                            creationflags=_CK)
                except Exception:
                    pass

            for _cmd in _rules:
                _total += 1
                _name = [a for a in _cmd if a.startswith("name=")]
                try:
                    _r = _sp.run(_cmd, capture_output=True, timeout=20,
                                 creationflags=_CK)
                    _out = ((_r.stdout or b"") +
                            (_r.stderr or b"")).decode("gbk", "replace")
                    if _r.returncode == 0:
                        _ok += 1
                        _boot_trace("fw-add-ok", rule=_name)
                        print("[fw] %s -> OK" % _name)
                    else:
                        _boot_trace("fw-add-fail", rule=_name,
                                    out=_out.strip()[:120])
                        print("[fw] %s -> FAIL rc=%d %s"
                              % (_name, _r.returncode, _out.strip()[:120]))
                except Exception as _e:
                    _boot_trace("fw-add-exc", rule=_name, err=str(_e))
                    print("[fw] %s -> EXCEPTION %s" % (_name, _e))

            _boot_trace("fw-summary", ok=_ok, total=_total, port=_port)
            print("[fw] 防火墙规则 %d/%d 已放行（端口 %d）"
                  % (_ok, _total, _port))
        except Exception as _e:
            _boot_trace("fw-block-failed", err=str(_e))
            print("[fw] 自动放行失败：%s" % _e)
    else:
        _boot_trace("fw-skip", reason="not admin")
        print("[fw] 非管理员，跳过防火墙放行")

    _boot_trace("dpi")
    set_dpi_aware()
    _boot_trace("logging")
    setup_logging()
    _boot_trace("config", port=CFG.get("port"))
    if args.port:
        CFG.set("port", int(args.port))

    if args.inspect:
        print(json.dumps(CFG.as_dict(), ensure_ascii=False, indent=2))
        return 0

    if args.headless:
        _boot_trace("headless")
        run_headless(args.port, args.seconds)
        return 0

    # --silent 隐含 --tray（开机自启场景）
    start_hidden = bool(args.tray or args.silent)
    try:
        _boot_trace("gui", hidden=start_hidden)
        return run_gui(args.port, start_hidden, silent=args.silent)
    except Exception as e:
        import traceback
        _boot_trace("gui_failed", error=str(e))
        log.exception("GUI failed to start: %s", e)
        log.warning("falling back to headless mode")
        run_headless(args.port, args.seconds)
        return 1


if __name__ == "__main__":
    sys.exit(main() or 0)
