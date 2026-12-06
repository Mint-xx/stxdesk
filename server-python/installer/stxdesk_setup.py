# -*- coding: utf-8 -*-
"""stxdesk 安装程序（单文件 EXE，tkinter 界面，无浏览器）。

设计参照 g/syrc_setup.py，针对 stxdesk 的特点做了三处关键改动：

  ① 设备号/PIN 保留（最重要）
     stxdesk 的 data/config.json 里是 device_id 与 pin。用户升级后
     如果设备号变了，他记下的号就失效，所有控制端都要重新配对。
     所以升级时必须精确备份并恢复这一个文件，其它都可覆盖。

  ② 目录选择策略
     D 盘存在且可写 → D:\\stxdesk
     否则 → %LOCALAPPDATA%\\Programs\\stxdesk
     不用 Program Files（需要管理员，且 UAC 会打断安装流程）。

  ③ 防火墙规则
     非管理员时跳过并提示（首次连接 Windows 会弹窗，选允许即可），
     不因为这一项失败整个安装。

构建
====
    python server-python/scripts/make_installer_exe.py

    产物：dist-release/stxdesk-Setup.exe（约 40~45 MB）
         = 本脚本 + PyInstaller 运行时 + 内嵌 payload.zip（~160 MB 压缩后）

卸载
====
    安装目录下的 Uninstall.exe --uninstall
"""
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import zipfile
from tkinter import filedialog, messagebox, ttk

APP_NAME = "stxdesk"
APP_DESC = "P2P 远程控制 · 手机控制电脑"
APP_VER = "0.2.0"
APP_EXE = "stxdesk-host.exe"


