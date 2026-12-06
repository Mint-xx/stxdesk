# -*- coding: utf-8 -*-
"""更新进度弹窗（PyQt5）。

设计要点
========
1. **不跳浏览器**
   用户点「立即更新」后，进度条在本窗口里走完，下载完自动替换重启。
   跳网页会让用户以为要自己去下载，体验断裂。

2. **下载在后台线程**
   `updater.download()` 是阻塞的 urllib，必须放线程里，
   否则界面冻结、进度条不动（用户会以为卡死）。

3. **跨线程只通过 pyqtSignal**
   Qt 的控件只能在主线程碰。工作线程只 emit 信号。

4. **强制更新不可取消**
   manifest 里 `forced: true` 时不显示「稍后」按钮 ——
   用于安全修复场景。

5. **失败要说人话**
   "更新源不在白名单" 这种技术错误对用户无意义，
   转成 "当前网络无法访问更新服务器"。

用法
====
    dlg = UpdateDialog(parent, info)          # info = updater.check() 的返回
    if dlg.exec_() == QDialog.Accepted:
        ...     # 已下载完成，用户选择立即重启
"""
from __future__ import annotations

import threading
import typing as t

from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton,
    QTextEdit, QVBoxLayout,
)

# ---- 与主界面一致的配色
C_BG = "#0E1116"
C_CARD = "#171C24"
C_LINE = "#242C38"
C_TEXT = "#E6EDF7"
C_DIM = "#7D8799"
C_ACCENT = "#2F81F7"
C_OK = "#3FB950"
C_ERR = "#F85149"


def _human_error(msg: str) -> str:
    """把技术错误翻成人话。"""
    m = (msg or "").lower()
    if "白名单" in msg or "bad host" in m:
        return "更新源不在允许列表内，请从官方 Releases 页手动下载。"
    if "timed out" in m or "timeout" in m:
        return "连接更新服务器超时，请检查网络后重试。"
    if "urlopen error" in m or "connection" in m:
        return "无法连接更新服务器（可能被网络或代理拦截）。"
    if "sha" in m:
        return "下载文件校验失败（可能传输中被篡改），已中止。"
    if "404" in m:
        return "更新文件不存在，可能该版本已被撤回。"
    return msg or "未知错误"


