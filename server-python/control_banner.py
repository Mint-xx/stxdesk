# -*- coding: utf-8 -*-
"""被控端悬浮提示条（对标 RustDesk / ToDesk 的「正在被远程控制」提示）。

为什么需要
==========
用户被控时，本机界面上完全看不出"有人正在看你屏幕、操作你的鼠标"。
这是安全隐患：

  · 用户离开座位时不知道有人在操作
  · 恶意/误连场景下没有视觉警示
  · RustDesk、ToDesk、向日葵都有这个提示条

RustDesk 的做法
===============
在屏幕顶部（或右下角）显示一个不可关闭的小条：
  「RustDesk · 正在被 <对方> 控制」

我们采用类似设计，并加一条：显示**本机断开按钮**，
让被控方随时能主动踢掉控制端（重要安全能力）。

实现要点
========
  · 无边框 + 置顶 + 不接受焦点（Qt.Tool | Qt.FramelessWindowHint
    | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus）
  · 半透明黑色背景，白色文字，圆角
  · 自动放在主屏右上角，避开任务栏
  · 不进任务栏（Qt.Tool）
  · 不使用 QWidget.setWindowOpacity（会把文字也变透明），
    而是用 QSS 的 rgba 背景 + 不透明文字
"""
import logging

from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QGuiApplication
from PyQt5.QtWidgets import (QApplication, QHBoxLayout, QLabel,
                             QPushButton, QWidget)

log = logging.getLogger("overlay")


class ControlBanner(QWidget):
    """「正在被远程控制」悬浮提示条。"""

    # 用户点了「断开」→ 由主程序处理（关会话）
    disconnectRequested = pyqtSignal()

    WIDTH = 340
    HEIGHT = 46

    def __init__(self, parent=None):
        super().__init__(parent)

        # ---- 窗口属性
        self.setWindowFlags(
            Qt.Tool                     # 不进任务栏
            | Qt.FramelessWindowHint     # 无边框
            | Qt.WindowStaysOnTopHint    # 置顶
            | Qt.WindowDoesNotAcceptFocus  # 不抢焦点（不打断用户操作）
        )
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(self.WIDTH, self.HEIGHT)

        # ---- 布局
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)

        self._inner = QWidget(self)
        self._inner.setObjectName("inner")
        self._inner.setStyleSheet("""
            #inner {
                background-color: rgba(18, 22, 28, 235);
                border: 1px solid rgba(248, 81, 73, 180);
                border-radius: 10px;
            }
        """)
        lay.addWidget(self._inner)

        row = QHBoxLayout(self._inner)
        row.setContentsMargins(12, 6, 8, 6)
        row.setSpacing(8)

        # 红点
        self._dot = QLabel("●")
        self._dot.setStyleSheet("color:#F85149;font-size:13px;")
        row.addWidget(self._dot)

        # 文字
        self._text = QLabel("正在被远程控制")
        self._text.setStyleSheet(
            "color:#E6EDF3;font-size:12px;font-weight:600;")
        row.addWidget(self._text, 1)

        # 断开按钮
        self._btn = QPushButton("断开")
        self._btn.setFixedSize(52, 26)
        self._btn.setCursor(Qt.PointingHandCursor)
        self._btn.setStyleSheet("""
            QPushButton {
                background:#F85149; color:#FFFFFF;
                border:none; border-radius:6px; font-size:11px;
            }
            QPushButton:hover { background:#FF6B63; }
            QPushButton:pressed { background:#D63C34; }
        """)
        self._btn.clicked.connect(self._on_disconnect)
        row.addWidget(self._btn)

        # 红点呼吸动画（纯定时器改透明度，不依赖 QPropertyAnimation）
        self._pulse = 0
        self._pulse_dir = 1
        self._timer = QTimer(self)
        self._timer.setInterval(600)
        self._timer.timeout.connect(self._tick_pulse)

        self._remote_name = ""

    # ------------------------------------------------------------ 对外
    def show_for(self, remote_name: str = ""):
        """显示提示条。remote_name 为空则用通用文案。"""
        self._remote_name = (remote_name or "").strip()
        if self._remote_name:
            # 名字太长截断，避免撑破布局
            nm = self._remote_name
            if len(nm) > 14:
                nm = nm[:13] + "…"
            self._text.setText("正在被 %s 控制" % nm)
        else:
            self._text.setText("正在被远程控制")

        self._place_top_right()
        self.show()
        self.raise_()
        self._timer.start()
        log.info("control banner shown (remote=%s)", self._remote_name)

    def hide_banner(self):
        self._timer.stop()
        self.hide()
        log.info("control banner hidden")

    def is_showing(self) -> bool:
        return self.isVisible()

    # ------------------------------------------------------------ 内部
    def _place_top_right(self):
        """放在主屏右上角，避开任务栏和标题栏。"""
        try:
            scr = QGuiApplication.primaryScreen()
            if scr is None:
                return
            g = scr.availableGeometry()      # 已排除任务栏
            x = g.right() - self.WIDTH - 18
            y = g.top() + 18
            self.move(x, y)
        except Exception as e:
            log.debug("place banner failed: %s", e)

    def _tick_pulse(self):
        """红点呼吸：0.5 ~ 1.0 透明度来回。"""
        self._pulse += self._pulse_dir
        if self._pulse >= 3:
            self._pulse_dir = -1
        elif self._pulse <= 0:
            self._pulse_dir = 1
        alpha = 0.5 + 0.5 * (self._pulse / 3.0)
        r = int(248 * alpha)
        self._dot.setStyleSheet(
            "color:rgba(%d,81,73,255);font-size:13px;" % max(120, r))

    def _on_disconnect(self):
        log.info("user requested disconnect from banner")
        self.disconnectRequested.emit()


class BannerController:
    """把提示条接到会话状态上。

    用法（在 MainWindow 里）：
        self.banner = BannerController(self)
        self.banner.on_connected("Pixel 8")
        self.banner.on_disconnected()

    为什么单独一层：QWidget 的创建必须延迟到 QApplication 之后，
    而会话状态可能在更早的地方变化。这个类负责惰性创建。
    """

    def __init__(self, on_disconnect=None):
        self._banner = None
        self._on_disconnect = on_disconnect

    def _ensure(self):
        if self._banner is None:
            app = QApplication.instance()
            if app is None:
                return None
            self._banner = ControlBanner()
            if self._on_disconnect:
                self._banner.disconnectRequested.connect(self._on_disconnect)
        return self._banner

    def on_connected(self, remote_name: str = ""):
        b = self._ensure()
        if b is not None:
            b.show_for(remote_name)

    def on_disconnected(self):
        if self._banner is not None:
            self._banner.hide_banner()

    def destroy(self):
        if self._banner is not None:
            try:
                self._banner.hide_banner()
                self._banner.deleteLater()
            except Exception:
                pass
            self._banner = None
