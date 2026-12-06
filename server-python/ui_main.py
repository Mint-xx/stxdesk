# -*- coding: utf-8 -*-
"""PyQt5 主界面（深色圆角卡片 + 二维码 + 状态监控）。

线程模型
--------
Qt 主线程跑 GUI；asyncio 事件循环（WebRTC + 信令）跑在一条**独立后台线程**
里，用 `asyncio.run_coroutine_threadsafe` 单向调用。

为什么不在 Qt 主线程跑 asyncio：
  aiortc 的 `recv()` 会 `await asyncio.sleep()`，Qt 的 event loop 不认，
  两者混跑必然有一方饿死。分开最干净。

为什么不在 asyncio 线程直接改 Qt 控件：
  Qt 控件只能在主线程操作。所有 UI 更新都走 `QMetaObject.invokeMethod`
  或 pyqtSignal（跨线程安全）。
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import typing as t
from pathlib import Path

from PyQt5.QtCore import (QObject, QPoint, QRect, QSize, Qt, QTimer, pyqtSignal)
from PyQt5.QtGui import (QColor, QFont, QFontDatabase, QGuiApplication, QIcon,
                         QPainter, QPainterPath, QPixmap)
from PyQt5.QtWidgets import (QApplication, QCheckBox, QComboBox, QFrame,
                             QGraphicsDropShadowEffect, QHBoxLayout, QLabel,
                             QMainWindow, QMenu, QMessageBox, QPushButton,
                             QScrollArea, QSizePolicy, QSlider, QSpacerItem,
                             QSystemTrayIcon, QVBoxLayout, QWidget)

log = logging.getLogger("ui")

# ---------------------------------------------------------------- 配色
C_BG = "#0E1116"
C_CARD = "#181D26"
C_CARD_HI = "#222A36"
C_STROKE = "#2A3140"
C_TEXT = "#E6EDF7"
C_DIM = "#8B98AC"
C_ACCENT = "#2F81F7"
C_OK = "#3FB950"
C_WARN = "#D29922"
C_ERR = "#F85149"

ASSETS = Path(__file__).resolve().parent / "assets"


def _icon_path() -> str:
    for name in ("icon.ico", "icon.png"):
        p = ASSETS / name
        if p.exists():
            return str(p)
    return ""


# ---------------------------------------------------------------- 小工具
class Card(QFrame):
    """圆角深色卡片。"""

    def __init__(self, parent=None, padding: int = 18, radius: int = 16):
        super().__init__(parent)
        self.setObjectName("card")
        self.setStyleSheet(
            "QFrame#card{background:%s;border:1px solid %s;"
            "border-radius:%dpx;}" % (C_CARD, C_STROKE, radius))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(padding, padding, padding, padding)
        lay.setSpacing(10)
        self._lay = lay

    def add(self, w: QWidget):
        self._lay.addWidget(w)
        return w

    def add_layout(self, l):
        self._lay.addLayout(l)


class Dot(QLabel):
    def __init__(self, color=C_DIM, size: int = 9, parent=None):
        super().__init__(parent)
        self._color = color
        self._size = size
        self.setFixedSize(size, size)

    def set_color(self, color: str):
        if color != self._color:
            self._color = color
            self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(self._color))
        p.setPen(Qt.NoPen)
        p.drawEllipse(0, 0, self._size, self._size)


class MonoLabel(QLabel):
    """等宽大字号，用于设备号 / PIN。"""

    def __init__(self, text="", size=26, color=C_TEXT, parent=None):
        super().__init__(text, parent)
        f = QFont("Consolas")
        f.setPixelSize(size)
        f.setBold(True)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 4)
        self.setFont(f)
        self.setStyleSheet("color:%s;background:transparent;" % color)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse)


class Metric(QWidget):
    """竖排的「标签 / 数值」。"""

    def __init__(self, label: str, value: str = "-", parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        self._l = QLabel(label)
        self._l.setStyleSheet("color:%s;font-size:10px;" % C_DIM)
        self._v = QLabel(value)
        self._v.setStyleSheet("color:%s;font-size:13px;font-weight:600;" % C_TEXT)
        lay.addWidget(self._l)
        lay.addWidget(self._v)

    def set_value(self, v: str):
        if self._v.text() != v:
            self._v.setText(v)


# ---------------------------------------------------------------- 主窗口
class MainWindow(QMainWindow):
    # ---- 跨线程信号（asyncio 线程 → Qt 主线程）
    sig_state = pyqtSignal(str, str)        # (state, detail)
    sig_stats = pyqtSignal(dict)
    sig_toast = pyqtSignal(str, str)        # (level, message)
    sig_diag = pyqtSignal(dict)
    sig_update = pyqtSignal(dict)
    sig_qr = pyqtSignal(str)                # 连接串

    def __init__(self, host=None):
        super().__init__()
        self.host = host                    # WebRtcHost（可能还没起）
        self._tray = None
        self.lifecycle = None               # WindowLifecycle，由 app.py 注入
        self._qr_pixmap: t.Optional[QPixmap] = None
        self._last_stats: dict = {}
        self._connected = False
        self._uptime0 = time.time()

        self.setWindowTitle("stxdesk")
        self.setMinimumSize(880, 620)
        self.resize(920, 660)
        ic = _icon_path()
        if ic:
            self.setWindowIcon(QIcon(ic))
        self.setStyleSheet(self._qss())

        self._build()
        self._wire()

        # 1s 刷新一次运行时长 / 状态
        self._tick = QTimer(self)
        self._tick.timeout.connect(self._on_tick)
        self._tick.start(1000)

        self.refresh_identity()

    # ------------------------------------------------------------ 样式
    def _qss(self) -> str:
        return f"""
        QMainWindow, QWidget#root {{ background:{C_BG}; }}
        QLabel {{ color:{C_TEXT}; }}
        QPushButton {{
            background:{C_CARD_HI}; color:{C_TEXT}; border:1px solid {C_STROKE};
            border-radius:10px; padding:9px 16px; font-size:13px;
        }}
        QPushButton:hover {{ background:#2C3541; }}
        QPushButton:pressed {{ background:#252D38; }}
        QPushButton#primary {{
            background:{C_ACCENT}; border:none; font-weight:600;
        }}
        QPushButton#primary:hover {{ background:#3B8CF8; }}
        QPushButton#danger {{ background:#3A1D1D; border-color:#5A2A2A;
            color:{C_ERR}; }}
        QComboBox {{
            background:{C_CARD_HI}; color:{C_TEXT}; border:1px solid {C_STROKE};
            border-radius:8px; padding:6px 10px; font-size:13px;
        }}
        QComboBox::drop-down {{ border:none; width:20px; }}
        QComboBox QAbstractItemView {{
            background:{C_CARD_HI}; color:{C_TEXT};
            selection-background-color:{C_ACCENT}; border:1px solid {C_STROKE};
        }}
        QCheckBox {{ color:{C_TEXT}; font-size:13px; spacing:8px; }}
        QCheckBox::indicator {{ width:16px; height:16px; border-radius:4px;
            border:1px solid {C_STROKE}; background:{C_CARD_HI}; }}
        QCheckBox::indicator:checked {{ background:{C_ACCENT};
            border-color:{C_ACCENT}; }}
        QSlider::groove:horizontal {{ height:4px; background:{C_STROKE};
            border-radius:2px; }}
        QSlider::handle:horizontal {{ background:{C_ACCENT}; width:14px;
            height:14px; margin:-5px 0; border-radius:7px; }}
        QScrollArea {{ border:none; background:transparent; }}
        QScrollBar:vertical {{ background:transparent; width:8px; }}
        QScrollBar::handle:vertical {{ background:{C_STROKE}; border-radius:4px;
            min-height:24px; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ height:0; }}
        """

    # ------------------------------------------------------------ 布局
    def _build(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)

        outer = QHBoxLayout(root)
        outer.setContentsMargins(22, 22, 22, 22)
        outer.setSpacing(18)

        # ---------- 左列：身份 + 二维码
        left = QVBoxLayout()
        left.setSpacing(16)

        # 标题行
        title_row = QHBoxLayout()
        logo = QLabel()
        logo.setFixedSize(34, 34)
        cnv = QPixmap(str(ASSETS / "icon.png")) if (ASSETS / "icon.png").exists() else QPixmap()
        if not cnv.isNull():
            logo.setPixmap(cnv.scaled(34, 34, Qt.KeepAspectRatio,
                                      Qt.SmoothTransformation))
        title_row.addWidget(logo)
        tcol = QVBoxLayout()
        tcol.setSpacing(0)
        t1 = QLabel("stxdesk")
        t1.setStyleSheet("font-size:19px;font-weight:700;")
        t2 = QLabel("远程控制 · 被控端")
        t2.setStyleSheet("color:%s;font-size:11px;" % C_DIM)
        tcol.addWidget(t1)
        tcol.addWidget(t2)
        title_row.addLayout(tcol)
        title_row.addStretch(1)
        self.state_dot = Dot(C_DIM, 10)
        self.state_label = QLabel("未连接")
        self.state_label.setStyleSheet("color:%s;font-size:12px;" % C_DIM)
        title_row.addWidget(self.state_dot)
        title_row.addWidget(self.state_label)
        left.addLayout(title_row)

        # 设备号 / PIN 卡片
        idcard = Card()
        lbl1 = QLabel("设备号")
        lbl1.setStyleSheet("color:%s;font-size:11px;" % C_DIM)
        idcard.add(lbl1)
        self.lbl_device = MonoLabel("--- --- ---", 25)
        idcard.add(self.lbl_device)

        pin_row = QHBoxLayout()
        pcol = QVBoxLayout()
        pcol.setSpacing(2)
        lbl2 = QLabel("临时密码")
        lbl2.setStyleSheet("color:%s;font-size:11px;" % C_DIM)
        pcol.addWidget(lbl2)
        self.lbl_pin = MonoLabel("------", 22, C_ACCENT)
        pcol.addWidget(self.lbl_pin)
        pin_row.addLayout(pcol)
        pin_row.addStretch(1)
        self.btn_new_pin = QPushButton("换一个")
        self.btn_new_pin.setFixedWidth(84)
        pin_row.addWidget(self.btn_new_pin)
        idcard.add_layout(pin_row)
        left.addWidget(idcard)

        # 二维码卡片
        qcard = Card()
        qh = QHBoxLayout()
        qh.setSpacing(14)
        self.qr_label = QLabel("生成中…")
        self.qr_label.setFixedSize(132, 132)
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setStyleSheet(
            "background:#0B0E12;border-radius:12px;color:%s;font-size:11px;"
            % C_DIM)
        qh.addWidget(self.qr_label)
        qt = QVBoxLayout()
        qt.setSpacing(6)
        q1 = QLabel("手机扫码直连")
        q1.setStyleSheet("font-size:13px;font-weight:600;")
        q2 = QLabel("用 stxdesk App 扫一下即可\n自动填入设备号与密码")
        q2.setStyleSheet("color:%s;font-size:11px;" % C_DIM)
        q2.setWordWrap(True)
        qt.addWidget(q1)
        qt.addWidget(q2)
        qt.addStretch(1)
        qh.addLayout(qt, 1)
        qcard.add_layout(qh)
        left.addWidget(qcard)

        # 连接信息
        ccard = Card(padding=15)
        self.lbl_endpoint = QLabel("-")
        self.lbl_endpoint.setStyleSheet("color:%s;font-size:12px;" % C_DIM)
        self.lbl_endpoint.setWordWrap(True)
        self.lbl_endpoint.setTextInteractionFlags(Qt.TextSelectableByMouse)
        ccard.add(self.lbl_endpoint)
        left.addWidget(ccard)
        left.addStretch(1)

        outer.addLayout(left, 0)

        # ---------- 右列：状态 + 设置 + 自检
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_inner = QWidget()
        right_inner.setStyleSheet("background:transparent;")
        right = QVBoxLayout(right_inner)
        right.setContentsMargins(0, 0, 8, 0)
        right.setSpacing(16)

        # 实时状态
        scard = Card()
        st = QLabel("实时状态")
        st.setStyleSheet("font-size:13px;font-weight:600;")
        scard.add(st)
        mrow = QHBoxLayout()
        mrow.setSpacing(24)
        self.m_bitrate = Metric("码率", "- kbps")
        self.m_rtt = Metric("延迟", "- ms")
        self.m_fps = Metric("帧率", "- fps")
        self.m_res = Metric("画面", "-")
        self.m_codec = Metric("编码", "-")
        for m in (self.m_bitrate, self.m_rtt, self.m_fps, self.m_res,
                  self.m_codec):
            mrow.addWidget(m)
        mrow.addStretch(1)
        scard.add_layout(mrow)
        self.lbl_peer = QLabel("等待控制端接入…")
        self.lbl_peer.setStyleSheet("color:%s;font-size:11px;" % C_DIM)
        scard.add(self.lbl_peer)
        right.addWidget(scard)

        # 画面设置
        vcard = Card()
        vt = QLabel("画面与性能")
        vt.setStyleSheet("font-size:13px;font-weight:600;")
        vcard.add(vt)

        row_fps = QHBoxLayout()
        row_fps.addWidget(QLabel("帧率上限"))
        self.cmb_fps = QComboBox()
        for f in ("30", "60", "120"):
            self.cmb_fps.addItem("%s fps" % f, int(f))
        self.cmb_fps.setCurrentIndex(0)
        row_fps.addWidget(self.cmb_fps)
        row_fps.addStretch(1)
        row_fps.addWidget(QLabel("最大宽度"))
        self.cmb_width = QComboBox()
        for w in (1280, 1600, 1920, 2560, 0):
            self.cmb_width.addItem("原始" if w == 0 else "%d px" % w, w)
        self.cmb_width.setCurrentIndex(2)
        row_fps.addWidget(self.cmb_width)
        vcard.add_layout(row_fps)

        row_br = QHBoxLayout()
        row_br.addWidget(QLabel("码率"))
        self.sld_bitrate = QSlider(Qt.Horizontal)
        self.sld_bitrate.setRange(1000, 20000)
        self.sld_bitrate.setSingleStep(500)
        self.sld_bitrate.setValue(8000)
        row_br.addWidget(self.sld_bitrate, 1)
        self.lbl_bitrate = QLabel("8.0 Mbps")
        self.lbl_bitrate.setStyleSheet("color:%s;font-size:12px;" % C_DIM)
        self.lbl_bitrate.setFixedWidth(84)
        row_br.addWidget(self.lbl_bitrate)
        vcard.add_layout(row_br)

        self.chk_clip = QCheckBox("剪贴板双向同步")
        self.chk_clip.setChecked(True)
        vcard.add(self.chk_clip)
        self.chk_audio = QCheckBox("传输电脑声音")
        vcard.add(self.chk_audio)
        right.addWidget(vcard)

        # 显示器
        mcard = Card()
        mt = QLabel("显示器")
        mt.setStyleSheet("font-size:13px;font-weight:600;")
        mcard.add(mt)
        mrow2 = QHBoxLayout()
        self.cmb_monitor = QComboBox()
        self.cmb_monitor.addItem("主显示器", 0)
        mrow2.addWidget(self.cmb_monitor, 1)
        self.btn_refresh_mon = QPushButton("刷新")
        self.btn_refresh_mon.setFixedWidth(72)
        mrow2.addWidget(self.btn_refresh_mon)
        mcard.add_layout(mrow2)
        right.addWidget(mcard)

        # 行为与编码
        bcard = Card()
        bt = QLabel("行为与编码")
        bt.setStyleSheet("font-size:13px;font-weight:600;")
        bcard.add(bt)

        row_close = QHBoxLayout()
        row_close.addWidget(QLabel("关闭主窗口时"))
        self.cmb_close = QComboBox()
        from window_lifecycle import close_behavior_options
        for value, label in close_behavior_options():
            self.cmb_close.addItem(label, value)
        row_close.addWidget(self.cmb_close, 1)
        bcard.add_layout(row_close)

        row_enc = QHBoxLayout()
        row_enc.addWidget(QLabel("编码器"))
        self.cmb_encoder = QComboBox()
        import encoder as _enc
        for m in _enc.describe()["modes"]:
            self.cmb_encoder.addItem(m["label"], m["value"])
        row_enc.addWidget(self.cmb_encoder, 1)
        bcard.add_layout(row_enc)
        self.lbl_encoder = QLabel(_enc.status_text())
        self.lbl_encoder.setStyleSheet("color:%s;font-size:10px;" % C_DIM)
        self.lbl_encoder.setWordWrap(True)
        bcard.add(self.lbl_encoder)

        # ---- 系统设置（开关直接生效，不用先跑自检）
        #
        # 用户的要求很明确：这些是"设置项"，不是"自检结果"。
        # 之前只能跑自检 → 点修复，交互上反了。
        # 现在做成开关：勾上立刻写注册表/加防火墙，取消立刻删。
        # 自检卡片只负责"诊断"，修复按钮作为批量兜底保留。
        scard2 = Card()
        st = QLabel("系统设置")
        st.setStyleSheet("font-size:13px;font-weight:600;")
        scard2.add(st)

        # 开机自启
        self.chk_autostart = QCheckBox("开机自动启动")
        self.chk_autostart.setToolTip(
            "勾选后随 Windows 启动，不需要每次手动打开")
        scard2.add(self.chk_autostart)

        # 静默启动（依赖自启）
        self.chk_silent_boot = QCheckBox("启动时不显示窗口（只留托盘图标）")
        self.chk_silent_boot.setToolTip(
            "勾选后开机启动只在右下角托盘有图标，不弹主界面。\n"
            "取消勾选则每次启动都打开主界面。")
        scard2.add(self.chk_silent_boot)

        self.lbl_autostart_hint = QLabel("")
        self.lbl_autostart_hint.setStyleSheet(
            "color:%s;font-size:10px;" % C_DIM)
        self.lbl_autostart_hint.setWordWrap(True)
        scard2.add(self.lbl_autostart_hint)

        # 防火墙
        self.chk_firewall = QCheckBox("Windows 防火墙放行（8443 端口）")
        self.chk_firewall.setToolTip(
            "需要管理员权限。未勾选时首次连接 Windows 会弹窗询问，\n"
            "选「允许访问」效果一样。")
        scard2.add(self.chk_firewall)

        self.lbl_fw_hint = QLabel("")
        self.lbl_fw_hint.setStyleSheet(
            "color:%s;font-size:10px;" % C_DIM)
        self.lbl_fw_hint.setWordWrap(True)
        scard2.add(self.lbl_fw_hint)

        # 隐私默认值
        self.chk_privacy_default = QCheckBox(
            "连接时默认开启黑屏防窥")
        self.chk_privacy_default.setToolTip(
            "每次会话建立后自动关闭本机显示器、锁定键鼠。\n"
            "（Ctrl+Alt+Del 始终可以解锁，这是 Windows 的逃生门）")
        scard2.add(self.chk_privacy_default)

        # 便携数据目录提示
        self.lbl_data_dir = QLabel("")
        self.lbl_data_dir.setStyleSheet(
            "color:%s;font-size:10px;" % C_DIM)
        self.lbl_data_dir.setWordWrap(True)
        scard2.add(self.lbl_data_dir)

        right.addWidget(scard2)

        right.addWidget(bcard)

        # 自检
        dcard = Card()
        dh = QHBoxLayout()
        dt = QLabel("运行自检")
        dt.setStyleSheet("font-size:13px;font-weight:600;")
        dh.addWidget(dt)
        dh.addStretch(1)
        self.btn_diag = QPushButton("开始检查")
        self.btn_diag.setObjectName("primary")
        dh.addWidget(self.btn_diag)
        self.btn_fix = QPushButton("一键修复")
        dh.addWidget(self.btn_fix)
        dcard.add_layout(dh)
        self.diag_box = QVBoxLayout()
        self.diag_box.setSpacing(6)
        dcard.add_layout(self.diag_box)
        self.lbl_diag_hint = QLabel("检查端口 / 输入引擎 / 抓屏 / 剪贴板 / 自启 / 防火墙")
        self.lbl_diag_hint.setStyleSheet("color:%s;font-size:11px;" % C_DIM)
        dcard.add(self.lbl_diag_hint)
        right.addWidget(dcard)

        # 关于
        acard = Card(padding=14)
        from config import VERSION
        row_about = QHBoxLayout()
        self.lbl_about = QLabel(
            "stxdesk v%s   ·   P2P 直连，画面不经服务器" % VERSION)
        self.lbl_about.setStyleSheet("color:%s;font-size:11px;" % C_DIM)
        row_about.addWidget(self.lbl_about, 1)
        self.btn_check_update = QPushButton("检查更新")
        self.btn_check_update.setFixedWidth(84)
        row_about.addWidget(self.btn_check_update)
        acard.add_layout(row_about)

        self.lbl_update = QLabel("")
        self.lbl_update.setStyleSheet("color:%s;font-size:10px;" % C_DIM)
        self.lbl_update.setWordWrap(True)
        acard.add(self.lbl_update)
        right.addWidget(acard)

        right.addStretch(1)
        right_scroll.setWidget(right_inner)
        outer.addWidget(right_scroll, 1)

    # ------------------------------------------------------------ 接线
    def _wire(self):
        self.btn_new_pin.clicked.connect(self._rotate_pin)
        self.btn_refresh_mon.clicked.connect(self.refresh_monitors)
        self.btn_diag.clicked.connect(self._run_diag)
        self.btn_fix.clicked.connect(self._run_fix)
        self.btn_check_update.clicked.connect(self._check_update)
        self.cmb_fps.currentIndexChanged.connect(self._push_quality)
        self.cmb_width.currentIndexChanged.connect(self._push_quality)
        self.sld_bitrate.valueChanged.connect(self._on_bitrate_slide)
        self.sld_bitrate.sliderReleased.connect(self._push_quality)
        self.chk_clip.toggled.connect(self._toggle_clipboard)
        self.chk_audio.toggled.connect(self._toggle_audio)
        self.cmb_monitor.currentIndexChanged.connect(self._switch_monitor)
        self.cmb_close.currentIndexChanged.connect(self._on_close_behavior)
        self.cmb_encoder.currentIndexChanged.connect(self._on_encoder_mode)

        # ---- 系统设置开关
        self.chk_autostart.toggled.connect(self._on_autostart)
        self.chk_silent_boot.toggled.connect(self._on_silent_boot)
        self.chk_firewall.toggled.connect(self._on_firewall)
        self.chk_privacy_default.toggled.connect(self._on_privacy_default)

        self.sig_state.connect(self._on_state)
        self.sig_stats.connect(self._on_stats)
        self.sig_toast.connect(self._on_toast)
        self.sig_diag.connect(self._on_diag)
        self.sig_update.connect(self._on_update_checked)
        self.sig_qr.connect(self._on_qr)

        # ---- 用配置里的当前值初始化两个新增下拉框
        #   ★ 必须 blockSignals，否则 addItem/setCurrentIndex 会触发
        #     currentIndexChanged，在初始化阶段就把配置写一遍
        from config import CFG as _cfg
        self.cmb_close.blockSignals(True)
        cur_close = str(_cfg.get("close_behavior") or "tray")
        for i in range(self.cmb_close.count()):
            if self.cmb_close.itemData(i) == cur_close:
                self.cmb_close.setCurrentIndex(i)
                break
        self.cmb_close.blockSignals(False)

        self.cmb_encoder.blockSignals(True)
        cur_enc = str(_cfg.get("encoder_mode") or "auto")
        for i in range(self.cmb_encoder.count()):
            if self.cmb_encoder.itemData(i) == cur_enc:
                self.cmb_encoder.setCurrentIndex(i)
                break
        self.cmb_encoder.blockSignals(False)

        # ---- 系统设置开关：从真实系统状态初始化
        #
        # ★ 不能从配置读，必须问系统。
        #   用户可能手动删了注册表项，或换了电脑导出配置过来 ——
        #   配置说"开了"但实际没开，开关就会骗人。
        self._load_settings()
        self._sync_system_switches()

        # 首个 QR 生成
        QTimer.singleShot(200, self.refresh_identity)
        # 编码器探测放后台（ffmpeg -encoders 要 1~2 秒，不能卡界面）
        QTimer.singleShot(600, self._probe_encoder_async)

        # 自检卡片一进来就跑一次 —— 用户不用先点「开始检查」
        # 才知道当前状态。修复按钮仍保留，用于批量兜底。
        QTimer.singleShot(900, self._run_diag)

    # ------------------------------------------------------------ 检查更新
    def _check_update(self):
        """手动检查更新（点按钮触发）。

        和启动时的静默检查（updater.auto_check(silent=True)）的区别：
          · 静默检查只在有更新时弹窗，没更新什么都不说
          · 手动检查必须给反馈 —— 用户点了按钮在等结果，
            没反应会以为按钮坏了
        """
        self.btn_check_update.setEnabled(False)
        self.btn_check_update.setText("检查中…")
        self.lbl_update.setText("正在连接更新服务器…")

        def work():
            try:
                import updater
                r = updater.check()
            except Exception as e:
                r = {"ok": False, "error": str(e)}
            self.sig_update.emit(r)

        threading.Thread(target=work, daemon=True, name="UpdCheck").start()

    def _on_update_checked(self, r: dict):
        self.btn_check_update.setEnabled(True)
        self.btn_check_update.setText("检查更新")

        if not r.get("ok"):
            err = str(r.get("error") or "无法连接更新服务器")
            # 网络类错误说人话
            low = err.lower()
            if "timeout" in low or "timed out" in low:
                msg = "连接超时（网络可能被拦截）"
            elif "urlopen" in low or "connection" in low:
                msg = "无法连接 GitHub（可能需要代理）"
            elif "白名单" in err or "bad host" in low:
                msg = "更新源配置有误"
            else:
                msg = err[:80]
            self.lbl_update.setText("检查失败：%s" % msg)
            self._toast("err", "检查更新失败")
            return

        cur = r.get("current", "?")
        latest = r.get("latest", "?")
        if r.get("has_update"):
            self.lbl_update.setText(
                "发现新版本 %s（当前 %s）· 点击弹窗更新" % (latest, cur))
            self._toast("ok", "发现新版本 %s" % latest)
            # 直接弹带进度条的更新窗
            try:
                from update_dialog import UpdateDialog
                dlg = UpdateDialog(self, r)
                dlg.exec_()
            except Exception as e:
                log.warning("update dialog failed: %s", e)
                self.lbl_update.setText(
                    "有新版本 %s，请到 GitHub Releases 下载" % latest)
        else:
            self.lbl_update.setText("已是最新版本（%s）" % cur)
            self._toast("ok", "已是最新版本")

    # ------------------------------------------------------------ 设置回填
    def _load_settings(self):
        """把 CFG 里的值填回界面控件。

        ★ 为什么必须有这个
        ------------------
        早期 `_build()` 里控件全是硬编码默认值：

            self.cmb_fps.setCurrentIndex(0)      # 永远 30fps
            self.sld_bitrate.setValue(8000)      # 永远 8000
            self.chk_clip.setChecked(True)       # 永远勾选

        而 `_wire()` 里有 `.connect(...)` 把变更写进 CFG —— 所以
        **改动能存**。但启动时从来不读回 → 用户看到的是默认值，
        以为「设置没保存」。

        这是「只写不读」的典型 bug。

        ★ 为什么用 blockSignals
        -----------------------
        填值时如果触发 `toggled`/`valueChanged`，会反过来调
        `CFG.set()` 把刚填进去的值再写一遍。虽然结果一样，
        但会产生大量磁盘写入（每次启动几十次），而且
        如果某个 setter 有副作用（比如重启服务）会出问题。
        """
        from config import CFG

        widgets = [
            self.cmb_fps, self.cmb_width, self.sld_bitrate,
            self.chk_clip, self.chk_audio,
            self.cmb_close, self.cmb_encoder,
        ]
        for w in widgets:
            try:
                w.blockSignals(True)
            except Exception:
                pass

        try:
            # ---- 帧率
            fps = int(CFG.get("fps") or 30)
            idx = self.cmb_fps.findData(fps)
            if idx >= 0:
                self.cmb_fps.setCurrentIndex(idx)

            # ---- 最大宽度
            width = int(CFG.get("max_width") or 1920)
            idx = self.cmb_width.findData(width)
            if idx >= 0:
                self.cmb_width.setCurrentIndex(idx)

            # ---- 码率
            kbps = int(CFG.get("video_bitrate_kbps") or 8000)
            self.sld_bitrate.setValue(max(1000, min(20000, kbps)))
            self.lbl_bitrate.setText("%.1f Mbps" % (kbps / 1000.0))

            # ---- 剪贴板 / 音频
            self.chk_clip.setChecked(bool(CFG.get("clipboard", True)))
            self.chk_audio.setChecked(bool(CFG.get("audio", False)))

            # ---- 关闭行为
            cb = str(CFG.get("close_behavior") or "tray")
            idx = self.cmb_close.findData(cb)
            if idx >= 0:
                self.cmb_close.setCurrentIndex(idx)

            # ---- 编码器
            enc = str(CFG.get("encoder_mode") or "auto")
            idx = self.cmb_encoder.findData(enc)
            if idx >= 0:
                self.cmb_encoder.setCurrentIndex(idx)
        except Exception as e:
            log.warning("load settings failed: %s", e)
        finally:
            for w in widgets:
                try:
                    w.blockSignals(False)
                except Exception:
                    pass

    # ------------------------------------------------------------ 系统设置开关
    #
    # 设计原则
    # ========
    # 1. 开关 = 立刻生效，不是"标记后等自检修复"
    # 2. 初始状态从**系统真实状态**读，不从配置读
    #    （配置说开了但注册表被手动删了，开关不能骗人）
    # 3. 失败要回滚开关 + 说明原因，不能出现"显示开了实际没开"
    # 4. 静默启动依赖开机自启，自启关掉时静默开关也置灰

    def _sync_system_switches(self):
        """从系统读真实状态初始化四个开关（不触发信号）。"""
        import diagnostics

        # ---- 登录自启（优先读计划任务，回退读 Run 键）
        try:
            st = diagnostics.check_startup()
            on = bool(st.get("ok"))
            silent = bool(st.get("silent"))
            is_task = (st.get("method") == "task")
            is_admin_start = bool(st.get("admin"))
        except Exception:
            on, silent, is_task, is_admin_start = False, True, False, False

        for w in (self.chk_autostart, self.chk_silent_boot):
            w.blockSignals(True)
        self.chk_autostart.setChecked(on)
        self.chk_silent_boot.setChecked(silent if on else True)
        self.chk_silent_boot.setEnabled(on)
        for w in (self.chk_autostart, self.chk_silent_boot):
            w.blockSignals(False)

        if on:
            if is_task:
                hint = ("已加入登录自启（%s，%s）"
                        % ("管理员权限" if is_admin_start else "普通权限",
                           "静默只留托盘" if silent else "会打开主界面"))
            else:
                # 旧版本留下的 Run 键
                hint = ("已加入启动项（普通权限，%s）· 建议关闭后重开以启用管理员自启"
                        % ("静默" if silent else "会打开主界面"))
            self.lbl_autostart_hint.setText(hint)
        else:
            self.lbl_autostart_hint.setText("未加入登录自启")

        # ---- 防火墙
        try:
            from config import CFG
            fst = diagnostics.check_firewall(int(CFG.get("port")))
            fw_on = bool(fst.get("ok"))
            fw_detail = str(fst.get("detail") or "")
        except Exception:
            fw_on, fw_detail = False, ""
        self.chk_firewall.blockSignals(True)
        self.chk_firewall.setChecked(fw_on)
        self.chk_firewall.blockSignals(False)
        if fw_on:
            self.lbl_fw_hint.setText("规则已存在 · " + fw_detail[:60])
        else:
            self.lbl_fw_hint.setText(
                "未放行" + ("（需要管理员权限）" if not diagnostics.is_admin() else ""))

        # ---- 隐私默认值（这个存配置，没有系统状态）
        try:
            from config import CFG
            self.chk_privacy_default.blockSignals(True)
            self.chk_privacy_default.setChecked(
                bool(CFG.get("privacy_on_connect")))
            self.chk_privacy_default.blockSignals(False)
        except Exception:
            pass

        # ---- 数据目录
        try:
            from config import DATA_DIR
            self.lbl_data_dir.setText("数据目录：%s" % DATA_DIR)
        except Exception:
            pass

    def _on_autostart(self, on: bool):
        """开机自启开关。

        ★ 用计划任务而不是 Run 键
        -------------------------
        用户要求"自启动也是管理员"。Run 键里的程序是普通权限，
        如果 exe manifest 声明 requireAdministrator，登录时会弹 UAC
        —— 用户不在电脑前就卡住。

        计划任务能声明 RunLevel=Highest，静默以管理员运行，不弹 UAC。
        """
        import diagnostics
        silent = self.chk_silent_boot.isChecked() if on else True
        r = (diagnostics.create_startup_task(silent=silent) if on
             else diagnostics.remove_startup_task())
        if not r.get("ok"):
            # 失败回滚
            self.chk_autostart.blockSignals(True)
            self.chk_autostart.setChecked(not on)
            self.chk_autostart.blockSignals(False)
            self._toast("err", "设置登录自启失败：%s"
                        % (r.get("detail") or "未知错误"))
            return

        self.chk_silent_boot.setEnabled(bool(on))

        if on:
            cmd_tail = ("（管理员权限，静默只留托盘）" if silent
                        else "（管理员权限，会打开主界面）")
            self.lbl_autostart_hint.setText("已加入登录自启" + cmd_tail)
            self._toast("ok", "登录自启已开启（管理员）")
        else:
            self.lbl_autostart_hint.setText("未加入登录自启")
            self._toast("ok", "登录自启已关闭")

    def _on_silent_boot(self, on: bool):
        """静默启动开关：重建计划任务，改启动命令行。"""
        if not self.chk_autostart.isChecked():
            return
        import diagnostics
        r = diagnostics.set_startup_silent(bool(on))
        if not r.get("ok"):
            self.chk_silent_boot.blockSignals(True)
            self.chk_silent_boot.setChecked(not on)
            self.chk_silent_boot.blockSignals(False)
            self._toast("err", "修改启动方式失败：%s" % r.get("detail"))
            return
        self.lbl_autostart_hint.setText(
            "已加入登录自启"
            + ("（管理员权限，静默只留托盘）" if on
               else "（管理员权限，会打开主界面）"))
        self._toast("ok", "启动方式：%s" % ("静默后台" if on else "打开主界面"))

    def _on_firewall(self, on: bool):
        """防火墙放行开关。"""
        import diagnostics
        from config import CFG
        port = int(CFG.get("port"))

        if on:
            if not diagnostics.is_admin():
                self.chk_firewall.blockSignals(True)
                self.chk_firewall.setChecked(False)
                self.chk_firewall.blockSignals(False)
                self.lbl_fw_hint.setText("需要管理员权限（右键以管理员运行本程序）")
                self._toast("err", "添加防火墙规则需要管理员权限")
                return
            r = diagnostics.fix_firewall(port)
        else:
            r = diagnostics.remove_firewall(port)

        if not r.get("ok"):
            self.chk_firewall.blockSignals(True)
            self.chk_firewall.setChecked(not on)
            self.chk_firewall.blockSignals(False)
            self._toast("err", "修改防火墙失败：%s" % r.get("detail"))
            return

        self.lbl_fw_hint.setText(
            "已放行 8443 端口" if on else "未放行（首次连接 Windows 会弹窗询问）")
        self._toast("ok", "防火墙规则已%s" % ("添加" if on else "移除"))

    def _on_privacy_default(self, on: bool):
        """连接时默认开启黑屏防窥（存配置，会话建立时读取）。"""
        from config import CFG
        CFG.set("privacy_on_connect", bool(on))
        self._toast("ok", "连接时%s自动开启黑屏防窥"
                    % ("会" if on else "不会"))

    # ------------------------------------------------------------ 原有设置
    def _on_close_behavior(self):
        """切换「关闭主窗口时」的行为，立即写配置。"""
        from config import CFG
        value = self.cmb_close.currentData()
        if not value:
            return
        CFG.set("close_behavior", value)
        if self.lifecycle is not None:
            self.lifecycle.set_close_behavior(value)

    def _on_encoder_mode(self):
        """切换编码器模式。真正生效要等下次会话（编码器上下文不可热切）。"""
        from config import CFG
        value = self.cmb_encoder.currentData()
        if not value:
            return
        CFG.set("encoder_mode", value)
        import encoder as _enc
        choice = _enc.choose(value)
        self.lbl_encoder.setText(
            "%s · %s" % (choice["reason"], choice["encoder"]))
        self.sig_toast.emit("ok", "编码器：%s（下次连接生效）"
                            % choice["reason"])

    def _probe_encoder_async(self):
        def work():
            try:
                import encoder as _enc
                st = _enc.probe(force=True)
                text = _enc.status_text(st)
            except Exception as e:
                text = "探测失败：%s" % e
            # 回主线程更新
            QTimer.singleShot(0, lambda: self.lbl_encoder.setText(text))

        threading.Thread(target=work, daemon=True, name="EncProbe").start()


    # ------------------------------------------------------------ 身份
    def refresh_identity(self):
        from config import CFG
        dev = CFG.device_id
        self.lbl_device.setText(" ".join(
            [dev[0:3], dev[3:6], dev[6:9]] if len(dev) >= 9 else [dev]))
        self.lbl_pin.setText(CFG.pin)
        self._update_endpoint()
        self._build_qr()

    def _update_endpoint(self):
        from config import CFG
        import connect_info
        port = int(CFG.get("port"))
        lines = []
        lines.append("本机  http://127.0.0.1:%d/ws" % port)
        lan = connect_info.primary_lan_ip()
        if lan and not lan.startswith("127."):
            lines.append("局域网  %s:%d" % (lan, port))
        host = self._tunnel_host()
        if host:
            lines.append("公网  wss://%s/ws" % host)
        self.lbl_endpoint.setText("\n".join(lines))

    def _tunnel_host(self) -> str:
        for p in (Path.home() / ".cloudflared" / "config.yml",
                  Path("D:/Desktop/sx/config.yml")):
            try:
                if not p.exists():
                    continue
                for line in p.read_text(encoding="utf-8",
                                        errors="ignore").splitlines():
                    line = line.strip()
                    if line.startswith("- hostname:"):
                        return line.split(":", 1)[1].strip()
            except Exception:
                pass
        return ""

    def _build_qr(self):
        from config import CFG
        import connect_info
        import qr_render
        import wol

        mac = ""
        try:
            mac = wol.info().get("mac", "")
        except Exception:
            pass
        uri = connect_info.build_uri(
            device_id=CFG.device_id,
            pin=CFG.pin,
            host=self._tunnel_host() or connect_info.primary_lan_ip(),
            port=int(CFG.get("port")),
            tls=bool(self._tunnel_host()),
            lan_ip=connect_info.primary_lan_ip(),
            mac=mac,
            name=str(CFG.get("device_name")),
        )
        pm = qr_render.render_qpixmap(uri, 256)
        if pm is None or pm.isNull():
            self.qr_label.setText("二维码不可用\n(装 qrcode)")
            return
        self._qr_pixmap = pm
        self.qr_label.setPixmap(pm.scaled(124, 124, Qt.KeepAspectRatio,
                                          Qt.SmoothTransformation))
        self.sig_qr.emit(uri)

    def _on_qr(self, uri: str):
        pass    # 预留给"复制连接串"按钮

    def _rotate_pin(self):
        import secrets
        from config import CFG
        new = "".join(secrets.choice("0123456789") for _ in range(6))
        CFG.set("pin", new)
        self.lbl_pin.setText(new)
        self._build_qr()
        self.sig_toast.emit("ok", "已更换临时密码：%s" % new)

    # ------------------------------------------------------------ 设置推送
    def _push_quality(self):
        if not self.host:
            return
        try:
            fps = self.cmb_fps.currentData()
            width = self.cmb_width.currentData()
            bitrate = self.sld_bitrate.value()
            self.host.apply_quality({
                "fps": fps, "maxWidth": width, "bitrateKbps": bitrate})
            self.lbl_bitrate.setText("%.1f Mbps" % (bitrate / 1000.0))
            from config import CFG
            CFG.set("fps", fps)
            CFG.set("max_width", width)
            CFG.set("video_bitrate_kbps", bitrate)
        except Exception as e:
            log.debug("push quality failed: %s", e)

    def _on_bitrate_slide(self, v: int):
        self.lbl_bitrate.setText("%.1f Mbps" % (v / 1000.0))

    def _toggle_clipboard(self, on: bool):
        if self.host:
            self.host.apply_setting("clipboard_sync", on)
        self.sig_toast.emit("ok", "剪贴板同步已%s" % ("开启" if on else "关闭"))

    def _toggle_audio(self, on: bool):
        if self.host:
            r = self.host.apply_audio(on)
            if not r.get("ok"):
                self.sig_toast.emit("warn", r.get("message", "音频不可用"))
                self.chk_audio.setChecked(False)

    def _switch_monitor(self):
        if not self.host:
            return
        idx = self.cmb_monitor.currentData()
        self.host.apply_quality({"monitor": idx})

    def refresh_monitors(self):
        try:
            from capture.displays import list_monitors
            mons = list_monitors()
        except Exception:
            mons = []
        cur = self.cmb_monitor.currentIndex()
        self.cmb_monitor.blockSignals(True)
        self.cmb_monitor.clear()
        for m in mons:
            label = "%dx%d%s" % (m["width"], m["height"],
                                 "  (主)" if m["primary"] else "")
            self.cmb_monitor.addItem(label, m["index"])
        if not mons:
            self.cmb_monitor.addItem("主显示器", 0)
        self.cmb_monitor.setCurrentIndex(min(cur, self.cmb_monitor.count() - 1))
        self.cmb_monitor.blockSignals(False)

    # ------------------------------------------------------------ 自检
    def _run_diag(self):
        self.btn_diag.setEnabled(False)
        self.lbl_diag_hint.setText("检查中…")

        def work():
            import diagnostics
            try:
                from config import CFG
                r = diagnostics.run_all(int(CFG.get("port")),
                                        include_firewall=True)
            except Exception as e:
                r = {"ok": False, "failed": ["crash"], "total": 0,
                     "passed": 0, "results": {}, "error": str(e)}
            self.sig_diag.emit(r)

        threading.Thread(target=work, daemon=True, name="Diag").start()

    def _run_fix(self):
        self.btn_fix.setEnabled(False)
        self.lbl_diag_hint.setText("修复中…")

        def work():
            import diagnostics
            try:
                from config import CFG
                # ★ 用 auto_fix 而不是逐个调 fix_xxx：
                #   auto_fix 会先自检 → 只修能修的（input/firewall/
                #   startup/privacy）→ 再自检对比，返回 improved 差值。
                #   逐个调会把不需要修的也跑一遍（比如每次都重写注册表），
                #   而且拿不到"修好了几项"这个信息。
                r = diagnostics.auto_fix(int(CFG.get("port")))
                # auto_fix 返回 {"before","actions","after","improved","ok"}，
                # UI 需要 after 的完整结构
                after = r.get("after") or {}
                full = diagnostics.run_all(int(CFG.get("port")),
                                           include_firewall=True)
                full["_fix"] = {
                    "improved": r.get("improved", 0),
                    "actions": [
                        {"key": a.get("key"), "ok": a.get("ok"),
                         "detail": a.get("detail", "")}
                        for a in (r.get("actions") or [])
                    ],
                }
                self.sig_diag.emit(full)
            except Exception as e:
                r = {"ok": False, "failed": ["crash"], "total": 0,
                     "passed": 0, "results": {}, "error": str(e)}
                self.sig_diag.emit(r)

        threading.Thread(target=work, daemon=True, name="Fix").start()

    def _on_diag(self, r: dict):
        self.btn_diag.setEnabled(True)
        self.btn_fix.setEnabled(True)

        # 清空旧行
        while self.diag_box.count():
            item = self.diag_box.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

        # ★ 这里的 key 必须与 diagnostics.CHECKS 完全对应，
        #   否则新增的检查项在 UI 上不显示（看起来「自检少了几项」）。
        #   diagnostics.py 当前有 8 项：port/input/screen/firewall/
        #   startup/encoder/privacy/disk。
        NAMES = {
            "port": "信令端口",
            "input": "输入引擎",
            "screen": "屏幕捕获",
            "firewall": "防火墙",
            "startup": "开机自启",
            "encoder": "硬件编码",
            "privacy": "隐私模式",
            "disk": "数据目录",
        }
        results = r.get("results") or {}
        for key, name in NAMES.items():
            v = results.get(key)
            if not v:
                continue
            row = QWidget()
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(8)
            ok = bool(v.get("ok"))
            # 软失败（encoder / firewall）用黄色，不算错误
            soft = bool(v.get("soft_ok")) or key == "firewall"
            color = C_OK if ok else (C_WARN if soft else C_ERR)
            d = Dot(color, 8)
            lay.addWidget(d)
            nl = QLabel(name)
            nl.setStyleSheet("font-size:12px;")
            nl.setFixedWidth(76)
            lay.addWidget(nl)
            detail = str(v.get("detail", ""))[:88]
            if (not ok) and soft:
                detail = detail[:78] + "（建议）"
            dl = QLabel(detail)
            dl.setStyleSheet("color:%s;font-size:11px;" % C_DIM)
            dl.setWordWrap(False)
            lay.addWidget(dl, 1)
            ms = QLabel("%dms" % v.get("ms", 0))
            ms.setStyleSheet("color:#5A6577;font-size:10px;")
            lay.addWidget(ms)
            self.diag_box.addWidget(row)

        total = r.get("total", 0)
        passed = r.get("passed", 0)
        hard = r.get("hard_fail") or []
        fix = r.get("_fix") or {}
        suffix = ""
        if fix:
            imp = fix.get("improved", 0)
            done = len([a for a in (fix.get("actions") or [])
                        if a.get("ok")])
            suffix = "（修复 %d 项，改善 %d 项）" % (done, imp)

        if r.get("ok"):
            self.lbl_diag_hint.setText(
                "全部通过（%d/%d）· 耗时 %dms%s"
                % (passed, total, r.get("elapsedMs", 0), suffix))
        elif not hard:
            self.lbl_diag_hint.setText(
                "核心项全部通过（%d/%d）· 另有 %d 项建议优化%s"
                % (passed, total, len(r.get("soft_fail") or []), suffix))
        else:
            bad = "、".join(NAMES.get(k, k) for k in hard)
            self.lbl_diag_hint.setText(
                "通过 %d/%d，需要处理：%s%s"
                % (passed, total, bad, suffix or "（可点「一键修复」）"))

    # ------------------------------------------------------------ 状态刷新
    def _on_tick(self):
        if not self.host:
            return
        try:
            snap = self.host.snapshot()
        except Exception:
            return
        peer = snap.get("peer") or {}
        active = bool(peer.get("active"))
        state = peer.get("state") or "idle"
        chans = peer.get("channels") or {}

        if active and state == "connected":
            self._connected = True
            self.state_dot.set_color(C_OK)
            self.state_label.setText("已连接")
            self.state_label.setStyleSheet("color:%s;font-size:12px;" % C_OK)
            ctl = chans.get("input", "")
            self.lbl_peer.setText(
                "会话 %s   ·  通道 input=%s" % (peer.get("sessionId", "-"), ctl))
        elif active:
            self._connected = False
            self.state_dot.set_color(C_WARN)
            self.state_label.setText("协商中")
            self.state_label.setStyleSheet("color:%s;font-size:12px;" % C_WARN)
            self.lbl_peer.setText("P2P 打洞中… (%s)" % state)
        else:
            self._connected = False
            self.state_dot.set_color(C_DIM)
            self.state_label.setText("未连接")
            self.state_label.setStyleSheet("color:%s;font-size:12px;" % C_DIM)
            self.lbl_peer.setText("等待控制端接入…")

    def _on_state(self, state: str, detail: str):
        self._on_tick()
        # ★ 被控时显示悬浮提示条（对标 RustDesk / ToDesk）
        #
        # 用户被控时本机界面上完全看不出"有人正在看屏幕、操作鼠标"，
        # 这是安全隐患。提示条常驻在主屏右上角，带「断开」按钮，
        # 让被控方随时能主动踢掉控制端。
        try:
            self._sync_control_banner(state, detail)
        except Exception as e:
            log.debug("banner sync failed: %s", e)

    def _sync_control_banner(self, state: str, detail: str = ""):
        """按会话状态显示/隐藏提示条。"""
        from control_banner import BannerController
        if not hasattr(self, "_banner"):
            self._banner = BannerController(
                on_disconnect=self._banner_disconnect)

        s = (state or "").lower()
        if "connected" in s:
            # 尝试从 RUNTIME 里拿控制端名字
            name = ""
            try:
                from config import RUNTIME
                name = str(RUNTIME.get("controller_name") or "")
            except Exception:
                pass
            self._banner.on_connected(name or "外部设备")
        elif any(k in s for k in ("closed", "disconnected", "failed",
                                  "idle", "none")):
            self._banner.on_disconnected()

    def _banner_disconnect(self):
        """用户从提示条点了「断开」→ 关掉当前会话。

        ★ 为什么要通过 RUNTIME 回调
        ---------------------------
        `SessionManager` 是 asyncio 世界里的实例，UI 线程拿不到它。
        正确做法是启动时把「断开」函数注册进 RUNTIME，
        UI 线程调用时用 `loop.call_soon_threadsafe` 投递到 asyncio 线程。
        """
        log.warning("[SECURITY] 被控方主动断开当前会话")
        fn = None
        try:
            from config import RUNTIME
            fn = RUNTIME.get("hangup")
        except Exception:
            pass

        if fn is not None:
            try:
                fn()
                log.info("hangup dispatched via RUNTIME")
            except Exception as e:
                log.warning("hangup failed: %s", e)
        else:
            log.warning("no hangup handler registered; "
                        "session will close when controller disconnects")

        try:
            if hasattr(self, "_banner"):
                self._banner.on_disconnected()
        except Exception:
            pass
        self._toast("warn", "已断开远程控制")

    def _on_stats(self, d: dict):
        self._last_stats = d
        if d.get("bitrateKbps"):
            self.m_bitrate.set_value("%.0f kbps" % d["bitrateKbps"])
        if d.get("rttMs") is not None:
            self.m_rtt.set_value("%.0f ms" % d["rttMs"])
        fps = d.get("fps") or d.get("grabberFps")
        if fps:
            self.m_fps.set_value("%.0f fps" % fps)
        res = d.get("resolution") or []
        if len(res) == 2 and res[0]:
            self.m_res.set_value("%d×%d" % (res[0], res[1]))
        if d.get("codec"):
            self.m_codec.set_value(str(d["codec"]))

    def _toast(self, level: str, message: str):
        """统一的提示入口（UI 各处都在调 `self._toast(...)`）。

        ★ 为什么需要这个方法
        ------------------
        之前 `ui_main.py` 里有 13 处 `self._toast(...)` 调用，
        但**从来没有定义过 `_toast`**，只有 `_on_toast`。
        结果点「防火墙」开关时直接抛：

            AttributeError: 'MainWindow' object has no attribute '_toast'

        整个 UI 线程崩溃（日志里是 CRITICAL uncaught exception）。

        这是第三次出现「引用了不存在的函数」（前两次是 log、_is_win）。
        """
        try:
            self._on_toast(level, message)
        except Exception:
            log.info("toast[%s] %s", level, message)

    def _on_toast(self, level: str, message: str):
        if self._tray:
            icon = {"ok": QSystemTrayIcon.Information,
                    "warn": QSystemTrayIcon.Warning,
                    "err": QSystemTrayIcon.Critical}.get(
                        level, QSystemTrayIcon.Information)
            self._tray.showMessage("stxdesk", message, icon, 3000)
        log.info("toast[%s] %s", level, message)

    # ------------------------------------------------------------ 关闭行为
    def closeEvent(self, e):
        """点 × 的语义由 `window_lifecycle.WindowLifecycle` 接管。

        它会判定四种情况（顺序很重要）：
          1. 系统正在关机/注销  → 放行（绝不阻止系统关机）
          2. 已在退出流程       → 放行
          3. 用户设为"彻底退出"  → 走清理并退出
          4. 其余              → 隐藏到托盘 + 首次提示气泡
        """
        if self.lifecycle is not None:
            handled = self.lifecycle.handle_close(e)
            if handled:
                return
            e.accept()
            return

        # ---- 兜底（lifecycle 未注入时，退化到最简行为）
        if self._tray and self._tray.isVisible():
            e.ignore()
            self.hide()
            self._tray.showMessage(
                "stxdesk", "已最小化到托盘，仍在后台运行",
                QSystemTrayIcon.Information, 2500)
        else:
            e.accept()


# ---------------------------------------------------------------- 托盘
class TrayController(QObject):
    """QSystemTrayIcon 封装。

    ★ 关于交接文档里"PyInstaller 托盘报错 5"的坑：
      那个问题是旧项目用 **ctypes Shell_NotifyIcon** 直接调 Win32 API
      导致的（PyInstaller 打包后消息窗口类注册被拦）。
      PyQt5 的 QSystemTrayIcon 走的是 Qt 自己的 QPlatformSystemTrayIcon，
      已经在无数 PyInstaller 项目里验证过可用。
      本实现保留一个 powershell 兜底：QSystemTrayIcon 不可用时自动切换。
    """

    def __init__(self, window: MainWindow, on_quit):
        super().__init__()
        self.window = window
        self.on_quit = on_quit
        self.tray: t.Optional[QSystemTrayIcon] = None
        self._fallback_proc = None

    def start(self) -> bool:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            log.warning("system tray not available, using powershell fallback")
            return self._start_fallback()

        ic = _icon_path()
        icon = QIcon(ic) if ic else self.window.windowIcon()
        if icon.isNull():
            # 兜底：画一个黑底白减号
            pm = QPixmap(32, 32)
            pm.fill(QColor("#000000"))
            p = QPainter(pm)
            p.fillRect(8, 14, 16, 4, QColor("#FFFFFF"))
            p.end()
            icon = QIcon(pm)

        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip("stxdesk · 远程控制")

        menu = QMenu()
        act_show = menu.addAction("显示主界面")
        act_show.triggered.connect(self._show_window)

        act_code = menu.addAction("查看接入码")
        act_code.triggered.connect(self._show_code)

        menu.addSeparator()
        act_quit = menu.addAction("退出程序")
        act_quit.triggered.connect(self._quit)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_activated)
        self.tray.show()
        self.window._tray = self.tray
        log.info("tray icon started (Qt native)")
        return True

    def _on_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._show_window()

    def _show_window(self):
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def _show_code(self):
        from config import CFG
        QMessageBox.information(
            self.window, "接入码",
            "设备号：%s\n临时密码：%s" % (CFG.device_id, CFG.pin))

    def _quit(self):
        try:
            if self.tray:
                self.tray.hide()
        except Exception:
            pass
        if self._fallback_proc:
            try:
                self._fallback_proc.terminate()
            except Exception:
                pass
        self.on_quit()

    # ---------------------------------------------------------- PowerShell 兜底
    def _start_fallback(self) -> bool:
        """QSystemTrayIcon 不可用时，用 PowerShell + WinForms 画图标。

        这条路是交接文档验证过的方案，作为最后兜底保留。
        """
        import subprocess
        import sys
        from config import VERSION

        ico = ASSETS / "icon.ico"
        if not ico.exists():
            log.warning("no icon for fallback tray")
            return False

        ps = r'''
param([string]$Icon, [string]$Tip)
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$ni = New-Object System.Windows.Forms.NotifyIcon
$ni.Icon = New-Object System.Drawing.Icon($Icon)
$ni.Text = $Tip
$ni.Visible = $true
$ni.add_MouseDoubleClick({ Start-Process "http://127.0.0.1:8443/" })
$host.UI.RawUI.WindowTitle = "stxdesk-tray"
# 必须有消息泵，否则脚本立刻退出
[System.Windows.Forms.Application]::Run()
'''
        tmp = ASSETS / "_tray_fallback.ps1"
        try:
            # ★ UTF-8 带 BOM：PowerShell 5.1 否则按 GBK 解析，中文注释会把脚本切坏
            tmp.write_text(ps, encoding="utf-8-sig")
            kw = {}
            if sys.platform == "win32":
                kw["creationflags"] = 0x08000000
            self._fallback_proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-WindowStyle", "Hidden", "-File", str(tmp),
                 "-Icon", str(ico), "-Tip", "stxdesk v%s" % VERSION],
                **kw)
            log.info("tray fallback started (powershell)")
            return True
        except Exception as e:
            log.warning("tray fallback failed: %s", e)
            return False


# ---------------------------------------------------------------- 独立运行
def run_standalone(host=None) -> int:
    """只起 UI（不启动 WebRTC），用于调试界面。"""
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("stxdesk")
    ic = _icon_path()
    if ic:
        app.setWindowIcon(QIcon(ic))

    win = MainWindow(host)
    tray = TrayController(win, lambda: (app.quit(), None)[1])
    tray.start()
    win.show()
    win.refresh_monitors()
    return app.exec_()


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(run_standalone())
