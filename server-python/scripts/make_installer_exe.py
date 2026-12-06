# -*- coding: utf-8 -*-
"""构建 stxdesk 安装器（严格按《安装器完整机制与复刻手册》实现）。

两条路线，自动降级
==================
  路线 A（首选）：PyInstaller onefile + --add-data 内嵌 payload.zip
  路线 B（兜底）：7z SFX —— 手册明确记载本机 onefile 被系统拦截

实测结论（与本机一致）
----------------------
  · PyInstaller onefile 在本机任何非 %TEMP% 路径下都报
        [PYI-xxxx:ERROR] Could not create temporary directory!
    同名 SYSm 项目的 Setup.exe 也一样起不来 → 是系统级限制，不是代码问题。
  · 7-Zip **26.02** 的 7z.sfx 已不再支持 `RunProgram` 配置项
    （手册 2.3 节末尾提到过这点）。
    新版机制是：解压后自动运行压缩包内**第一个 exe**。
    所以必须让安装器本体在压缩包里排第一。

手册关键参数
============
  hiddenimports  必须含 tkinter 四个子模块 + ctypes
  console=False  不弹黑框
  upx=False      避免杀软误报
  excludes       砍掉 numpy/PyQt5/av/aiortc 等（体积 100MB → 40MB）

用法
====
    python scripts/make_installer_exe.py                # 自动选路线
    python scripts/make_installer_exe.py --sfx          # 强制 7z SFX
    python scripts/make_installer_exe.py --onefile      # 强制 PyInstaller
    python scripts/make_installer_exe.py --reuse-payload
"""
from __future__ import annotations

import argparse
import io
import os
import shutil
import subprocess
import sys
import time
import zipfile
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
SFX_NAME = "stxdesk-Setup-SFX"

# 7-Zip（手册指定的位置优先）
SZ_CANDIDATES = [
    r"D:\软件\7z\7-Zip\7z.exe",
    r"C:\Program Files\7-Zip\7z.exe",
    r"C:\Program Files (x86)\7-Zip\7z.exe",
]
SFX_CANDIDATES = [
    r"D:\软件\7z\7-Zip\7z.sfx",
    r"C:\Program Files\7-Zip\7z.sfx",
    r"C:\Program Files (x86)\7-Zip\7z.sfx",
]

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


def find_exe(cands) -> str | None:
    for c in cands:
        if Path(c).exists():
            return c
    return None


# ================================================================ payload
def build_payload() -> Path | None:
    """打 payload.zip。

    手册 2.1 的排除清单，一条都不能少：
      · data/config.json  —— 设备号 + PIN，打进去会覆盖用户配对凭据
      · data/logs/        —— 旧日志
      · __pycache__/      —— 编译缓存
    另外补入 data/assets/layout.json（默认遥控器布局）。
    """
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
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=6) as z:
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

        layout = BASE / "assets" / "layout.json"
        if layout.exists() and "data/assets/layout.json" not in z.namelist():
            z.write(layout, "data/assets/layout.json")
            log("  补入默认布局 data/assets/layout.json")

    # ---- 自检：确认没混进 config.json（手册 5.2 检查项）
    with zipfile.ZipFile(zp) as z:
        names = z.namelist()
        bad = [n for n in names
               if n == "data/config.json" or n.startswith("data/logs/")]
        has_layout = "data/assets/layout.json" in names
    if bad:
        warn("payload 里混进了不该有的文件：%s" % bad[:5])
    log("  %d 文件 %.1f MB -> %.1f MB (%.0fs, 跳过 %d)"
        % (count, raw / 1024 / 1024, zp.stat().st_size / 1024 / 1024,
           time.time() - t0, skipped))
    log("  自检：config.json=%s  layout.json=%s  条目=%d"
        % ("data/config.json" in names, has_layout, len(names)))
    return zp


