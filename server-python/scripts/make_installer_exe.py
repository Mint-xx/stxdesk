# -*- coding: utf-8 -*-
"""把 tkinter 安装器打包成单个 EXE（内嵌 payload.zip）。

思路（参照 g/syrc_setup.py 的做法）
====================================
    payload.zip（onedir 全部文件，已排除 data/config.json）
        ↓ PyInstaller datas 打包进 exe
    stxdesk-Setup.exe
        ↓ 运行时 sys._MEIPASS/payload.zip
    tkinter 界面 → 解压到目标目录 → 写注册表/快捷方式 → 完成

为什么内嵌而不是外置
--------------------
外置要求用户解压后保持两个文件在同一目录，一旦只拿走 exe 就废了。
内嵌后是真正的单文件，用户下载一个 exe 双击即可。

体积代价
--------
payload.zip 约 163 MB，装进 exe 后因二次压缩能力有限，
最终 exe 约 165~170 MB。这是 onedir 方案的固有成本
（onefile 每启动解压 8~15 秒且丢配置，不可接受）。

用法
====
    python scripts/make_installer_exe.py
    python scripts/make_installer_exe.py --no-payload   # 只测界面
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent      # server-python/
ROOT = BASE.parent                                  # stxdesk/
DIST = BASE / "dist"
HOST_DIR = DIST / "stxdesk-host"
INST_DIR = BASE / "installer"
OUT = ROOT / "dist-release"
WORK = BASE / "build_setup"

APP_EXE = "stxdesk-host.exe"
SETUP_NAME = "stxdesk-Setup"
# 调试开关：True 时带黑框，能看到真实报错
DEBUG_CONSOLE = os.environ.get("STXDESK_SETUP_CONSOLE") == "1"

VERSION = "0.1.0"
try:
    sys.path.insert(0, str(BASE))
    from config import VERSION as _V
    VERSION = _V
except Exception:
    pass


def log(m):
    print("[setup-build] %s" % m)


def warn(m):
    print("[setup-build] ⚠ %s" % m)


# ---------------------------------------------------------------- payload
def build_payload() -> Path | None:
    """打 payload.zip（排除运行时会污染的文件）。"""
    if not (HOST_DIR / APP_EXE).exists():
        warn("未找到 %s，先跑 PyInstaller build.spec" % (HOST_DIR / APP_EXE))
        return None

    OUT.mkdir(parents=True, exist_ok=True)
    zp = OUT / "payload.zip"

    EXCLUDE_PREFIX = ("data/config.json", "data/logs/", "__pycache__/")
    EXCLUDE_SUFFIX = (".pyc", ".pyo", ".log")

    log("打包 payload.zip …")
    t0 = time.time()
    count = skipped = 0
    raw = 0
    with zipfile_write(zp) as z:
        for f in HOST_DIR.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(HOST_DIR).as_posix()
            if rel.startswith(EXCLUDE_PREFIX) or rel.endswith(EXCLUDE_SUFFIX):
                skipped += 1
                continue
            z.write(f, rel)
            count += 1
            raw += f.stat().st_size

        # 补默认布局（用户首次启动会 seed 到 data/assets/）
        layout = BASE / "assets" / "layout.json"
        if layout.exists() and "data/assets/layout.json" not in z.namelist():
            z.write(layout, "data/assets/layout.json")

    log("  %d 文件 %.1f MB -> %.1f MB (%.0fs, 跳过 %d)"
        % (count, raw / 1024 / 1024, zp.stat().st_size / 1024 / 1024,
           time.time() - t0, skipped))
    return zp


class zipfile_write:
    """with 包装（避免顶层 import zipfile 与语法噪音）。"""

    def __init__(self, path):
        self.path = path

    def __enter__(self):
        import zipfile
        self.z = zipfile.ZipFile(self.path, "w", zipfile.ZIP_DEFLATED,
                                 compresslevel=6)
        return self.z

    def __exit__(self, *a):
        self.z.close()


# ---------------------------------------------------------------- spec
SPEC = '''# -*- mode: python ; coding: utf-8 -*-
# 由 make_installer_exe.py 生成，请勿手改

a = Analysis(
    [r'{setup_py}'],
    pathex=[],
    binaries=[],
    datas=[(r'{payload}', '.')],
    hiddenimports=['tkinter', 'tkinter.ttk', 'tkinter.filedialog',
                   'tkinter.messagebox',
                   # ctypes 必须显式声明。
                   #
                   # 不写这两行时，打包出来的 exe 双击报
                   #     [PYI-xxxx:ERROR] Could not create temporary directory!
                   # 极具误导性 —— 看起来像临时目录权限问题，
                   # 实际是模块加载阶段就崩了（bootloader 掩盖了真实错误）。
                   #
                   # 用 --console 版才能看到真因：
                   #     ModuleNotFoundError: No module named 'ctypes'
                   #
                   # stxdesk_setup.py 里 is_admin() 用了
                   # ctypes.windll.shell32.IsUserAnAdmin，但 PyInstaller
                   # 的静态分析在这种「模块级只有常量赋值 + 函数里用」
                   # 的结构下会漏掉。
                   'ctypes', 'ctypes.wintypes',
                   # shutil / subprocess 的部分子模块也常漏
                   'shutil', 'zipfile', 'winreg'],
    hookspath=[],
    hooksconfig={{}},
    runtime_hooks=[],
    excludes=['numpy', 'cv2', 'matplotlib', 'pandas', 'scipy',
              'PyQt5', 'av', 'aiortc', 'aioice', 'aiohttp',
              'PIL', 'mss', 'cryptography'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='{name}',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[r'{icon}'],
)
'''


def tmp_dir() -> str:
    """PyInstaller 运行时解包的临时目录。

    ★ 为什么必须显式指定
    ====================
    默认用 %TEMP%（C:/Users/xxx/AppData/Local/Temp）。
    实测在这台机器上 PyInstaller **创建该子目录会失败**：

        [PYI-3368:ERROR] Could not create temporary directory!

    表现为：双击安装器毫无反应、连日志都不生成、进程秒退。
    这和我们之前遇到的 %LOCALAPPDATA% 写不进去是同一类问题
    （系统层面的目录创建被拦，具体机制未查明）。

    改到用户目录下自建的一个固定目录，一定可写。
    这个目录只放单文件 exe 的引导代码（几 MB），
    payload.zip 是运行时再解到**安装目标目录**的，不占这里。

    同时为了避免上次崩溃残留导致文件被占用，每次启动前
    不清理（PyInstaller 会建自己的子目录），只保证父目录存在。
    """
    # ★ D 盘优先
    #
    # 这台机器上 %LOCALAPPDATA% 下建子目录会失败：
    #   [PYI-xxxx:ERROR] Could not create temporary directory!
    # 表现为双击安装器完全无反应、连日志都不生成、进程秒退。
    # 把一定能写的 D 盘放最前，用户目录兜底。
    candidates = [
        r"D:\stxdesk-setup-tmp",
        r"D:\Temp\stxdesk-setup",
        os.path.join(os.path.expanduser("~"), ".stxdesk-setup-tmp"),
    ]
    la = os.environ.get("LOCALAPPDATA")
    if la:
        candidates.append(os.path.join(la, "stxdesk-setup-tmp"))

    for p in candidates:
        try:
            os.makedirs(p, exist_ok=True)
            probe = os.path.join(p, ".w")
            with open(probe, "w") as f:
                f.write("x")
            os.remove(probe)
            return p
        except Exception:
            continue
    return ""


def find_icon() -> str:
    for p in (BASE / "assets" / "icon.ico",
              BASE / "icon.ico",
              BASE / "assets" / "app.ico"):
        if p.exists():
            return str(p)
    return ""


# ---------------------------------------------------------------- build
def build_exe(payload: Path | None) -> Path | None:
    """用命令行参数构建（不用 spec 模板，见文件头说明）。"""
    setup_py = INST_DIR / "stxdesk_setup.py"
    if not setup_py.exists():
        warn("找不到 %s" % setup_py)
        return None

    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)

    if payload is None:
        warn("--no-payload：界面能起来但无法真装")
        payload = OUT / "payload.zip"
        if not payload.exists():
            import zipfile
            with zipfile.ZipFile(payload, "w") as z:
                z.writestr("README.txt", "placeholder")

    dist = WORK / "dist"
    work = WORK / "work"

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onefile",                    # 单文件
        "--console" if DEBUG_CONSOLE else "--windowed",
        "--noconfirm",
        "--log-level", "ERROR",
        "--name", SETUP_NAME,
        "--distpath", str(dist),
        "--workpath", str(work),
        "--specpath", str(WORK),

        # ---- 数据：payload.zip
        "--add-data", "%s%s." % (payload, os.pathsep),

        # ---- 关键 hidden-import
        #
        # ctypes 必须显式声明。不写时打包出来的 exe 双击报
        #   [PYI-xxxx:ERROR] Could not create temporary directory!
        # 极具误导性 —— 看着像临时目录权限问题，其实是模块加载
        # 阶段就崩了（bootloader 掩盖了真实错误）。
        # 用 --console 才看得到真因：
        #   ModuleNotFoundError: No module named 'ctypes'
        "--hidden-import", "ctypes",
        "--hidden-import", "ctypes.wintypes",
        "--hidden-import", "tkinter",
        "--hidden-import", "tkinter.ttk",
        "--hidden-import", "tkinter.filedialog",
        "--hidden-import", "tkinter.messagebox",
        "--hidden-import", "shutil",
        "--hidden-import", "zipfile",
        "--hidden-import", "winreg",

        # ---- 排除重型依赖（安装器不需要远控栈）
        "--exclude-module", "numpy",
        "--exclude-module", "cv2",
        "--exclude-module", "matplotlib",
        "--exclude-module", "pandas",
        "--exclude-module", "scipy",
        "--exclude-module", "PyQt5",
        "--exclude-module", "av",
        "--exclude-module", "aiortc",
        "--exclude-module", "aioice",
        "--exclude-module", "aiohttp",
        "--exclude-module", "PIL",
        "--exclude-module", "mss",
        "--exclude-module", "cryptography",
    ]

    icon = find_icon()
    if icon:
        cmd += ["--icon", icon]

    cmd.append(str(setup_py))

    log("PyInstaller 打包（命令行模式，约 40~90 秒）…")
    t0 = time.time()
    r = subprocess.run(cmd, cwd=str(WORK), capture_output=True)
    text = (r.stdout or b"").decode("utf-8", "replace") + \
           (r.stderr or b"").decode("utf-8", "replace")

    if r.returncode != 0:
        warn("打包失败：")
        print(text[-2500:])
        return None

    exe = dist / ("%s.exe" % SETUP_NAME)
    if not exe.exists():
        warn("找不到产物 %s" % exe)
        print(text[-1500:])
        return None

    OUT.mkdir(parents=True, exist_ok=True)
    dst = OUT / ("%s.exe" % SETUP_NAME)
    shutil.copy2(exe, dst)
    log("  %s  %.1f MB  (%.0fs)"
        % (dst.name, dst.stat().st_size / 1024 / 1024, time.time() - t0))
    return dst


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="构建 stxdesk 单文件安装器")
    ap.add_argument("--no-payload", action="store_true",
                    help="用占位 payload，只验证界面能起来")
    ap.add_argument("--reuse-payload", action="store_true",
                    help="复用已有的 payload.zip（省 80 秒）")
    args = ap.parse_args()

    log("stxdesk v%s 安装器构建" % VERSION)

    payload = None
    if args.no_payload:
        payload = None
    elif args.reuse_payload and (OUT / "payload.zip").exists():
        payload = OUT / "payload.zip"
        log("复用 payload.zip (%.1f MB)"
            % (payload.stat().st_size / 1024 / 1024))
    else:
        payload = build_payload()

    exe = build_exe(payload)
    if exe is None:
        return 1

    log("")
    log("=" * 62)
    log(" 产物：%s" % exe)
    log(" 大小：%.1f MB" % (exe.stat().st_size / 1024 / 1024))
    log("=" * 62)
    log("")
    log("验证方式：")
    log("  1) 双击 exe，看界面能否正常显示")
    log("  2) 装到测试目录，确认 data\\config.json 的设备号被保留")
    log("  3) 安装目录下 Uninstall.exe --uninstall 验证卸载")
    log("  4) stxdesk-Setup.exe --silent --dir <路径> 验证静默安装")
    return 0


if __name__ == "__main__":
    sys.exit(main())