def log(msg: str):
    """安装器内部日志。

    ★ 为什么需要它
    --------------
    安装器是 `console=False` 的 windowed exe，`sys.stdout` 是 None，
    所以 `print()` 会被静默丢弃。但排查问题必须留痕。

    ★ 写到哪里
    ----------
    `%TEMP%\\stxdesk-setup.log`，与 `_silent_install` 的日志同一个文件。
    这样交互模式和静默模式的记录能连起来看。

    ★ 为什么永不抛异常
    ------------------
    日志系统自己挂了不能影响安装流程。所有异常都吞掉。
    """
    try:
        import time as _t
        p = os.path.join(tempfile.gettempdir(), "stxdesk-setup.log")
        line = "%s  %s\n" % (_t.strftime("%H:%M:%S"), msg)
        with open(p, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
PUBLISHER = "Mint-xx"
REG_UNINST = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\stxdesk"
REG_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
CREATE_NO_WINDOW = 0x08000000

# ---- 安装状态（四态）
MODE_FRESH = "fresh"          # 没装过
MODE_UPGRADE = "upgrade"      # 装了更旧的
MODE_REPAIR = "repair"        # 装了同版本 → 修复安装
MODE_DOWNGRADE = "downgrade"  # 装了更新的

# ---- 配色（与 APK / 主站保持同一套深色系）
C_BG = "#0f1319"
C_CARD = "#171c23"
C_LINE = "#232a35"
C_TEXT = "#e6eaf2"
C_MUTED = "#7d8799"
C_DIM = "#4a5568"
C_PRI = "#3b82f6"
C_PRI_HOVER = "#2f6fd8"
C_GREEN = "#22c55e"
C_WARN = "#d29922"
C_ERR = "#e5484d"


def _font(size=10, bold=False):
    family = "Microsoft YaHei UI"
    return (family, size, "bold" if bold else "normal")


def is_admin() -> bool:
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def app_base() -> str:
    """当前 EXE / 脚本所在目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def find_payload() -> str | None:
    """找内嵌的 payload.zip。

    查找顺序：
      1) EXE 同目录（开发时直接跑 / 外置模式）
      2) _MEIPASS（PyInstaller datas 解包目录）
      3) EXE 同目录的 data/payload.zip（安装后的备份位置）

    ★ 打包后 payload 在 _MEIPASS，而不是 EXE 同目录。
      _MEIPASS 是 PyInstaller 启动时解出来的临时目录
      （%TEMP%\_MEIxxxxx），进程退出即删。
    """
    base = app_base()

    # 1) 外置
    for name in ("payload.zip", "app.zip"):
        p = os.path.join(base, name)
        if os.path.exists(p):
            return p

    # 2) 内嵌（PyInstaller datas）
    if getattr(sys, "frozen", False):
        mei = getattr(sys, "_MEIPASS", None) or base
        for name in ("payload.zip", "app.zip"):
            p = os.path.join(mei, name)
            if os.path.exists(p):
                return p
        # 有时 datas 会放到子目录
        for name in ("payload.zip", "app.zip"):
            for root, _dirs, files in os.walk(mei):
                if name in files:
                    return os.path.join(root, name)

    return None


def default_dir() -> str:
    """默认安装目录：优先 D 盘，其次用户目录。

    为什么不用 Program Files：
      需要管理员权限，UAC 弹窗会打断安装（在远程桌面/自动化场景
      甚至直接卡死）。用户目录一定可写，零摩擦。

    为什么优先 D 盘：
      用户习惯把软件放 D 盘，且 C 盘常空间紧张。
      stxdesk 解压后约 430 MB。
    """
    for drive in ("D:\\", "E:\\"):
        if not os.path.isdir(drive):
            continue
        cand = os.path.join(drive, APP_NAME)
        try:
            os.makedirs(cand, exist_ok=True)
            probe = os.path.join(cand, ".write_probe")
            with open(probe, "w") as f:
                f.write("x")
            os.remove(probe)
            return cand
        except Exception:
            continue
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Programs", APP_NAME)


def _is_unknown_ver(v: str) -> bool:
    """版本号是否为"读不到"（空 / 未知 / 没有数字）。"""
    s = str(v or "").strip()
    if not s or s in ("未知", "unknown", "None"):
        return True
    return not any(ch.isdigit() for ch in s)


def _ver_tuple(v: str) -> tuple:
    """把 "0.1.0" 解析成 (0,1,0)。解析不了的段当 0。

    为什么不直接用字符串比较：
      "0.10.0" < "0.9.0" 在字符串比较下是 True（'1' < '9'），
      但语义上 0.10.0 更新。必须按数值逐段比。
    """
    out = []
    for seg in str(v or "").strip().split("."):
        num = ""
        for ch in seg:
            if ch.isdigit():
                num += ch
            else:
                break
        out.append(int(num) if num else 0)
    while len(out) < 3:
        out.append(0)
    return tuple(out[:3])


def compare_ver(a: str, b: str) -> int:
    """返回 -1 / 0 / 1（a 比 b 旧 / 相同 / 新）。"""
    ta, tb = _ver_tuple(a), _ver_tuple(b)
    return (ta > tb) - (ta < tb)


def detect_installed() -> tuple[str | None, str]:
    """检测已安装版本，返回 (安装路径, 版本号)。

    注意：这里只负责"有没有装过、装在哪、什么版本"，
    要不要进入升级模式由调用方按版本号决定 ——
    同版本重装应该显示「修复安装」，比当前版本新则提示
    「已安装更新版本」并默认不让继续。
    """
    # 1) 注册表
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_UNINST)
        try:
            path = winreg.QueryValueEx(k, "InstallLocation")[0]
        except Exception:
            path = ""
        try:
            ver = winreg.QueryValueEx(k, "DisplayVersion")[0]
        except Exception:
            ver = ""
        winreg.CloseKey(k)
        if path and os.path.isdir(path) and \
                os.path.exists(os.path.join(path, APP_EXE)):
            return path, ver or "未知"
    except Exception:
        pass

    # 2) 常见位置
    for p in (default_dir(),
              r"D:\stxdesk",
              r"C:\stxdesk",
              os.path.join(os.environ.get("LOCALAPPDATA", ""),
                           "Programs", APP_NAME)):
        try:
            if p and os.path.exists(os.path.join(p, APP_EXE)):
                return p, "未知"
        except Exception:
            pass
    return None, ""


def _make_lnk(lnk_path: str, target: str, args: str = "",
              desc: str = "", icon: str = "") -> bool:
    """创建 .lnk 快捷方式，三级降级。

    手册 3.7 的核心教训
    ===================
    COM 的 `WScript.Shell.Save()` 在某些 Session 下**静默失败** ——
    返回成功但文件根本没生成。所以每条路径最后都必须
    `os.path.exists(lnk_path)` 做真实校验。

    三级降级：
      ① VBS + wscript（最快，无进程开销，SYSm 用的这条）
      ② PowerShell + WScript.Shell COM
      ③ 都失败就返回 False，由调用方决定是否提示

    ★ VBS 文件必须用 **mbcs**（中文系统 = GBK）编码。
      用 UTF-8 写 VBS，wscript 按 ANSI 解析中文路径会乱码，
      表现为「快捷方式创建了但名字是乱码」或直接失败。
    """
    workdir = os.path.dirname(target)
    ico = icon or target

    # ---- ① VBS + wscript
    vbs = None
    try:
        fd, vbs = tempfile.mkstemp(suffix=".vbs")
        os.close(fd)
        lines = [
            'Set sh = CreateObject("WScript.Shell")',
            'Set s = sh.CreateShortcut("%s")' % lnk_path,
            's.TargetPath = "%s"' % target,
            's.WorkingDirectory = "%s"' % workdir,
            's.Description = "%s"' % desc,
            's.IconLocation = "%s"' % ico,
        ]
        if args:
            lines.append('s.Arguments = "%s"' % args)
        lines.append("s.Save")
        # ★ mbcs = 系统 ANSI 代码页（中文 Windows 即 GBK）
        with open(vbs, "w", encoding="mbcs", errors="replace") as f:
            f.write("\r\n".join(lines))
        subprocess.run(["wscript.exe", "//Nologo", vbs],
                       capture_output=True, timeout=15,
                       creationflags=CREATE_NO_WINDOW)
        if os.path.exists(lnk_path):
            return True
    except Exception:
        pass
    finally:
        if vbs:
            try:
                os.remove(vbs)
            except Exception:
                pass

    # ---- ② PowerShell COM
    try:
        ps = (
            "$ws = New-Object -ComObject WScript.Shell; "
            "$sc = $ws.CreateShortcut('%s'); "
            "$sc.TargetPath = '%s'; "
            "$sc.Arguments = '%s'; "
            "$sc.Description = '%s'; "
            "$sc.WorkingDirectory = '%s'; "
            "$sc.IconLocation = '%s'; "
            "$sc.Save()"
            % (lnk_path, target, args, desc, workdir, ico)
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-Command", ps],
            capture_output=True, timeout=30,
            creationflags=CREATE_NO_WINDOW)
        return os.path.exists(lnk_path)
    except Exception:
        return False


# ==================================================================== 安装器
class Installer:
    def __init__(self, payload: str | None):
        self.payload = payload

        self.root = tk.Tk()
        self.root.title("%s 安装程序" % APP_NAME)
        # 窗口尺寸（用户要求缩小：原 640x660 太占屏）
        self.root.geometry("600x460")
        self.root.minsize(560, 420)
        self.root.resizable(True, True)
        self.root.configure(bg=C_BG)
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self._center()
        self._icon()

        # ---- 安装状态检测（三态，不是二态）
        #
        #   MODE_FRESH   没装过      → 「安装」
        #   MODE_UPGRADE 装了更旧的  → 「升级」，显示 旧 → 新
        #   MODE_REPAIR  装了同版本  → 「修复安装」，不显示版本箭头
        #   MODE_DOWNGRADE 装了更新的 → 「降级」，默认不建议
        #
        # ★ 之前只判 old_path is not None 就进升级模式，
        #   同版本重装会显示 "0.1.0 → 0.1.0"，很怪。
        old_path, old_ver = detect_installed()
        self.old_path = old_path
        self.old_ver = old_ver

        if old_path is None:
            self.mode = MODE_FRESH
        elif _is_unknown_ver(old_ver):
            # 查到了安装痕迹但读不到版本 → 当同版本处理（最安全），
            # 不显示 "未知 → 0.1.0" 这种吓人的文案
            self.mode = MODE_REPAIR
        else:
            c = compare_ver(old_ver, APP_VER)
            if c < 0:
                self.mode = MODE_UPGRADE       # 旧 → 新
            elif c == 0:
                self.mode = MODE_REPAIR        # 同版本
            else:
                self.mode = MODE_DOWNGRADE     # 已装更新版本

        # 兼容旧代码里对 upgrade_mode 的引用
        self.upgrade_mode = self.mode in (MODE_UPGRADE, MODE_REPAIR)

        # 工作线程 → 主线程的消息队列
        import queue as _queue
        self._q = _queue.Queue()

        self._build()

        if self.mode != MODE_FRESH:
            self.var_dir.set(old_path)
        if self.mode == MODE_UPGRADE:
            self.root.title("%s 升级程序" % APP_NAME)
        elif self.mode == MODE_REPAIR:
            self.root.title("%s 修复安装" % APP_NAME)
        elif self.mode == MODE_DOWNGRADE:
            self.root.title("%s 安装程序（降级）" % APP_NAME)

    def _center(self):
        self.root.update_idletasks()
        w, h = 640, 660
        x = (self.root.winfo_screenwidth() - w) // 2
        y = (self.root.winfo_screenheight() - h) // 2
        self.root.geometry("%dx%d+%d+%d" % (w, h, x, y))

    def _icon(self):
        try:
            if getattr(sys, "frozen", False):
                self.root.iconbitmap(sys.executable)
        except Exception:
            pass

    # ------------------------------------------------------------ 界面
    def _build(self):
        # ---- 顶栏
        top = tk.Frame(self.root, bg=C_CARD, height=96)
        top.pack(fill="x")
        top.pack_propagate(False)

        # 黑底白减号 logo（用 Canvas 画，不依赖图片）
        logo = tk.Canvas(top, width=52, height=52, bg=C_CARD,
                         highlightthickness=0)
        logo.pack(side="left", padx=(26, 16), pady=22)
        logo.create_rectangle(2, 2, 50, 50, fill="#000000",
                              outline=C_LINE, width=1)
        logo.create_rectangle(13, 24, 39, 28, fill="#ffffff",
                              outline="")

        tf = tk.Frame(top, bg=C_CARD)
        tf.pack(side="left", pady=24)
        if self.mode == MODE_UPGRADE:
            tk.Label(tf, text="升级 %s" % APP_NAME, bg=C_CARD, fg=C_TEXT,
                     font=_font(15, True), anchor="w").pack(anchor="w")
            tk.Label(tf, text="%s  →  %s" % (self.old_ver, APP_VER),
                     bg=C_CARD, fg=C_GREEN, font=_font(10, True),
                     anchor="w").pack(anchor="w", pady=(4, 0))
        elif self.mode == MODE_REPAIR:
            tk.Label(tf, text="修复安装 %s" % APP_NAME, bg=C_CARD, fg=C_TEXT,
                     font=_font(15, True), anchor="w").pack(anchor="w")
            tk.Label(tf, text="已安装相同版本 %s，将覆盖程序文件并保留配置"
                              % APP_VER,
                     bg=C_CARD, fg=C_WARN, font=_font(9),
                     anchor="w").pack(anchor="w", pady=(4, 0))
        elif self.mode == MODE_DOWNGRADE:
            tk.Label(tf, text="降级 %s" % APP_NAME, bg=C_CARD, fg=C_TEXT,
                     font=_font(15, True), anchor="w").pack(anchor="w")
            tk.Label(tf, text="已安装更新版本 %s  →  即将安装 %s"
                     % (self.old_ver, APP_VER),
                     bg=C_CARD, fg=C_ERR, font=_font(9, True),
                     anchor="w").pack(anchor="w", pady=(4, 0))
        else:
            tk.Label(tf, text="安装 %s" % APP_NAME, bg=C_CARD, fg=C_TEXT,
                     font=_font(15, True), anchor="w").pack(anchor="w")
            tk.Label(tf, text="版本 %s · %s" % (APP_VER, APP_DESC),
                     bg=C_CARD, fg=C_MUTED, font=_font(9),
                     anchor="w").pack(anchor="w", pady=(4, 0))

        tk.Frame(self.root, bg=C_LINE, height=1).pack(fill="x")

        # ---- 可滚动主体
        wrap = tk.Frame(self.root, bg=C_BG)
        wrap.pack(fill="both", expand=True)

        self._cv = tk.Canvas(wrap, bg=C_BG, highlightthickness=0)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self._cv.yview)
        body_outer = tk.Frame(self._cv, bg=C_BG)
        body_outer.bind(
            "<Configure>",
            lambda e: self._cv.configure(scrollregion=self._cv.bbox("all")))
        win = self._cv.create_window((0, 0), window=body_outer, anchor="nw")
        self._cv.bind(
            "<Configure>",
            lambda e: self._cv.itemconfig(win, width=e.width))
        self._cv.configure(yscrollcommand=sb.set)
        self._cv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        def _wheel(e):
            try:
                self._cv.yview_scroll(int(-e.delta / 120), "units")
            except Exception:
                pass
        self._cv.bind_all("<MouseWheel>", _wheel)

        body = tk.Frame(body_outer, bg=C_BG)
        body.pack(fill="both", expand=True, padx=28, pady=20)

        # ---- 安装位置
        tk.Label(body, text="安装位置", bg=C_BG, fg=C_MUTED,
                 font=_font(9)).pack(anchor="w")
        pf = tk.Frame(body, bg=C_BG)
        pf.pack(fill="x", pady=(7, 0))

        self.var_dir = tk.StringVar(value=default_dir())
        self.ed_dir = tk.Entry(
            pf, textvariable=self.var_dir, font=_font(9), relief="flat",
            bg="#1f242c", fg=C_TEXT, insertbackground=C_TEXT,
            highlightthickness=1, highlightbackground=C_LINE,
            highlightcolor=C_PRI)
        self.ed_dir.pack(side="left", fill="x", expand=True, ipady=8)
        if self.mode != MODE_FRESH:
            # 已有安装：路径锁定，避免用户改到别处造成"装了两份"
            self.ed_dir.configure(state="readonly",
                                  readonlybackground="#1a1f26")

        self.btn_browse = tk.Button(
            pf, text="浏览…", command=self.browse, bg="#232a35", fg=C_TEXT,
            font=_font(9), relief="flat", bd=0, cursor="hand2",
            padx=14, pady=6, activebackground="#2c3441",
            activeforeground=C_TEXT)
        self.btn_browse.pack(side="left", padx=(8, 0))
        if self.mode != MODE_FRESH:
            self.btn_browse.configure(state="disabled")

        if self.mode == MODE_UPGRADE:
            tk.Label(body,
                     text="检测到旧版本 %s，将原地升级并保留设备号与访问码"
                          % self.old_ver,
                     bg=C_BG, fg=C_GREEN, font=_font(8)).pack(
                anchor="w", pady=(7, 0))
        elif self.mode == MODE_REPAIR:
            tk.Label(body,
                     text="已安装相同版本 %s。继续将覆盖程序文件，"
                          "设备号与访问码会保留。" % APP_VER,
                     bg=C_BG, fg=C_WARN, font=_font(8)).pack(
                anchor="w", pady=(7, 0))
        elif self.mode == MODE_DOWNGRADE:
            tk.Label(body,
                     text="已安装更新的版本 %s。降级可能导致配置不兼容，"
                          "通常不需要继续。" % self.old_ver,
                     bg=C_BG, fg=C_ERR, font=_font(8)).pack(
                anchor="w", pady=(7, 0))
        else:
            tk.Label(body,
                     text="安装后约占 430 MB。建议装在空间充足的磁盘。",
                     bg=C_BG, fg=C_DIM, font=_font(8)).pack(
                anchor="w", pady=(7, 0))

        tk.Frame(body, bg=C_BG, height=16).pack()

        # ---- 选项
        tk.Label(body, text="安装选项", bg=C_BG, fg=C_MUTED,
                 font=_font(9)).pack(anchor="w", pady=(0, 6))

        self.var_desk = tk.BooleanVar(value=True)
        self.var_start = tk.BooleanVar(value=True)
        self.var_auto = tk.BooleanVar(value=False)
        self.var_fw = tk.BooleanVar(value=True)

        # ★★★ 升级模式：极简，不显示任何选项
        #
        # 用户要求：「检测到旧版本时，隐藏开机自启、快捷方式、安装路径
        # 等所有选择！直接显示一个巨大的『开始升级』按钮，一键覆盖。」
        #
        # 理由：升级时这些选择已经存在（快捷方式在、自启配好了），
        # 再问一遍只会让用户困惑"我是不是要重新选"。而且路径也不该
        # 改 —— 改了就变成"装两份"。
        if self.mode in (MODE_UPGRADE, MODE_REPAIR):
            # 升级：路径锁定为旧路径，选项全部沿用旧配置
            self.var_desk.set(True)
            self.var_start.set(True)
            self.var_auto.set(self._old_autostart())
            self.var_fw.set(True)
            tk.Label(
                body,
                text="升级模式：保留原有配置与设备号，直接覆盖程序文件。",
                bg=C_BG, fg=C_OK, font=_font(9),
                justify="left").pack(anchor="w", pady=(0, 4))
            tk.Label(
                body,
                text="快捷方式 / 开机自启 / 防火墙规则 会按原设置保持。",
                bg=C_BG, fg=C_DIM, font=_font(8),
                justify="left").pack(anchor="w")
        else:
            tk.Label(body, text="安装选项", bg=C_BG, fg=C_MUTED,
                     font=_font(9)).pack(anchor="w", pady=(0, 6))
            self._check(body, self.var_desk, "创建桌面快捷方式")
            self._check(body, self.var_start, "安装完成后立即运行")
            self._check(body, self.var_auto,
                        "开机自动启动（静默进入托盘，不弹窗）")
            self._check(body, self.var_fw,
                        "添加防火墙规则（推荐；需要管理员权限）")

        if not is_admin():
            tk.Label(body,
                     text="当前非管理员模式：防火墙规则会被跳过。\n"
                          "首次连接时 Windows 会弹窗，选「允许访问」即可。",
                     bg=C_BG, fg=C_WARN, font=_font(7),
                     justify="left").pack(anchor="w", pady=(2, 0))

        tk.Frame(body, bg=C_BG, height=14).pack()

        # ---- 进度
        self.lb_status = tk.Label(body, text="", bg=C_BG, fg=C_MUTED,
                                  font=_font(8), anchor="w",
                                  wraplength=540, justify="left")
        self.lb_status.pack(anchor="w", pady=(0, 6))

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Stx.Horizontal.TProgressbar",
            troughcolor=C_CARD, background=C_PRI, borderwidth=0,
            lightcolor=C_PRI, darkcolor=C_PRI, thickness=6)
        self.bar = ttk.Progressbar(
            body, mode="determinate", maximum=100,
            style="Stx.Horizontal.TProgressbar")
        self.bar.pack(fill="x")

        # ---- 底部按钮
        bottom = tk.Frame(self.root, bg=C_CARD, height=72)
        bottom.pack(fill="x", side="bottom")
        bottom.pack_propagate(False)

        self.btn_cancel = tk.Button(
            bottom, text="取消", command=self.quit, bg="#232a35", fg=C_TEXT,
            font=_font(10), relief="flat", bd=0, cursor="hand2",
            width=10, pady=8, activebackground="#2c3441",
            activeforeground=C_TEXT)
        self.btn_cancel.pack(side="right", padx=(8, 26), pady=18)

        self.btn_install = tk.Button(
            bottom,
            text={
                MODE_UPGRADE: "开始升级",
                MODE_REPAIR: "覆盖安装",
                MODE_DOWNGRADE: "仍要降级",
            }.get(self.mode, "开始安装"),
            command=self.install, bg=C_PRI, fg="white",
            font=_font(10, True), relief="flat", bd=0, cursor="hand2",
            width=14, pady=8, activebackground=C_PRI_HOVER,
            activeforeground="white")
        self.btn_install.pack(side="right", pady=18)

    def _check(self, parent, var, text):
        f = tk.Frame(parent, bg=C_BG)
        f.pack(fill="x", pady=3)
        tk.Checkbutton(
            f, text=text, variable=var, bg=C_BG, fg=C_TEXT,
            font=_font(10), activebackground=C_BG, activeforeground=C_TEXT,
            selectcolor="#1f242c", cursor="hand2", anchor="w",
            bd=0, highlightthickness=0).pack(side="left")

    def browse(self):
        d = filedialog.askdirectory(title="选择安装位置",
                                    initialdir=self.var_dir.get())
        if d:
            if os.path.basename(d).lower() != APP_NAME:
                d = os.path.join(d, APP_NAME)
            self.var_dir.set(d)

    def _set_status(self, txt, pct=None):
        """★ 只能在主线程调用 —— 真正操作控件的地方。"""
        try:
            self.lb_status.configure(text=txt)
            if pct is not None:
                self.bar["value"] = max(0, min(100, pct))
        except Exception:
            pass

    def status(self, txt, pct=None):
        """★ 线程安全入口：工作线程调这个，只入队不碰控件。

        为什么不能直接改控件
        --------------------
        Tk 不是线程安全的。从工作线程调 `widget.configure()`
        或 `root.update_idletasks()` 会死锁 —— 表现为进度条卡在
        某一步再也不动（用户反馈「卡在正在关闭正在运行的程序」）。

        正确做法：工作线程只往 queue 塞消息，主线程 root.after
        轮询消费。
        """
        try:
            self._q.put(("status", txt, pct))
        except Exception:
            pass

    def _pump_queue(self):
        """主线程轮询：消费工作线程发来的 UI 更新请求。"""
        try:
            for _ in range(50):        # 单次最多处理 50 条，避免饿死主循环
                kind, *args = self._q.get_nowait()
                if kind == "status":
                    self._set_status(*args)
                elif kind == "finish":
                    self._finish_ui(*args)
                elif kind == "fail":
                    self._fail(*args)
                elif kind == "done":
                    self._on_done(*args)
        except Exception:
            pass                        # queue.Empty 或解码失败都忽略
        try:
            self.root.after(80, self._pump_queue)
        except Exception:
            pass

    # ------------------------------------------------------------ 安装
    def install(self):
        target = self.var_dir.get().strip()
        if not target:
            messagebox.showwarning("提示", "请选择安装位置")
            return
        if self.payload is None or not os.path.exists(self.payload):
            messagebox.showerror(
                "安装包损坏",
                "找不到 payload.zip。\n\n"
                "请重新下载完整的安装包（文件应在 40 MB 以上）。")
            return

        # 降级要明确确认
        if self.mode == MODE_DOWNGRADE:
            if not messagebox.askyesno(
                    "确认降级",
                    "已安装更新版本 %s，当前安装包是 %s。\n\n"
                    "降级通常没有必要，且可能导致配置不兼容。\n"
                    "确定要继续吗？" % (self.old_ver, APP_VER),
                    icon="warning", default="no"):
                return

        # 目标目录非空且不是已有安装 → 确认
        if (self.mode == MODE_FRESH and os.path.isdir(target)
                and os.listdir(target)):
            if not messagebox.askyesno(
                    "目录不为空",
                    "「%s」已存在且不为空。\n\n"
                    "继续会覆盖同名文件（data\\ 下的配置会保留），确定吗？"
                    % target):
                return

        self.btn_install.configure(state="disabled", bg="#2a4560")
        self.btn_cancel.configure(state="disabled")
        self.btn_browse.configure(state="disabled")

        # 用线程跑，避免界面冻结
        threading.Thread(target=self._do_install, args=(target,),
                         daemon=True).start()


    def _kill_running(self) -> int:
        """结束正在运行的 stxdesk-host.exe。返回结束的数量。

        用 taskkill 而不是 psutil：
          · 不引入额外依赖（psutil 打包会多 3 MB）
          · taskkill /F 是系统自带，权限行为可预期
          · 返回码 0 = 至少杀了一个
        """
        try:
            r = subprocess.run(
                ["taskkill", "/F", "/IM", APP_EXE],
                capture_output=True, timeout=15,
                creationflags=CREATE_NO_WINDOW)
            out = (r.stdout or b"").decode("gbk", "replace")
            # taskkill 成功时会列一行"成功: 已终止进程"
            if r.returncode == 0 and ("成功" in out or "SUCCESS" in out
                                      or "success" in out.lower()):
                return 1
            # 进程本来就没在跑 → 返回码 128，不算失败
            return 0
        except Exception as e:
            log("kill running failed: %s" % e)
            return 0

    def _do_install(self, target: str):
        try:
            saved_cfg = self._backup_userdata(target)

            # ---- 先杀主程序
            #
            # 为什么必须在解压之前
            # ====================
            # 用户在"程序正在运行"的状态下升级时，stxdesk-host.exe
            # 被 Windows 锁住，zipfile.extract() 会抛 PermissionError。
            # 而早期版本用 `except: pass` 吞掉异常 → 文件没覆盖、
            # 但注册表照写 → 用户看到"已装 0.1.2"实际还是 0.1.1。
            #
            # taskkill 之后要等一会儿让文件句柄真正释放，
            # 不能立刻解压（Windows 的文件锁有几百毫秒延迟）。
            self.status("正在关闭正在运行的程序…", 2)
            killed = self._kill_running()
            if killed:
                log("killed %d running process(es)" % killed)
                time.sleep(1.5)

            self.status("正在创建目录…", 3)
            os.makedirs(target, exist_ok=True)

            self.status("正在解压文件…", 6)
            failed = self._extract(target)

            # ---- 关键文件校验
            #
            # 如果主程序没解出来（被占用/权限/磁盘满），
            # 必须整体判定失败，绝不能继续写注册表 ——
            # 那正是"注册表说 0.1.2、实际是 0.1.1"的成因。
            main_exe = os.path.join(target, APP_EXE)
            if not os.path.exists(main_exe):
                raise RuntimeError(
                    "主程序解压失败，安装中止。\n\n"
                    "可能原因：\n"
                    "  · stxdesk-host.exe 仍被占用（请手动结束进程后重试）\n"
                    "  · 磁盘空间不足（需要约 450 MB）\n"
                    "  · 目标目录没有写入权限")
            if failed:
                log("extract failed files: %s" % failed[:10])

            if saved_cfg:
                self.status("正在恢复设备号与访问码…", 72)
                self._restore_userdata(target, saved_cfg)

            self.status("正在写入卸载程序…", 78)
            self._write_uninstaller(target)

            self.status("正在创建快捷方式…", 84)
            if self.var_desk.get():
                self._desktop_shortcut(target)
            self._startmenu_shortcuts(target)

            # ---- 校验：装进去的版本必须等于安装包版本
            self.status("正在校验安装结果…", 88)
            actual, ok_ver = self._verify_installed_version(target)
            if not ok_ver:
                raise RuntimeError(
                    "安装校验失败！\n\n"
                    "安装包里是 v%s，但安装目录里读到 v%s。\n\n"
                    "文件可能没有正确覆盖（被占用/权限不足）。\n"
                    "请手动结束 stxdesk-host.exe 后重试。\n\n"
                    "目标目录：%s"
                    % (APP_VER, actual or "（读不到）", target))
            log("version verified: %s" % actual)

            self.status("正在注册到「应用和功能」…", 90)
            self._register(target)

            if self.var_auto.get():
                self.status("正在设置开机自启…", 93)
                self._autostart(target, True)

            if self.var_fw.get():
                self.status("正在添加防火墙规则…", 96)
                self._firewall(target)

            self.status("安装完成", 100)
            self._q.put(("finish", target))

        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            self._q.put(("fail", e, tb))

    def _finish_ui(self, target: str):
        self.btn_install.configure(text="完成", state="normal",
                                   bg=C_GREEN, command=lambda: self.finish(target))
        self.btn_cancel.configure(state="disabled")
        if self.var_start.get():
            self._launch(target)

    def _fail(self, e, tb):
        messagebox.showerror("安装失败", "%s\n\n%s" % (e, tb[:600]))
        self.btn_install.configure(state="normal", bg=C_PRI)
        self.btn_cancel.configure(state="normal")
        self.btn_browse.configure(state="normal")
        self.status("安装失败：%s" % e)

    # ------------------------------------------------------------ 各步骤
    def _backup_userdata(self, target: str) -> str | None:
        """备份 data/config.json（设备号 + PIN）。

        ★ 这是整个安装器最关键的一步。
          config.json 里是 device_id 与 pin。升级时如果丢了这两个值，
          用户在手机 App 里存的号就连不上，必须重新配对。

          只备份这一个文件，不备份整个 data/ —— 日志、缓存没必要。
        """
        cfg = os.path.join(target, "data", "config.json")
        if not os.path.exists(cfg):
            return None
        try:
            bak = os.path.join(tempfile.gettempdir(),
                               "stxdesk-config-%d.json" % int(time.time()))
            shutil.copy2(cfg, bak)
            # 读出来给用户看
            try:
                with open(bak, encoding="utf-8") as f:
                    d = json.load(f)
                did = d.get("device_id", "")
                if did:
                    self.status("已备份设备号 %s" % did, 2)
            except Exception:
                pass
            return bak
        except Exception:
            return None

    def _restore_userdata(self, target: str, bak: str):
        cfg_dir = os.path.join(target, "data")
        os.makedirs(cfg_dir, exist_ok=True)
        cfg = os.path.join(cfg_dir, "config.json")
        try:
            shutil.copy2(bak, cfg)
        except Exception:
            pass
        finally:
            try:
                os.remove(bak)
            except Exception:
                pass

    def _extract(self, target: str) -> list:
        """解压 payload。返回失败的文件名列表（空 = 全部成功）。

        ★ 不再 `except: pass`
        ---------------------
        早期版本吞掉所有解压异常，导致"文件被占用 → 跳过 →
        注册表照写"这个严重 bug。现在把失败收集起来，
        由调用方决定是否中止。
        """
        failed = []
        with zipfile.ZipFile(self.payload) as z:
            names = z.namelist()
            total = max(1, len(names))
            for i, n in enumerate(names):
                # 跳过 payload 里不该出现的运行时文件
                # （make_installer 已经排除了，这里是双保险）
                if n in ("data/config.json",) or n.startswith("data/logs/"):
                    continue
                try:
                    # ★ 先删旧文件再解压
                    #
                    # zipfile.extract 的行为是"写入覆盖"，但 Windows 上
                    # 如果目标文件带只读属性或被映射，写入会失败。
                    # 显式删掉能规避只读属性问题（权限不足时照样抛，
                    # 但那种情况会进 failed 列表被报出来）。
                    dest = os.path.join(target, n.replace("/", os.sep))
                    if os.path.isfile(dest):
                        try:
                            os.chmod(dest, 0o666)
                            os.remove(dest)
                        except Exception:
                            pass
                    z.extract(n, target)
                except Exception as e:
                    failed.append("%s (%s)" % (n, e))
                if i % 25 == 0:
                    self.status("正在解压… %d/%d" % (i, total),
                                6 + int(60 * i / total))
        return failed


    def _verify_installed_version(self, target: str) -> tuple:
        """校验安装结果：落盘文件的哈希 == payload 里的哈希。

        ★ 为什么不再启动 exe 探测版本
        -----------------------------
        v0.1.5 起 exe manifest 是 `requireAdministrator`。
        安装器自身没有 uac_admin（要能在普通权限下跑），
        所以 subprocess 启动它会被系统拒绝，`/health` 永远超时。

        改成哈希比对：要验证的本质是「文件真的被覆盖了」，
        不是「这个 exe 能跑」。哈希一致 = 字节级一致，
        比"能起进程"更严格（连文件损坏都能抓）。

        @return (实际哈希前 16 位, 是否一致)
        """
        exe = os.path.join(target, APP_EXE)
        if not os.path.exists(exe):
            return "", False

        got = _file_sha256(exe)
        want = _payload_exe_hash(self.payload) if self.payload else ""

        if not want:
            # payload 里读不到 exe → 无法校验，按"主程序存在"放行
            return got[:16], True
        return got[:16], (got == want)

    def _write_uninstaller(self, target: str):
        """卸载器 = 复制安装器自身，用 --uninstall 参数触发。

        为什么复制自身而不是生成 bat：
          bat 在中文系统下编码问题多（GBK/UTF-8 混用导致乱码），
          而且没有图标、闪黑框。复制自身零成本且有图标。
        """
        me = sys.executable if getattr(sys, "frozen", False) else None
        dst = os.path.join(target, "unstxdesk.exe")
        if me and os.path.exists(me):
            try:
                shutil.copy2(me, dst)
                return
            except Exception:
                pass
        # 非打包环境（开发测试）：写一个 bat 兜底
        bat = os.path.join(target, "Uninstall.bat")
        lines = [
            "@echo off",
            "chcp 65001 >nul",
            "echo 正在卸载 stxdesk…",
            'taskkill /F /IM %s 2>nul' % APP_EXE,
            'reg delete "%s" /v %s /f 2>nul' % (REG_RUN, APP_NAME),
            'reg delete "%s" /f 2>nul' % REG_UNINST,
            'netsh advfirewall firewall delete rule name="stxdesk" >nul 2>&1',
            'netsh advfirewall firewall delete rule name="stxdesk-TCP-8443" >nul 2>&1',
            'netsh advfirewall firewall delete rule name="stxdesk-UDP-8443" >nul 2>&1',
            "echo.",
            "echo 已清除自启、防火墙规则、卸载项。",
            "echo 配置目录保留在：%s\\data" % target,
            "echo 如需彻底删除，请手动删除安装目录。",
            "pause",
        ]
        try:
            with open(bat, "wb") as f:
                f.write("\r\n".join(lines).encode("gbk", "replace"))
        except Exception:
            pass

    def _desktop_shortcut(self, target: str):
        """在桌面创建快捷方式。

        ★ 为什么不能用 %USERPROFILE%\\Desktop
        ====================================
        安装器是 requireAdministrator。提权后 `USERPROFILE` 可能仍然
        指向原用户，但**进程的 shell 上下文切换到了管理员账户**，
        用 `os.path.join(os.environ["USERPROFILE"], "Desktop")`
        拿到的路径在部分场景下是管理员桌面 —— 用户看不到快捷方式。

        正确做法，按优先级：
          1) `SHGetFolderPath(CSIDL_COMMON_DESKTOPDIRECTORY)`
             公共桌面（C:\\Users\\Public\\Desktop）—— 所有用户可见，
             提权安装最可靠
          2) `SHGetFolderPath(CSIDL_DESKTOPDIRECTORY)`
             当前用户桌面
          3) `%PUBLIC%\\Desktop`
          4) `%USERPROFILE%\\Desktop`（最后兜底）
        """
        desk = self._desktop_dir()
        if not desk:
            return
        ok = _make_lnk(os.path.join(desk, "%s.lnk" % APP_NAME),
                       os.path.join(target, APP_EXE), "",
                       "%s · %s" % (APP_NAME, APP_DESC))
        log("desktop shortcut -> %s (ok=%s)" % (desk, ok))

    @staticmethod
    def _desktop_dir() -> str:
        """用 Windows API 取桌面目录（提权安全的做法）。"""
        # 1) 公共桌面（CSIDL_COMMON_DESKTOPDIRECTORY = 0x0019）
        for csidl in (0x0019, 0x0010):        # COMMON_DESKTOP, DESKTOP
            try:
                import ctypes
                buf = ctypes.create_unicode_buffer(260)
                hr = ctypes.windll.shell32.SHGetFolderPathW(
                    None, csidl, None, 0, buf)
                if hr == 0 and buf.value and os.path.isdir(buf.value):
                    return buf.value
            except Exception:
                pass

        # 2) %PUBLIC%\Desktop
        pub = os.environ.get("PUBLIC")
        if pub:
            p = os.path.join(pub, "Desktop")
            if os.path.isdir(p):
                return p

        # 3) %USERPROFILE%\Desktop
        up = os.environ.get("USERPROFILE")
        if up:
            p = os.path.join(up, "Desktop")
            if os.path.isdir(p):
                return p

        # 4) PowerShell 兜底
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "[Environment]::GetFolderPath('CommonDesktopDirectory')"],
                capture_output=True, text=True, timeout=20,
                creationflags=CREATE_NO_WINDOW).stdout.strip()
            if out and os.path.isdir(out):
                return out
        except Exception:
            pass
        return ""

    def _startmenu_shortcuts(self, target: str):
        sm = os.path.join(os.environ.get("APPDATA", ""),
                          "Microsoft", "Windows", "Start Menu", "Programs",
                          APP_NAME)
        try:
            os.makedirs(sm, exist_ok=True)
        except Exception:
            return
        exe = os.path.join(target, APP_EXE)
        _make_lnk(os.path.join(sm, "%s.lnk" % APP_NAME), exe, "",
                  APP_DESC)
        _make_lnk(os.path.join(sm, "查看接入码.lnk"), exe, "--show-code",
                  "查看设备号与访问码")
        _make_lnk(os.path.join(sm, "运行自检.lnk"), exe, "--diagnose",
                  "全链路自检与修复")

    def _register(self, target: str):
        try:
            import winreg
            k = winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_UNINST)
            exe = os.path.join(target, APP_EXE)
            unins = os.path.join(target, "unstxdesk.exe")
            if not os.path.exists(unins):
                unins = os.path.join(target, "Uninstall.bat")
            winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ,
                              "%s 远程控制" % APP_NAME)
            winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, APP_VER)
            winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, target)
            winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ, exe)
            winreg.SetValueEx(k, "UninstallString", 0, winreg.REG_SZ,
                              '"%s" --uninstall' % unins)
            winreg.SetValueEx(k, "Publisher", 0, winreg.REG_SZ, PUBLISHER)
            winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
            try:
                winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD,
                                  self._dir_size_mb(target) * 1024)
            except Exception:
                pass
            winreg.CloseKey(k)
        except Exception:
            pass

    @staticmethod
    def _dir_size_mb(path: str) -> int:
        total = 0
        try:
            for root, _dirs, files in os.walk(path):
                for f in files:
                    try:
                        total += os.path.getsize(os.path.join(root, f))
                    except Exception:
                        pass
        except Exception:
            pass
        return total // (1024 * 1024)

    def _autostart(self, target: str, on: bool):
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN, 0,
                               winreg.KEY_SET_VALUE)
            if on:
                # ★ --silent 让它完全静默启动（不弹窗、不闪黑框）
                winreg.SetValueEx(
                    k, APP_NAME, 0, winreg.REG_SZ,
                    '"%s" --tray --silent' % os.path.join(target, APP_EXE))
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except FileNotFoundError:
                    pass
            winreg.CloseKey(k)
        except Exception:
            pass

    def _firewall(self, target: str):
        """添加防火墙规则。

        非管理员时静默跳过 —— 不弹错误框，因为这不是致命问题：
        首次连接时 Windows 会自动弹窗询问，用户选"允许"效果一样。
        """
        if not is_admin():
            self.status("已跳过防火墙（需要管理员权限）", 99)
            return
        exe = os.path.join(target, APP_EXE)
        cmds = [
            ["netsh", "advfirewall", "firewall", "add", "rule",
             "name=stxdesk", "dir=in", "action=allow",
             "program=%s" % exe, "enable=yes", "profile=any"],
            ["netsh", "advfirewall", "firewall", "add", "rule",
             "name=stxdesk-TCP-8443", "dir=in", "action=allow",
             "protocol=TCP", "localport=8443"],
            ["netsh", "advfirewall", "firewall", "add", "rule",
             "name=stxdesk-UDP-8443", "dir=in", "action=allow",
             "protocol=UDP", "localport=8443"],
        ]
        for c in cmds:
            try:
                subprocess.run(c, capture_output=True, timeout=20,
                               creationflags=CREATE_NO_WINDOW)
            except Exception:
                pass

    def _launch(self, target: str):
        """启动主程序。

        ★ 必须用 ShellExecuteW("runas") 而不是 subprocess.Popen
        ======================================================
        主程序的 manifest 是 `requireAdministrator`。
        `subprocess.Popen` **不会触发 UAC 提权**，它会：

            OSError: [WinError 740] 请求的操作需要提升

        并且这个异常被 `except: pass` 吞掉 —— 用户装完发现
        主程序没启动，App 连上去就报 `peer offline`。

        正确做法：ShellExecuteW 的 "runas" 动词由 shell 处理，
        会正常弹 UAC 并以管理员启动。
        """
        exe = os.path.join(target, APP_EXE)
        if not os.path.exists(exe):
            log("launch skipped: exe not found %s" % exe)
            return

        # 先试 runas（主程序需要管理员）
        try:
            import ctypes
            rc = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", exe, "", target, 1)   # 1 = SW_SHOWNORMAL
            if int(rc) > 32:
                log("launched via runas: rc=%d" % int(rc))
                return
            log("runas returned %d (user may have declined UAC)"
                % int(rc))
        except Exception as e:
            log("runas failed: %s" % e)

        # 兜底：直接 Popen（主程序若是 asInvoker 版本才有效）
        try:
            subprocess.Popen([exe], cwd=target, close_fds=True)
            log("launched via Popen")
        except Exception as e:
            log("launch failed: %s" % e)

    # ------------------------------------------------------------ 收尾
    def finish(self, target: str):
        # 显示设备号，方便用户直接开始用
        cfg = os.path.join(target, "data", "config.json")
        did, pin = "", ""
        if os.path.exists(cfg):
            try:
                with open(cfg, encoding="utf-8") as f:
                    d = json.load(f)
                did = str(d.get("device_id") or "")
                pin = str(d.get("pin") or "")
            except Exception:
                pass
        msg = "安装完成。\n\n安装位置：%s\n" % target
        if did:
            msg += "\n设备号：%s\n访问码：%s\n\n在手机 App 输入设备号和访问码即可连接。" % (did, pin)
        else:
            msg += "\n首次启动时会自动生成设备号与访问码，\n在主界面或托盘菜单「查看接入码」里能看到。"
        messagebox.showinfo("安装完成", msg)
        self.root.destroy()

    def quit(self):
        if self.btn_install["state"] == "disabled":
            if not messagebox.askyesno("确认退出", "正在安装中，确定要中止吗？"):
                return
        self.root.destroy()

    def run(self):
        # 启动队列轮询（工作线程的 UI 更新由它消费）
        self.root.after(80, self._pump_queue)
        self.root.mainloop()


# ==================================================================== 卸载
def run_uninstall():
    base = app_base()
    r = tk.Tk()
    r.withdraw()
    r.title("卸载 %s" % APP_NAME)

    if not messagebox.askyesno(
            "卸载 stxdesk",
            "确定要卸载 stxdesk 吗？\n\n"
            "将删除：\n"
            "  · 程序文件（%s）\n"
            "  · 快捷方式\n"
            "  · 开机自启项\n"
            "  · 防火墙规则\n\n"
            "会保留 data\\ 目录（含设备号与访问码），\n"
            "如需彻底清除请安装后手动删除。" % base):
        r.destroy()
        return

    # 1) 杀进程
    try:
        subprocess.run(["taskkill", "/F", "/IM", APP_EXE],
                       capture_output=True, timeout=15,
                       creationflags=CREATE_NO_WINDOW)
    except Exception:
        pass
    time.sleep(1)

    # 2) 桌面快捷方式
    for desk in (
        os.path.join(os.environ.get("USERPROFILE", ""), "Desktop"),
        os.path.join(os.environ.get("USERPROFILE", ""), "OneDrive", "Desktop"),
    ):
        lnk = os.path.join(desk, "%s.lnk" % APP_NAME)
        try:
            if os.path.exists(lnk):
                os.remove(lnk)
        except Exception:
            pass

    # 3) 开始菜单
    try:
        sm = os.path.join(os.environ.get("APPDATA", ""),
                          "Microsoft", "Windows", "Start Menu", "Programs",
                          APP_NAME)
        if os.path.isdir(sm):
            shutil.rmtree(sm, ignore_errors=True)
    except Exception:
        pass

    # 4) 注册表
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN, 0,
                           winreg.KEY_SET_VALUE)
        try:
            winreg.DeleteValue(k, APP_NAME)
        except FileNotFoundError:
            pass
        winreg.CloseKey(k)
    except Exception:
        pass
    try:
        import winreg
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, REG_UNINST)
    except Exception:
        pass

    # 5) 防火墙
    if is_admin():
        for name in ("stxdesk", "stxdesk-TCP-8443", "stxdesk-UDP-8443"):
            try:
                subprocess.run(
                    ["netsh", "advfirewall", "firewall", "delete", "rule",
                     "name=%s" % name],
                    capture_output=True, timeout=20,
                    creationflags=CREATE_NO_WINDOW)
            except Exception:
                pass

    # 6) 删文件（保留 data/）
    me = os.path.abspath(sys.executable) if getattr(sys, "frozen", False) else ""
    for n in os.listdir(base):
        p = os.path.join(base, n)
        if os.path.abspath(p) == me:
            continue
        if n == "data":
            continue          # ★ 保留用户配置
        try:
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.remove(p)
        except Exception:
            pass

    messagebox.showinfo(
        "卸载完成",
        "程序已卸载。\n\n配置目录保留在：\n%s\\data\n\n"
        "其中含设备号与访问码。彻底清除请手动删除该目录。" % base)

    r.destroy()

    # 7) 延迟删除自身（进程退出后才能删）
    if me:
        try:
            subprocess.Popen(
                'cmd /c ping 127.0.0.1 -n 3 >nul & del /f /q "%s"' % me,
                shell=True, creationflags=CREATE_NO_WINDOW)
        except Exception:
            pass


# ==================================================================== 入口
def main():
    # ---- 最早期就写日志（windowed exe 没有 stdout，崩溃无从排查）
    boot_log = os.path.join(tempfile.gettempdir(), "stxdesk-setup.log")
    try:
        with open(boot_log, "w", encoding="utf-8") as f:
            f.write("boot  %s\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
            f.write("argv: %r\n" % (sys.argv,))
            f.write("frozen=%s\n" % getattr(sys, "frozen", False))
            f.write("_MEIPASS=%s\n" % getattr(sys, "_MEIPASS", None))
            f.write("exe=%s\n" % sys.executable)
            f.write("cwd=%s\n" % os.getcwd())
    except Exception:
        pass

    def L(msg):
        try:
            with open(boot_log, "a", encoding="utf-8") as f:
                f.write("%s\n" % msg)
        except Exception:
            pass

    # 静默安装模式（自动化部署用）
    # ★ 参数既支持命令行也支持环境变量 —— 某些自动化环境把
    #   argv 传丢了，环境变量更稳。
    silent = ("--silent" in sys.argv) or \
             (os.environ.get("STXDESK_SILENT") == "1")
    target_arg = os.environ.get("STXDESK_DIR", "")
    for i, a in enumerate(sys.argv):
        if a == "--dir" and i + 1 < len(sys.argv):
            target_arg = sys.argv[i + 1]
        elif a.startswith("--dir="):
            target_arg = a.split("=", 1)[1].strip('"')

    L("silent=%s target_arg=%r" % (silent, target_arg))

    if "--uninstall" in sys.argv:
        L("mode=uninstall")
        run_uninstall()
        return 0

    try:
        payload = find_payload()
    except Exception as e:
        L("find_payload EXCEPTION: %s" % e)
        payload = None
    L("payload=%r exists=%s"
      % (payload, os.path.exists(payload) if payload else False))

    if silent:
        if payload is None:
            L("FAIL: payload not found, abort")
            return 1
        target = target_arg or default_dir()
        L("installing to %r" % target)
        ok = _silent_install(payload, target)
        L("silent result: %s" % ok)
        return 0 if ok else 1

    L("mode=gui")
    try:
        app = Installer(payload)
        app.run()
    except Exception as e:
        import traceback
        L("GUI EXCEPTION: %s\n%s" % (e, traceback.format_exc()[:1200]))
        raise
    L("gui closed")
    return 0


def _file_sha256(path: str) -> str:
    """算文件 SHA256（分块读，避免 12 MB 一次进内存）。"""
    import hashlib
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return ""


def _payload_exe_hash(payload: str, member: str = "") -> str:
    """从 payload.zip 里读出指定成员的 SHA256。

    为什么要从包里读而不是读源目录
    ------------------------------
    安装器是独立分发的（171 MB 单文件），运行时只有 payload.zip。
    源目录 `server-python/dist/` 在用户机器上不存在。
    """
    import hashlib
    import zipfile

    member = member or APP_EXE
    try:
        with zipfile.ZipFile(payload) as z:
            if member not in z.namelist():
                return ""
            h = hashlib.sha256()
            with z.open(member) as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
            return h.hexdigest()
    except Exception:
        return ""


def _silent_install(payload: str, target: str) -> bool:
    """无界面安装（返回是否成功）。

    ★ windowed exe 下没有 stdout，失败必须写日志文件，否则
      用户只看到"双击没反应"，完全没法排查。
    """
    log_path = os.path.join(tempfile.gettempdir(), "stxdesk-setup.log")
    lines: list[str] = []

    def L(msg):
        lines.append("%s  %s" % (time.strftime("%H:%M:%S"), msg))
        try:
            with open(log_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
        except Exception:
            pass

    L("silent install start")
    L("payload=%s (exists=%s)" % (payload, os.path.exists(payload)))
    L("target=%s" % target)
    L("frozen=%s _MEIPASS=%s"
      % (getattr(sys, "frozen", False), getattr(sys, "_MEIPASS", None)))

    try:
        if not payload or not os.path.exists(payload):
            L("FAIL: payload missing")
            return False

        # ---- 先杀主程序（交互路径已有，静默路径之前漏了）
        #
        # 实测：主程序运行中重装时，_internal/ 下 162 个 .pyd/.dll
        # 会因文件锁报 Errno 13 Permission denied，
        # 只有 3011/3173 解压成功。
        #
        # ★ 更麻烦的情况：v0.1.5 起 exe manifest 是
        #   requireAdministrator。如果它以管理员权限运行，
        #   而安装器是普通权限 → taskkill 直接 Access denied，
        #   静默失败，文件照样锁着。
        #
        # 所以这里要：
        #   1) 试 taskkill，检查返回码
        #   2) 失败则用 wmic 再试一次（不同 API，有时能过）
        #   3) 还失败 → 明确报错让用户手动关，不要静默跳过
        #
        # ★ 踩过的坑：这里原来写 `if _is_win():`，但安装器模块里
        #   从来没有定义过 `_is_win`（那是 diagnostics.py 的函数）。
        #   结果整个 kill 块被 `except` 吞掉，日志只留一行
        #   "kill block fail: name '_is_win' is not defined"，
        #   主程序没被杀 → 162 个 .pyd 全是 Permission denied。
        #   现在直接用 sys.platform 判断，不依赖外部函数。
        try:
            if sys.platform == "win32":
                stopped = False
                for cmd in (
                    ["taskkill", "/F", "/IM", APP_EXE],
                    ["wmic", "process", "where",
                     "name='%s'" % APP_EXE, "call", "terminate"],
                ):
                    try:
                        r = subprocess.run(
                            cmd, capture_output=True, timeout=20,
                            creationflags=CREATE_NO_WINDOW)
                        out = ((r.stdout or b"") +
                               (r.stderr or b"")).decode("gbk", "replace")
                        L("kill via %s: rc=%d %s"
                          % (cmd[0], r.returncode, out.strip()[:120]))
                        if r.returncode == 0:
                            stopped = True
                            break
                    except Exception as e:
                        L("kill via %s except: %s" % (cmd[0], e))

                if stopped:
                    time.sleep(2.0)      # 等文件句柄释放
                    L("kill done")
                else:
                    # 检查进程是否真的还在
                    still = False
                    try:
                        r = subprocess.run(
                            ["tasklist", "/FI", "IMAGENAME eq " + APP_EXE],
                            capture_output=True, timeout=15,
                            creationflags=CREATE_NO_WINDOW)
                        txt = (r.stdout or b"").decode("gbk", "replace")
                        still = APP_EXE.lower() in txt.lower()
                    except Exception:
                        pass
                    if still:
                        L("RESULT: FAIL 无法结束正在运行的 %s" % APP_EXE)
                        L("  请手动结束该进程（任务管理器）后重试")
                        return False
                    L("no running process found, continue")
        except Exception as e:
            import traceback
            L("kill block fail: %s" % e)
            L(traceback.format_exc()[:400])

        os.makedirs(target, exist_ok=True)

        # 备份设备号
        bak = None
        cfg = os.path.join(target, "data", "config.json")
        if os.path.exists(cfg):
            bak = os.path.join(tempfile.gettempdir(), "stxdesk-cfg-bak.json")
            shutil.copy2(cfg, bak)
            L("backed up config.json")

        # 解压
        #
        # ★ 先删旧文件再解压
        # ------------------
        # zipfile.extract 的行为是"写入覆盖"，但 Windows 上
        # 如果目标带只读属性，写入会 PermissionError。
        # 显式删掉能规避（权限不足时照样抛，但会进 fail 列表被报出来）。
        #
        # ★ 统计失败数并影响结果
        # ---------------------
        # 早期只 `L("extract fail ...")` 记一笔，最后仍返回 OK。
        # 实测主程序运行中重装时 162 个 .pyd 失败，但 RESULT 还是 OK，
        # 用户装完起不来却以为装好了。
        import zipfile
        n = 0
        fails = []
        total = max(1, len(zipfile.ZipFile(payload).namelist()))
        with zipfile.ZipFile(payload) as z:
            names = z.namelist()
            total = max(1, len(names))
            for i, nm in enumerate(names):
                if nm == "data/config.json" or nm.startswith("data/logs/"):
                    continue
                try:
                    dest = os.path.join(target, nm.replace("/", os.sep))
                    if os.path.isfile(dest):
                        try:
                            os.chmod(dest, 0o666)
                            os.remove(dest)
                        except Exception:
                            pass
                    z.extract(nm, target)
                    n += 1
                except Exception as e:
                    fails.append(nm)
                    L("extract fail %s: %s" % (nm, e))
                if i % 200 == 0:
                    L("  ... %d/%d" % (i, total))
        L("extracted %d/%d entries (fail %d)"
          % (n, total, len(fails)))

        # 关键文件缺失 → 整体失败
        if not os.path.exists(os.path.join(target, APP_EXE)):
            L("RESULT: FAIL main exe missing after extract")
            return False
        if len(fails) > 20:
            L("RESULT: FAIL too many extract failures (%d)" % len(fails))
            return False
        if fails:
            L("WARN: %d files failed, listing first 10: %s"
              % (len(fails), fails[:10]))

        # 恢复设备号
        if bak and os.path.exists(bak):
            os.makedirs(os.path.join(target, "data"), exist_ok=True)
            shutil.copy2(bak, cfg)
            os.remove(bak)
            L("restored config.json")

        # 注册表
        try:
            import winreg
            k = winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_UNINST)
            exe = os.path.join(target, APP_EXE)
            winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ,
                              "%s 远程控制" % APP_NAME)
            winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, APP_VER)
            winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, target)
            winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ, exe)
            winreg.SetValueEx(k, "UninstallString", 0, winreg.REG_SZ,
                              '"%s --uninstall"' % os.path.join(
                                  target, "Uninstall.exe"))
            winreg.CloseKey(k)
            L("registry ok")
        except Exception as e:
            L("registry fail: %s" % e)

        # ---- 补齐交互模式做的事
        #
        # 早期 _silent_install 只做解压 + 注册表，漏了卸载器 /
        # 快捷方式 / 版本校验 —— 用户装完发现"没有卸载程序"。
        # 两条安装路径行为必须一致。

        # 1) 卸载器 = 复制安装器自身
        try:
            me = (sys.executable
                  if getattr(sys, "frozen", False) else None)
            unins = os.path.join(target, "unstxdesk.exe")
            if me and os.path.exists(me):
                shutil.copy2(me, unins)
                L("uninstaller: unstxdesk.exe (%s)"
                  % os.path.exists(unins))
            else:
                L("uninstaller: skipped (not frozen)")
        except Exception as e:
            L("uninstaller fail: %s" % e)

        # 2) 桌面快捷方式
        try:
            desk = os.path.join(os.environ.get("USERPROFILE", ""),
                                "Desktop")
            exe = os.path.join(target, APP_EXE)
            if desk and os.path.isdir(desk):
                lnk = os.path.join(desk, APP_NAME + ".lnk")
                ps_script = (
                    "$ws = New-Object -ComObject WScript.Shell; "
                    "$sc = $ws.CreateShortcut('" + lnk + "'); "
                    "$sc.TargetPath = '" + exe + "'; "
                    "$sc.WorkingDirectory = '" + target + "'; "
                    "$sc.Save()")
                subprocess.run(
                    ["powershell", "-NoProfile",
                     "-ExecutionPolicy", "Bypass",
                     "-Command", ps_script],
                    capture_output=True, timeout=30,
                    creationflags=CREATE_NO_WINDOW)
                L("shortcut: %s" % os.path.exists(lnk))
        except Exception as e:
            L("shortcut fail: %s" % e)

        # 3) 校验：落盘 exe 的哈希必须等于 payload 里的
        #
        # 不能启动 exe 探测版本 —— v0.1.5 起 manifest 要管理员，
        # 安装器没有提权，subprocess 会被系统拒绝。
        # 哈希比对直接验证「文件真的被覆盖了」，不需要权限。
        try:
            got = _file_sha256(os.path.join(target, APP_EXE))
            want = _payload_exe_hash(payload)
            L("exe hash: %s (expect %s)"
              % (got[:16] or "(empty)", want[:16] or "(unknown)"))
            if want and got != want:
                L("RESULT: HASH MISMATCH %s != %s"
                  % (got[:16], want[:16]))
                return False
            if not want:
                L("WARN: payload exe hash unreadable, skipped")
        except Exception as e:
            L("verify fail: %s" % e)

        ok = os.path.exists(os.path.join(target, APP_EXE))
        L("RESULT: %s" % ("OK" if ok else "main exe missing"))
        return ok
    except Exception as e:
        import traceback
        L("EXCEPTION: %s" % e)
        L(traceback.format_exc()[:800])
        return False


if __name__ == "__main__":
    sys.exit(main() or 0)