class UpdateDialog(QDialog):
    """更新提示 + 进度条。"""

    sig_progress = pyqtSignal(int, int)      # (已下载, 总字节)
    sig_done = pyqtSignal(dict)              # download() 的返回
    sig_failed = pyqtSignal(str)

    def __init__(self, parent, info: dict):
        super().__init__(parent)
        self.info = info or {}
        self.downloading = False
        self.done_ok = False
        self.result_path = ""

        self.setWindowTitle("发现新版本")
        self.setMinimumWidth(420)
        self.setStyleSheet(
            "QDialog{background:%s;}"
            "QLabel{color:%s;}"
            "QProgressBar{border:1px solid %s;border-radius:5px;"
            "background:%s;text-align:center;color:%s;height:18px;}"
            "QProgressBar::chunk{background:%s;border-radius:4px;}"
            "QPushButton{background:%s;color:%s;border:1px solid %s;"
            "border-radius:6px;padding:7px 16px;font-size:12px;}"
            "QPushButton:hover{background:#1F2733;}"
            "QPushButton#primary{background:%s;color:white;border:none;}"
            "QPushButton#primary:hover{background:#2F6FD8;}"
            "QTextEdit{background:%s;color:%s;border:1px solid %s;"
            "border-radius:6px;font-size:11px;}"
            % (C_BG, C_TEXT, C_LINE, C_CARD, C_TEXT, C_ACCENT,
               C_CARD, C_TEXT, C_LINE, C_ACCENT, C_CARD, C_DIM, C_LINE)
        )

        self._build()

        self.sig_progress.connect(self._on_progress)
        self.sig_done.connect(self._on_done)
        self.sig_failed.connect(self._on_failed)

    # ------------------------------------------------------------ UI
    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)

        # 标题行
        cur = self.info.get("current", "?")
        latest = self.info.get("latest", "?")
        title = QLabel("发现新版本 %s" % latest)
        f = QFont()
        f.setPointSize(13)
        f.setBold(True)
        title.setFont(f)
        lay.addWidget(title)

        sub = QLabel("当前版本 %s  →  最新版本 %s" % (cur, latest))
        sub.setStyleSheet("color:%s;font-size:11px;" % C_DIM)
        lay.addWidget(sub)

        # 更新说明
        notes = (self.info.get("notes") or "").strip()
        if notes:
            box = QTextEdit()
            box.setReadOnly(True)
            box.setPlainText(notes)
            box.setMaximumHeight(110)
            lay.addWidget(box)

        # 强制更新提示
        if self.info.get("forced"):
            warn = QLabel("此版本为必要安全更新，必须完成才能继续使用。")
            warn.setStyleSheet("color:%s;font-size:11px;" % C_ERR)
            warn.setWordWrap(True)
            lay.addWidget(warn)

        # 进度条
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setVisible(False)
        lay.addWidget(self.bar)

        # 状态行
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color:%s;font-size:11px;" % C_DIM)
        self.lbl_status.setWordWrap(True)
        lay.addWidget(self.lbl_status)

        lay.addStretch(1)

        # 按钮
        row = QHBoxLayout()
        row.addStretch(1)

        self.btn_later = QPushButton("稍后提醒")
        self.btn_later.clicked.connect(self.reject)
        if self.info.get("forced"):
            self.btn_later.setVisible(False)
        row.addWidget(self.btn_later)

        self.btn_go = QPushButton("立即更新")
        self.btn_go.setObjectName("primary")
        self.btn_go.clicked.connect(self.start_download)
        row.addWidget(self.btn_go)

        lay.addLayout(row)

    # ------------------------------------------------------------ 下载
    def start_download(self):
        if self.downloading:
            return
        url = self.info.get("url") or ""
        if not url:
            self.lbl_status.setText("更新包地址缺失，请到 Releases 页手动下载。")
            return

        self.downloading = True
        self.btn_go.setEnabled(False)
        self.btn_go.setText("下载中…")
        self.btn_later.setEnabled(False)
        self.bar.setVisible(True)
        self.bar.setValue(0)
        self.lbl_status.setText("正在连接更新服务器…")

        sha = self.info.get("sha256") or ""

        def work():
            import updater
            try:
                def on_prog(got, total):
                    self.sig_progress.emit(int(got), int(total))
                r = updater.download(url, sha, progress=on_prog)
            except Exception as e:
                r = {"ok": False, "error": str(e)}
            if r.get("ok"):
                self.sig_done.emit(r)
            else:
                self.sig_failed.emit(str(r.get("error") or "下载失败"))

        threading.Thread(target=work, daemon=True, name="UpdDl").start()

    def _on_progress(self, got: int, total: int):
        if total > 0:
            pct = int(got * 100 / total)
            self.bar.setValue(pct)
            self.lbl_status.setText(
                "正在下载… %.1f / %.1f MB（%d%%）"
                % (got / 1048576, total / 1048576, pct))
        else:
            self.lbl_status.setText("正在下载… %.1f MB" % (got / 1048576))

    def _on_done(self, r: dict):
        self.downloading = False
        self.done_ok = True
        self.result_path = str(r.get("path") or "")
        self.bar.setValue(100)
        self.lbl_status.setText("下载完成，点「立即重启」以应用更新。")
        self.btn_go.setEnabled(True)
        self.btn_go.setText("立即重启")
        self.btn_go.clicked.disconnect()
        self.btn_go.clicked.connect(self._apply_and_quit)
        if not self.info.get("forced"):
            self.btn_later.setEnabled(True)
            self.btn_later.setText("取消")

    def _on_failed(self, err: str):
        self.downloading = False
        self.bar.setVisible(False)
        self.lbl_status.setText("更新失败：" + _human_error(err))
        self.btn_go.setEnabled(True)
        self.btn_go.setText("重试")
        self.btn_later.setEnabled(True)

    def _apply_and_quit(self):
        """写替换脚本并退出主进程。

        ★ 按更新包类型分流
        ------------------
        我们发布的正式形态是 **onedir zip**（`stxdesk-host-win64.zip`，
        163 MB），不是单 exe —— 单 exe 缺 `_internal/` 起不来。

        · zip  → apply_zip()（备份 _internal → 解压覆盖 → 失败回滚）
        · exe  → apply()（单文件替换）

        `apply()` 的 args 默认从 ("--tray",) 改成了 ()，
        更新完正常打开主界面 —— 否则用户点了「立即重启」
        结果静默进托盘，以为失败。
        """
        import updater
        try:
            kind = updater.detect_update_kind(self.info)
            self.lbl_status.setText(
                "正在应用更新（%s）…" % ("完整包" if kind == "zip"
                                        else "单文件"))
            if kind == "zip":
                r = updater.apply_zip(self.result_path, restart=True)
            elif kind == "exe":
                r = updater.apply(self.result_path, restart=True)
            else:
                self.lbl_status.setText(
                    "更新包类型无法识别，请到 GitHub Releases 手动下载")
                return
            if not r.get("ok"):
                self.lbl_status.setText(
                    "无法应用更新：%s" % (r.get("error") or "未知错误"))
                return
        except Exception as e:
            self.lbl_status.setText("无法应用更新：%s" % e)
            return

        # 主进程退出，bat 会在退出后替换文件并重启
        from PyQt5.QtWidgets import QApplication
        QApplication.quit()

    # ------------------------------------------------------------ 关闭保护
    def reject(self):
        if self.downloading and self.info.get("forced"):
            return          # 强制更新时不许中途关
        super().reject()

    def closeEvent(self, e):
        if self.downloading and self.info.get("forced"):
            e.ignore()
            return
        super().closeEvent(e)


# ---------------------------------------------------------------- 独立测试
if __name__ == "__main__":
    import sys
    from PyQt5.QtWidgets import QApplication

    app = QApplication(sys.argv)
    demo = {
        "ok": True, "has_update": True,
        "current": "0.1.0", "latest": "0.2.0",
        "url": "https://github.com/Mint-xx/stxdesk/releases/latest/"
               "download/stxdesk-host.exe",
        "sha256": "", "forced": False,
        "notes": "## 更新内容\n\n- 修复 H.264 level 导致的 Android 黑屏\n"
                 "- 新增局域网无损画质\n- 优化弱网降级策略\n",
    }
    d = UpdateDialog(None, demo)
    d.exec_()
