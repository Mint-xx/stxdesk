# -*- coding: utf-8 -*-
"""窗口生命周期：关闭拦截、托盘保活、系统关机保护（Windows EXE）。

三条铁律
========
1. **点 × 绝不退出**
   用户的直觉是"关窗口 = 后台运行"，ToDesk / 微信 / QQ 都是这个行为。
   直接退出的后果是：他以为自己还在被控，实际上已经断开，回家发现
   连不上还不知道为什么。

2. **系统关机必须放行**
   `WM_QUERYENDSESSION` / `QCloseEvent` 在系统关机时也会被触发。
   如果我们在这里 `ignore()`，Windows 会弹"程序阻止关机"，
   用户体验极差，而且 30 秒后照样被强杀 —— 不如优雅退出。

   如何区分"用户点 ×"和"系统关机"：
   · PyQt5 在系统关机时 `QApplication.isSavingSession()` 返回 True
   · Windows 会先发 WM_QUERYENDSESSION，Qt 转成 QEvent.ApplicationStateChange
   这里两个都检查。

3. **退出前必须清理**
   WebRTC 连接、隐私模式（黑屏/键鼠锁）、音频采集、剪贴板线程。
   任何一项没清，用户要么被锁在黑屏里，要么下次启动端口被占。
"""
from __future__ import annotations

import logging
import sys
import typing as t

from PyQt5.QtCore import QObject, QTimer, Qt, pyqtSignal
from PyQt5.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

log = logging.getLogger("window")

# ---------------------------------------------------------------- 关闭行为
CLOSE_TO_TRAY = "tray"      # 默认推荐
CLOSE_QUIT = "quit"
CLOSE_ASK = "ask"