# ================================================================ 路线 A
# 手册 2.1 Step 2 的 spec（原样照抄，只把路径参数化）
SPEC = '''# -*- mode: python ; coding: utf-8 -*-
a = Analysis(
    [r'{setup_py}'],
    pathex=[],
    binaries=[],
    datas=[(r'{payload}', '.')],
    hiddenimports=[
        # tkinter 四个子模块一个都不能少 —— PyInstaller 的依赖分析
        # 对 tkinter 子模块经常漏，不写就报
        # ModuleNotFoundError: No module named 'tkinter.filedialog'
        'tkinter', 'tkinter.ttk', 'tkinter.filedialog',
        'tkinter.messagebox',
        # ctypes：is_admin() 用 ctypes.windll.shell32.IsUserAnAdmin，
        # 静态分析在这种结构下会漏（实测导致 bootloader 报
        # Could not create temporary directory!，真实错误被掩盖）
        'ctypes', 'ctypes.wintypes',
        'shutil', 'zipfile', 'winreg',
    ],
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
    pyz, a.scripts, a.binaries, a.datas, [],
    name='{name}',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                  # UPX 会让杀软误报
    upx_exclude=[],
    runtime_tmpdir=r'{tmpdir}', # 手册 2.2：指向自建可写目录
    console=False,              # 不弹黑框
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[r'{icon}'],
    # ★ 安装器必须也提权
    #
    # v0.1.7 踩过的坑：主程序是 requireAdministrator，安装器是普通权限，
    # 导致 taskkill 被拒（Access denied），_internal 下 162 个 .pyd
    # 因文件锁解压失败（3173 只剩 3011），用户装完起不来。
    #
    # 主程序和安装器的权限级别必须一致。
    uac_admin=True,
)
'''


def self_tmpdir() -> str:
    """给 onefile 用的解压目录。

    手册 2.2：SYSm 用 `--runtime-tmpdir os.path.join(BASE, "rtmp")`
    绕过了 %TEMP% 被限制的问题。照抄这个做法。
    """
    p = BASE / "rtmp"
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".w"
        probe.write_text("x")
        probe.unlink()
        return str(p)
    except Exception as e:
        warn("rtmp 不可写（%s），回退 D:\\stxdesk-rtmp" % e)
        p2 = Path(r"D:\stxdesk-rtmp")
        p2.mkdir(parents=True, exist_ok=True)
        return str(p2)


def find_icon() -> str:
    for p in (BASE / "assets" / "icon.ico", BASE / "icon.ico"):
        if p.exists():
            return str(p)
    return ""


def build_onefile(payload: Path) -> Path | None:
    """路线 A：PyInstaller onefile。"""
    setup_py = INST_DIR / "stxdesk_setup.py"
    if not setup_py.exists():
        warn("找不到 %s" % setup_py)
        return None

    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)

    spec_path = WORK / "Setup.spec"
    spec_path.write_text(
        SPEC.format(
            setup_py=str(setup_py),
            payload=str(payload),
            name=SETUP_NAME,
            tmpdir=self_tmpdir(),
            icon=find_icon(),
        ),
        encoding="utf-8",
    )

    log("路线 A：PyInstaller onefile")
    t0 = time.time()
    cmd = [sys.executable, "-m", "PyInstaller", str(spec_path),
           "--noconfirm", "--clean",
           "--distpath", str(WORK / "dist"),
           "--workpath", str(WORK / "work"),
           "--log-level", "ERROR"]
    r = subprocess.run(cmd, cwd=str(WORK), capture_output=True)
    text = (r.stdout or b"").decode("utf-8", "replace") + \
           (r.stderr or b"").decode("utf-8", "replace")
    if r.returncode != 0:
        warn("打包失败：")
        print(text[-2000:])
        return None

    exe = WORK / "dist" / ("%s.exe" % SETUP_NAME)
    if not exe.exists():
        warn("产物不存在")
        return None

    log("  %.1f MB (%.0fs)"
        % (exe.stat().st_size / 1024 / 1024, time.time() - t0))
    return exe


