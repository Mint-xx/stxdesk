# stxdesk 被控端 · PyInstaller 打包配置
#
# 用法（在 server-python 目录）：
#   pyinstaller build.spec --noconfirm --clean
#
# ★★ 关键点 ①：input_engine / input_worker 必须进 hiddenimports
#    app.py / input/dispatcher.py 里是用 `import input.input_engine` 动态导入
#    的，PyInstaller 的静态分析看不见包路径。漏了不会报错，只是打包后按键
#    全部静默失效 —— 这是交接文档里的头号坑。
#
# ★★ 关键点 ②：--runtime-tmpdir
#    PyInstaller onefile 默认解到 %TEMP% 下带随机名的目录，被某些安全策略
#    拦掉后程序起不来（托盘图标消失、双击无反应）。固定到固定的用户目录，
#    问题消失。
#
# ★★ 关键点 ③：aiohttp / aiortc 的 C 扩展
#    aiortc 间接依赖 av、pylsqpack、cryptography，必须 collect_all。
#    PyQt5 需要 collect_all("PyQt5")，否则 Qt platform plugin 找不到。
#
# ★★ 关键点 ④：不要 UPX
#    UPX 会把 av/cryptography 的 DLL 压坏，运行时报 "DLL load failed"。

# -*- mode: python ; coding: utf-8 -*-
import os
import sys

from PyInstaller.utils.hooks import collect_all, collect_data_files, \
    collect_submodules

block_cipher = None

# ------------------------------------------------------------------ 图标
ICON = "assets/icon.ico"
if not os.path.exists(ICON):
    ICON = None
    print("[build.spec] 警告：assets/icon.ico 不存在，先用 scripts/make_icons.py 生成")

# ------------------------------------------------------------------ hiddenimports
hiddenimports = [
    # ---- 动态导入的输入层（缺一即静默失效）----
    "input_engine",
    "input_worker",
    "input.input_engine",
    "input.input_worker",
    "input.dispatcher",
    # ---- 项目内模块 ----
    "config",
    "dcproto",
    "layout",
    "connect_info",
    "connect_mode",
    "qr_render",
    "power",
    "privacy",
    "clipboard_sync",
    "filetransfer",
    "wol",
    "audio",
    "diagnostics",
    "update_dialog",
    "updater",
    "ui_main",
    "window_lifecycle",
    "encoder",
    "qos",
    "terminal",
    "signaling",
    "signaling.protocol",
    "signaling.room",
    "signaling.server",
    "signaling.host_client",
    "webrtc",
    "webrtc.h264_patch",
    "webrtc.peer",
    "webrtc.manager",
    "webrtc.qos_pipeline",
    "webrtc_server",
    "capture",
    "capture.screen",
    "capture.screen_track",
    "capture.displays",
    # ---- 第三方运行时依赖 ----
    "aiohttp",
    "aiohttp.web",
    "aiortc",
    "aioice",
    "av",
    "mss",
    "numpy",
    "PIL",
    "PIL._imaging",
    "pyperclip",
    "pyautogui",
    "psutil",
    "cryptography",
    "pyee",
    "websockets",
    "qrcode",
    "qrcode.image.pil",
    # ---- PyQt5 ----
    "PyQt5",
    "PyQt5.QtCore",
    "PyQt5.QtGui",
    "PyQt5.QtWidgets",
    "PyQt5.QtNetwork",
    "PyQt5.sip",
]

hiddenimports += collect_submodules("aiortc")
hiddenimports += collect_submodules("aioice")
hiddenimports += collect_submodules("aiohttp")
hiddenimports += collect_submodules("qrcode")

# ------------------------------------------------------------------ datas
datas = [
    ("assets", "assets"),
    ("requirements.txt", "."),
    ("config.json.example", "."),
]

binaries = []