class WindowLifecycle(QObject):
    """接管主窗口的关闭语义 + 托盘菜单。

    用法：
        life = WindowLifecycle(window, cfg=CFG, on_quit=do_quit)
        life.start()
    """

    sig_show = pyqtSignal()
    sig_quit = pyqtSignal()

    def __init__(self, window, cfg=None, on_quit=None, parent=None):
        super().__init__(parent)
        self.window = window
        self.cfg = cfg
        self._on_quit = on_quit
        self.tray: t.Optional[QSystemTrayIcon] = None
        self._hint_shown = False
        self._quitting = False
        self._shutdown_detected = False

    # ------------------------------------------------------------ 配置
    @property
    def close_behavior(self) -> str:
        if self.cfg is None:
            return CLOSE_TO_TRAY
        return str(self.cfg.get("close_behavior") or CLOSE_TO_TRAY)

    def set_close_behavior(self, value: str):
        if value not in (CLOSE_TO_TRAY, CLOSE_QUIT, CLOSE_ASK):
            value = CLOSE_TO_TRAY
        if self.cfg is not None:
            self.cfg.set("close_behavior", value)
        log.info("close behavior -> %s", value)

    # ------------------------------------------------------------ 托盘
    def start(self) -> bool:
        """建托盘图标 + 菜单。失败返回 False（UI 仍可用）。"""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            log.warning("system tray unavailable")
            return False

        icon = self.window.windowIcon()
        if icon.isNull():
            from ui_main import _icon_path
            from PyQt5.QtGui import QIcon
            p = _icon_path()
            if p:
                icon = QIcon(p)

        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip("stxdesk · 远程控制")

        menu = QMenu()
        act_show = menu.addAction("显示主界面")
        act_show.triggered.connect(self.show_window)

        act_code = menu.addAction("查看接入码")
        act_code.triggered.connect(self.show_code)

        menu.addSeparator()
        act_quit = menu.addAction("彻底退出")
        act_quit.triggered.connect(self.quit_app)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_activated)
        self.tray.show()

        # 把托盘句柄回写给主窗口，供 toast 使用
        if hasattr(self.window, "_tray"):
            self.window._tray = self.tray

        log.info("tray started")
        return True

    def _on_activated(self, reason):
        """双击打开主界面（单击不动作，避免误触）。"""
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            self.show_window()

    # ------------------------------------------------------------ 显示
    def show_window(self):
        try:
            self.window.showNormal()
            self.window.raise_()
            self.window.activateWindow()
            # Windows 上 raise_ 有时不生效（被其他置顶窗口压住），
            # 用 SetForegroundWindow 补一刀
            if sys.platform == "win32":
                import ctypes
                hwnd = int(self.window.winId())
                ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception as e:
            log.debug("show_window failed: %s", e)

    def show_code(self):
        try:
            from config import CFG
            QMessageBox.information(
                self.window, "接入码",
                "设备号：%s\n临时密码：%s\n\n"
                "在手机 App 里输入设备号与密码即可连接。"
                % (CFG.device_id, CFG.pin))
        except Exception as e:
            log.debug("show_code failed: %s", e)

    # ------------------------------------------------------------ 关闭
    def handle_close(self, event) -> bool:
        """由主窗口的 closeEvent 调用。返回 True 表示已处理（阻止默认关闭）。

        判定顺序（很重要）：
          1. 系统正在关机/注销 → 放行（返回 False）
          2. 程序正在退出（托盘"彻底退出"已点）→ 放行
          3. 用户配置为"彻底退出" → 走退出流程
          4. 其余情况 → 隐藏到托盘
        """
        # ---- 1) 系统关机
        if self._is_system_shutdown():
            log.info("system shutdown detected, allowing close")
            self._shutdown_detected = True
            if not self._quitting:
                self.quit_app(from_shutdown=True)
            return False

        # ---- 2) 已在退出流程
        if self._quitting:
            return False

        # ---- 3) 用户选了"彻底退出"
        if self.close_behavior == CLOSE_QUIT:
            self.quit_app()
            return True

        # ---- 4) 隐藏到托盘
        event.ignore()
        self.window.hide()
        self.toast_once()
        log.info("window hidden to tray")
        return True

    def _is_system_shutdown(self) -> bool:
        """检测系统关机/注销。

        PyQt5 提供 isSavingSession()：系统准备关机时为 True。
        另外 Win32 的 GetSystemMetrics(SM_SHUTTINGDOWN) 也能查。
        """
        try:
            app = QApplication.instance()
            if app is not None and app.isSavingSession():
                return True
        except Exception:
            pass
        if sys.platform == "win32":
            try:
                import ctypes
                # SM_SHUTTINGDOWN = 0x2000
                return bool(ctypes.windll.user32.GetSystemMetrics(0x2000))
            except Exception:
                pass
        return False

    def toast_once(self):
        """第一次隐藏时提示一次，之后不再打扰。"""
        if self._hint_shown or self.tray is None:
            return
        self._hint_shown = True
        try:
            self.tray.showMessage(
                "stxdesk",
                "已最小化到托盘，正在后台运行。\n"
                "被控服务保持在线，右键托盘图标可彻底退出。",
                QSystemTrayIcon.Information,
                3500,
            )
        except Exception:
            pass

    # ------------------------------------------------------------ 退出
    def quit_app(self, from_shutdown: bool = False):
        """彻底退出：清理 → quit。幂等。"""
        if self._quitting and not from_shutdown:
            return
        self._quitting = True
        log.info("quit requested (shutdown=%s)", from_shutdown)

        # ---- 1) 解除隐私模式：绝不能把用户锁在黑屏里
        try:
            import privacy
            privacy.privacy_off()
            log.info("privacy restored")
        except Exception as e:
            log.debug("privacy off failed: %s", e)

        # ---- 2) 关 WebRTC / 信令
        try:
            if self._on_quit:
                self._on_quit()
        except Exception as e:
            log.debug("on_quit callback failed: %s", e)

        # ---- 3) 关托盘
        try:
            if self.tray:
                self.tray.hide()
        except Exception:
            pass

        # ---- 4) 退出
        try:
            app = QApplication.instance()
            if app is not None:
                app.quit()
        except Exception as e:
            log.debug("app.quit failed: %s", e)

        # 系统关机时不要拖时间：Windows 只给几秒
        if not from_shutdown:
            QTimer.singleShot(1800, lambda: _hard_exit())

    @property
    def is_quitting(self) -> bool:
        return self._quitting


def _hard_exit():
    """兜底强退：asyncio 线程或端口没释放时避免卡死。"""
    log.info("hard exit")
    try:
        import os
        os._exit(0)
    except Exception:
        pass


# ---------------------------------------------------------------- 设置 UI 片段
def close_behavior_options() -> t.List[t.Tuple[str, str]]:
    """给设置面板用的选项列表（value, label）。"""
    return [
        (CLOSE_TO_TRAY, "最小化到系统托盘（推荐）"),
        (CLOSE_QUIT, "彻底退出程序"),
    ]


def close_behavior_label(value: str) -> str:
    for v, label in close_behavior_options():
        if v == value:
            return label
    return close_behavior_options()[0][1]