# ================================================================ 路线 B
def build_sfx(payload: Path) -> Path | None:
    """路线 B：7z SFX（手册 2.3）。

    关键差异（7-Zip 26.x）
    ---------------------
    新版 7z.sfx **不支持 RunProgram 配置**，实测 `RunProgram` 字符串
    在 7z.sfx 二进制里根本不存在。
    它解压后自动运行压缩包里**第一个 exe** ——
    所以必须把安装器本体打包成 exe 并让它排在压缩包首位。

    流程：
      [1] 安装器打成 onedir（不是 onefile，避免 bootloader 解压临时目录）
      [2] 把 payload.zip 放进 onedir 目录
      [3] 整个目录压成 7z，**先写安装器 exe**保证它是第一个 exe
      [4] 拼接 7z.sfx + SFX 配置 + 7z 包
    """
    sz = find_exe(SZ_CANDIDATES)
    sfx = find_exe(SFX_CANDIDATES)
    if not sz:
        warn("找不到 7z.exe")
        return None
    if not sfx:
        warn("找不到 7z.sfx")
        return None

    setup_py = INST_DIR / "stxdesk_setup.py"
    if not setup_py.exists():
        warn("找不到 %s" % setup_py)
        return None

    stage = WORK / "sfx_stage"
    if stage.exists():
        shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, exist_ok=True)

    # ---- [1] onedir 打安装器
    log("路线 B-1：安装器打成 onedir")
    app_dir = stage / "app"
    cmd = [sys.executable, "-m", "PyInstaller",
           "--onedir", "--windowed", "--noconfirm", "--clean",
           "--name", "Setup",
           "--distpath", str(app_dir),
           "--workpath", str(stage / "build"),
           "--specpath", str(stage),
           "--log-level", "ERROR",
           "--hidden-import", "tkinter",
           "--hidden-import", "tkinter.ttk",
           "--hidden-import", "tkinter.filedialog",
           "--hidden-import", "tkinter.messagebox",
           "--hidden-import", "ctypes",
           "--hidden-import", "ctypes.wintypes",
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
           "--exclude-module", "cryptography"]
    icon = find_icon()
    if icon:
        cmd += ["--icon", icon]
    cmd.append(str(setup_py))

    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        warn("onedir 打包失败")
        print(((r.stdout or b"") + (r.stderr or b""))
              .decode("utf-8", "replace")[-1500:])
        return None

    setup_dir = app_dir / "Setup"
    setup_exe = setup_dir / "Setup.exe"
    if not setup_exe.exists():
        warn("找不到 %s" % setup_exe)
        return None
    log("  onedir: %.1f MB"
        % (sum(f.stat().st_size for f in setup_dir.rglob("*")
               if f.is_file()) / 1024 / 1024))

    # ---- [2] payload 放进 onedir
    log("路线 B-2：放入 payload.zip")
    shutil.copy2(payload, setup_dir / "payload.zip")

    # ---- [3] 压 7z
    #
    # ★ 顺序控制：7z 按命令行给出的文件/目录顺序写入归档。
    #   必须让 Setup.exe 排第一（新版 7z.sfx 解压后运行第一个 exe）。
    #   先单独 add Setup.exe，再 add 其余。
    log("路线 B-3：压 7z（Setup.exe 排第一）")
    arc = stage / "inner.7z"
    if arc.exists():
        arc.unlink()

    r = subprocess.run(
        [sz, "a", "-t7z", "-mx=5", str(arc), "Setup.exe"],
        cwd=str(setup_dir), capture_output=True)
    if r.returncode != 0:
        warn("7z 第一轮失败")
        return None

    # 其余文件（排除 Setup.exe，避免重复）
    r = subprocess.run(
        [sz, "a", "-t7z", "-mx=5", str(arc), ".",
         "-x!Setup.exe"],
        cwd=str(setup_dir), capture_output=True)
    if r.returncode != 0:
        warn("7z 第二轮失败")
        print((r.stderr or b"").decode("utf-8", "replace")[-800:])
        return None

    log("  inner.7z: %.1f MB" % (arc.stat().st_size / 1024 / 1024))

    # ---- [4] 拼接 SFX
    #
    # 结构：SFX 模块 + 配置文本 + 7z 包
    # 配置必须 UTF-8 + 魔法行 ;!@Install@!UTF-8! / ;!@InstallEnd@!
    log("路线 B-4：拼接 SFX")
    OUT.mkdir(parents=True, exist_ok=True)
    final = OUT / ("%s.exe" % SFX_NAME)

    cfg = (
        ";!@Install@!UTF-8!\r\n"
        'Title="stxdesk 安装程序"\r\n'
        'BeginPrompt=""\r\n'
        'GUIMode="2"\r\n'
        ";!@InstallEnd@!\r\n"
    ).encode("utf-8")

    with open(final, "wb") as out:
        with open(sfx, "rb") as f:
            shutil.copyfileobj(f, out, 1024 * 1024)
        out.write(cfg)
        with open(arc, "rb") as f:
            shutil.copyfileobj(f, out, 1024 * 1024)

    log("  %s  %.1f MB"
        % (final.name, final.stat().st_size / 1024 / 1024))
    return final