# collect_all 会把 DLL / .so / 数据文件一并带上
for pkg in ("av", "cryptography", "aiortc", "aioice", "mss", "numpy",
            "PIL", "qrcode"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
        print("[build.spec] collect_all(%s) ok" % pkg)
    except Exception as e:
        print("[build.spec] collect_all(%s) skipped: %s" % (pkg, e))

# ------------------------------------------------------------------ PyQt5
# PyQt5 的 platform plugin（qwindows.dll）必须显式带上，否则 exe 启动报
# "This application failed to start because no Qt platform plugin could be
# initialized" —— 这是 PyQt + PyInstaller 最常见的失败。
qt_datas = []
try:
    import PyQt5  # noqa: F401
    from PyInstaller.utils.hooks import get_package_paths
    pkg_base, pkg_dir = get_package_paths("PyQt5")
    plugins = os.path.join(pkg_dir, "Qt5", "plugins")
    if os.path.isdir(plugins):
        for sub in ("platforms", "imageformats", "styles", "iconengines"):
            src = os.path.join(plugins, sub)
            if os.path.isdir(src):
                qt_datas.append((src, os.path.join("PyQt5", "Qt5", "plugins", sub)))
        print("[build.spec] Qt plugins bundled: %s" % len(qt_datas))
    qt_datas += collect_data_files("PyQt5", includes=["Qt5/bin/*.dll"])
except Exception as e:
    print("[build.spec] PyQt5 collect skipped: %s" % e)

datas += qt_datas

# ------------------------------------------------------------------ Windows
if sys.platform == "win32":
    hiddenimports += ["win32api", "win32con", "win32gui", "win32clipboard",
                      "win32process", "pythoncom", "pywintypes"]

# ------------------------------------------------------------------ Analysis
a = Analysis(
    ["app.py"],
    pathex=[os.path.abspath("."), os.path.abspath("input")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "matplotlib", "scipy", "pandas", "pytest",
        "IPython", "notebook", "jupyter",
        # ★ numba / llvmlite：aiortc 的 `numpy >=1.19 ; extra=='dev'` 会被
        #   PyInstaller 的 hook 顺带拉进来（几百 MB + tbb12.dll 缺失告警）。
        #   远控不需要 JIT，直接排除。
        "numba", "llvmlite", "cupy", "pycuda",
        # ★ 测试/文档类
        "test", "tests", "unittest", "doctest", "pydoc",
        # ★ PyQt5 里用不到的模块（QtWebEngine 有 200MB+）
        "PyQt5.QtWebEngineWidgets", "PyQt5.QtWebEngineCore",
        "PyQt5.QtQml", "PyQt5.QtQuick", "PyQt5.QtMultimedia",
        "PyQt5.QtBluetooth", "PyQt5.QtNfc", "PyQt5.QtPositioning",
        "PyQt5.QtSerialPort", "PyQt5.QtSql", "PyQt5.QtTest",
        "PyQt5.QtXmlPatterns", "PyQt5.QtDesigner", "PyQt5.QtHelp",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

# ==================================================================
# ★ 为什么用 onedir 而不是 onefile
#
# onefile 的代价（实测）：
#   · 162MB 的包每次启动都要解压到 %TEMP%\_MEIxxxx，冷启动 8~15 秒
#   · 杀软要扫两遍（压缩包 + 解出来的 exe），容易误报
#   · 解包目录在进程退出时被删 → 任何写 `__file__` 同级目录的逻辑失效
#     （config.json / 日志 / 用户布局全丢，设备号每次重生成）
#   · 崩溃时看不到任何输出
#
# onedir 的代价：
#   · 是一个文件夹而不是单文件，需要安装器（setup.iss 已就绪）
#   · 换来的是：启动 <1 秒、文件可写、崩溃有日志、杀软友好
#
# 商业远控软件（ToDesk / 向日葵）都是 onedir + 安装器，没有用 onefile 的。
# ==================================================================

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="stxdesk-host",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=ICON,
    # ★ 要求管理员权限（用户明确要求「程序默认以管理员权限打开」）
    #
    # 为什么最终又加回来：
    #   键鼠注入（SendInput）在普通权限下会被 UIPI 拦截，
    #   防火墙规则写不进去，黑屏防窥的 SC_MONITORPOWER 也会被挡。
    #   这些是远控的核心能力，没有管理员就等于残废。
    #
    # ⚠️ 代价（必须同时处理，否则会重演 v0.1.7 的 162 文件解压失败）：
    #   · 安装器必须也提权，否则它杀不掉管理员权限的主程序，
    #     _internal 下的 .pyd 会因文件锁解压失败
    #   · 更新程序必须能处理管理员进程的退出
    uac_admin=True,
)

# ★ onedir 的关键：zipfiles（含 base_library.zip）必须交给 COLLECT。
#   漏了它的表现是：exe 启动即退，stderr 打印
#   "Python path configuration: ... base_library.zip" 且 __file__ 拿不到，
#   整个 Python 运行时起不来。
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,          # ← base_library.zip 在这里
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="stxdesk-host",
)
