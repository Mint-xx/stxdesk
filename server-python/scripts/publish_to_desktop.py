# -*- coding: utf-8 -*-
"""构建完成后自动把产物复制一份到桌面资料目录。

用户要求：每次 EXE / APK 更新，都往 `D:\Desktop\资料\` 放一份。

复制策略
========
  · `编译产物/`      —— 安装包本体（体积大，单一来源）
  · 桌面资料根目录     —— 只放"用户要直接双击的"两个文件
                        （APK + 安装引导.cmd），方便找到
  · 旧版本归档        —— 同名旧文件先移到 `历史版本/`，不直接删
                        用户可能想回退

为什么根目录只放两个文件
------------------------
资料根目录还有 9 个 md 文档。如果塞进 170 MB 的 Setup.exe，
目录列表会被大文件淹没，文档反而找不到。
根目录只放「双击就能用」的：
  · stxdesk-<版本>.apk        直接传到手机装
  · 安装引导.cmd              双击装 Windows 端
其余（Setup.exe / payload.zip / 证书）都在 `编译产物/` 里。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(r"D:\Desktop\sx\stxdesk")
NOTES = Path(r"D:\Desktop\资料\stxdesk")
BIN = NOTES / "编译产物"
HIST = NOTES / "历史版本"

DIST = ROOT / "dist-release"
APK_SRC = (ROOT / "client-android" / "app" / "build" / "outputs"
           / "apk" / "release" / "app-release.apk")
EXE_SRC = ROOT / "server-python" / "dist" / "stxdesk-host" / "stxdesk-host.exe"

VERSION = "0.1.0"
try:
    sys.path.insert(0, str(ROOT / "server-python"))
    from config import VERSION as _V
    VERSION = _V
except Exception:
    pass


def log(m):
    print("[publish] %s" % m)


def warn(m):
    print("[publish] ! %s" % m)


def sha8(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()[:8]


def mb(p: Path) -> float:
    return p.stat().st_size / 1024 / 1024


def archive_old(p: Path) -> Path | None:
    """同名旧文件移到历史版本目录（带时间戳），返回归档路径。"""
    if not p.exists():
        return None
    HIST.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S",
                       time.localtime(p.stat().st_mtime))
    dst = HIST / ("%s.%s%s" % (p.stem, ts, p.suffix))
    try:
        shutil.move(str(p), str(dst))
        log("  归档旧版：%s -> 历史版本/%s" % (p.name, dst.name))
        return dst
    except Exception as e:
        warn("  归档失败 %s：%s" % (p.name, e))
        return None


def copy_if_changed(src: Path, dst: Path) -> bool:
    """内容相同就跳过（避免每次都覆盖，浪费时间）。"""
    if not src.exists():
        return False
    if dst.exists() and dst.stat().st_size == src.stat().st_size:
        if sha8(dst) == sha8(src):
            log("  跳过（相同）：%s" % dst.name)
            return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    log("  %s  %.2f MB" % (dst.name, mb(dst)))
    return True


def main():
    log("版本 v%s" % VERSION)
    BIN.mkdir(parents=True, exist_ok=True)

    # ============================================================ 编译产物/
    log("")
    log("[1] 编译产物/")

    # ---- APK（只放 编译产物/）
    #
    # 用户明确要求：根目录只放安装器 exe，方便每次直接拿最新的做实验。
    # APK 放编译产物里就行。
    if APK_SRC.exists():
        copy_if_changed(APK_SRC, BIN / ("stxdesk-v%s.apk" % VERSION))
    else:
        warn("APK 不存在：%s" % APK_SRC)

    # ---- Setup.exe
    setup_candidates = [
        DIST / "stxdesk-Setup.exe",
        ROOT / "server-python" / "build_setup" / "dist" / "stxdesk-Setup.exe",
    ]
    setup = next((p for p in setup_candidates if p.exists()), None)
    if setup:
        if (BIN / "stxdesk-Setup.exe").exists():
            # 大小不同才归档（同版本重复构建不归档，否则一堆垃圾）
            old = BIN / "stxdesk-Setup.exe"
            if old.stat().st_size != setup.stat().st_size:
                archive_old(old)
        copy_if_changed(setup, BIN / "stxdesk-Setup.exe")

        # ★ 根目录放一份带版本号的 —— 用户每次直接从这里拿最新安装器做实验
        root_setup = NOTES / ("stxdesk-Setup-v%s.exe" % VERSION)
        if not root_setup.exists():
            copy_if_changed(setup, root_setup)
        elif sha8(root_setup) != sha8(setup):
            archive_old(root_setup)
            copy_if_changed(setup, root_setup)
        else:
            log("  跳过（相同）：%s" % root_setup.name)
    else:
        warn("Setup.exe 不存在")

    # ---- 安装引导（只放 编译产物/，根目录不放）
    guide = DIST / "安装引导.cmd"
    if guide.exists():
        copy_if_changed(guide, BIN / "安装引导.cmd")

    # ---- 其余配套
    for name in ("安装说明.txt", "payload.zip", "install.cmd",
                 "install.ps1", "uninstall.cmd"):
        src = DIST / name
        if src.exists():
            copy_if_changed(src, BIN / name)

    # ---- 证书
    certs = ROOT / "server-python" / "certs"
    if certs.is_dir():
        (BIN / "证书").mkdir(parents=True, exist_ok=True)
        for f in certs.glob("*.cer"):
            copy_if_changed(f, BIN / "证书" / f.name)

    # ---- 主程序（单独放，方便只想替换 exe 的老用户）
    if EXE_SRC.exists():
        copy_if_changed(EXE_SRC, BIN / "stxdesk-host.exe")

    # ============================================================ 汇总
    log("")
    log("=" * 62)
    log(" 桌面资料根目录")
    for f in sorted(NOTES.glob("*")):
        if f.is_file() and f.suffix.lower() in (".apk", ".cmd", ".exe"):
            log("   %-34s %8.2f MB" % (f.name, mb(f)))
    log("")
    log(" 编译产物/")
    total = 0
    for f in sorted(BIN.rglob("*")):
        if f.is_file():
            total += mb(f)
            log("   %-34s %8.2f MB"
                % (str(f.relative_to(BIN)), mb(f)))
    log("   %-34s %8.2f MB" % ("（合计）", total))
    if HIST.is_dir() and any(HIST.iterdir()):
        log("")
        log(" 历史版本/ (%d 个旧文件)" % len(list(HIST.iterdir())))
    log("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