# ================================================================ 主流程
def main():
    ap = argparse.ArgumentParser(description="构建 stxdesk 安装器")
    ap.add_argument("--sfx", action="store_true", help="强制 7z SFX")
    ap.add_argument("--onefile", action="store_true",
                    help="强制 PyInstaller onefile")
    ap.add_argument("--reuse-payload", action="store_true",
                    help="复用已有 payload.zip")
    args = ap.parse_args()

    log("stxdesk v%s 安装器构建" % VERSION)

    # ---- payload
    payload = None
    if args.reuse_payload and (OUT / "payload.zip").exists():
        payload = OUT / "payload.zip"
        with zipfile.ZipFile(payload) as z:
            n = len(z.namelist())
        log("复用 payload.zip (%.1f MB, %d 条目)"
            % (payload.stat().st_size / 1024 / 1024, n))
    else:
        payload = build_payload()
    if payload is None:
        return 1

    # ---- 选路线
    result = None
    if args.sfx:
        result = build_sfx(payload)
    elif args.onefile:
        result = build_onefile(payload)
    else:
        # 自动：先试 onefile，失败改用 SFX
        log("自动模式：先试 onefile")
        result = build_onefile(payload)
        if result is not None:
            # onefile 产物要"能起来"才算成功 ——
            # 本机 onefile 能产出但启动即崩，所以只产出不算数。
            log("  onefile 产物已生成，但本机会拦截（见文件头说明）")
            log("  改用 7z SFX 作为最终分发件")
        sfx_out = build_sfx(payload)
        if sfx_out is not None:
            result = sfx_out

    if result is None:
        warn("两条路线都失败")
        return 1

    log("")
    log("=" * 64)
    log(" 最终产物：%s" % result)
    log(" 大小：%.1f MB" % (result.stat().st_size / 1024 / 1024))
    log("=" * 64)
    log("")
    log("验证清单（手册 5.2）：")
    log("  [ ] payload.zip 里没有 data/config.json")
    log("  [ ] hiddenimports 含 tkinter 四个子模块 + ctypes")
    log("  [ ] console=False / upx=False")
    log("  [ ] 双击 exe 界面能显示且不闪退")
    log("  [ ] 装到测试目录后 data\\config.json 设备号被保留")
    log("  [ ] Uninstall.exe --uninstall 保留 data\\")
    log("  [ ] --silent --dir D:\\test 静默安装成功")
    log("  [ ] .bat 用 GBK / .ps1 用 UTF-8 BOM")
    log("  [ ] .lnk 创建后 os.path.exists() 为真")
    return 0


if __name__ == "__main__":
    sys.exit(main())
