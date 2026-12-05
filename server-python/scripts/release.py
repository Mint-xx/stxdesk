# -*- coding: utf-8 -*-
"""一键发布脚本：图标 → PyInstaller → APK → 安装器 → 下载页产物。

用法（在 server-python 目录）：
    python scripts/release.py               完整流程
    python scripts/release.py --skip-exe    只打 APK
    python scripts/release.py --skip-apk    只打 EXE
    python scripts/release.py --no-installer 跳过 Inno Setup

产物落在 `../dist-release/`：
    stxdesk-host.exe
    stxdesk.apk
    stxdesk-Setup.exe
    version.json          （自动更新清单）
    download/             （静态站目录，含 download.html）

为什么单独的发布脚本
--------------------
手工打包极易漏步骤（忘了改版本号、忘了更新 version.json、
忘了把 APK 复制到站点目录）。这些遗漏在用户侧表现为
"下载到的还是旧版"，排查成本极高。脚本化之后一次命令全搞定。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent          # server-python/
ROOT = BASE.parent                                      # stxdesk/
OUT = ROOT / "dist-release"
SITE = ROOT / "site"
ANDROID = ROOT / "client-android"

# 发布域名（自动更新清单里的下载地址）
PUBLIC_BASE = "https://github.com/Mint-xx/stxdesk"


def log(msg: str):
    print("[release] %s" % msg)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd, cwd=None, timeout=1800) -> tuple[int, str]:
    log("$ %s" % (" ".join(str(c) for c in cmd)))
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                           timeout=timeout, shell=isinstance(cmd, str))
        out = (p.stdout or "") + (p.stderr or "")
        return p.returncode, out
    except subprocess.TimeoutExpired:
        return -1, "timeout"
    except Exception as e:
        return -1, str(e)


def step_icons() -> bool:
    log("step 1/5: 生成图标")
    rc, out = run([sys.executable, "scripts/make_icons.py"], cwd=BASE)
    if rc != 0:
        log("图标生成失败：\n%s" % out[-800:])
        return False
    return True


def step_exe() -> Path | None:
    log("step 2/5: PyInstaller 打包 EXE")
    # 清理旧产物
    for p in (BASE / "build", BASE / "dist"):
        if p.exists():
            shutil.rmtree(p, ignore_errors=True)
    rc, out = run([sys.executable, "-m", "PyInstaller", "build.spec",
                   "--noconfirm", "--clean"], cwd=BASE, timeout=2400)
    if rc != 0:
        log("PyInstaller 失败：\n%s" % out[-2500:])
        return None
    exe = BASE / "dist" / "stxdesk-host.exe"
    if not exe.exists():
        log("产物不存在：%s" % exe)
        return None
    log("EXE ok: %.1f MB" % (exe.stat().st_size / 1024 / 1024))
    return exe


def step_apk() -> Path | None:
    log("step 3/5: Gradle 打包 APK")
    gradle = _find_gradle()
    if gradle is None:
        log("找不到 gradle，跳过 APK（可用 Android Studio 手动构建）")
        return None

    env = os.environ.copy()
    env.setdefault("ANDROID_HOME", r"D:\Projram\SDK")
    env.setdefault("JAVA_HOME",
                   r"C:\Users\11157\AppData\Local\Programs\Eclipse Adoptium"
                   r"\jdk-17.0.20.101-hotspot")

    log("ANDROID_HOME=%s" % env.get("ANDROID_HOME"))
    rc, out = run([gradle, ":app:assembleRelease", "--console=plain"],
                  cwd=ANDROID, timeout=2400)
    apk = ANDROID / "app" / "build" / "outputs" / "apk" / "release" / "app-release.apk"

    if rc != 0 or not apk.exists():
        log("release 失败（多半是没配签名），退回 debug 构建")
        rc, out = run([gradle, ":app:assembleDebug", "--console=plain"],
                      cwd=ANDROID, timeout=2400)
        apk = ANDROID / "app" / "build" / "outputs" / "apk" / "debug" / "app-debug.apk"

    if not apk.exists():
        log("APK 构建失败：\n%s" % out[-2500:])
        return None
    log("APK ok: %.1f MB" % (apk.stat().st_size / 1024 / 1024))
    return apk


def _find_gradle() -> str | None:
    """优先用 gradlew，其次找本机缓存的 gradle 发行版。"""
    wrapper = ANDROID / "gradlew.bat"
    if wrapper.exists():
        return str(wrapper)
    home = Path.home() / ".gradle" / "wrapper" / "dists"
    if home.exists():
        for p in home.rglob("gradle.bat"):
            return str(p)
    # PATH 里有没有
    for name in ("gradle.bat", "gradle"):
        found = shutil.which(name)
        if found:
            return found
    return None


def step_installer(exe: Path | None) -> Path | None:
    log("step 4/5: Inno Setup 安装器")
    if exe is None:
        log("没有 EXE，跳过安装器")
        return None

    # Inno Setup 的默认安装位置
    candidates = [
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
    ]
    iscc = next((p for p in candidates if p.exists()), None)
    if iscc is None:
        found = shutil.which("iscc")
        iscc = Path(found) if found else None

    if iscc is None:
        log("未安装 Inno Setup，跳过（setup.iss 已就绪，装好后 iscc setup.iss）")
        return None

    rc, out = run([str(iscc), "setup.iss"], cwd=BASE, timeout=900)
    setup = BASE / "dist" / "stxdesk-Setup.exe"
    if rc != 0 or not setup.exists():
        log("安装器构建失败：\n%s" % out[-1500:])
        return None
    log("Setup ok: %.1f MB" % (setup.stat().st_size / 1024 / 1024))
    return setup


def step_publish(exe, apk, setup) -> bool:
    log("step 5/5: 汇总产物 + 生成更新清单")
    OUT.mkdir(parents=True, exist_ok=True)
    dl = OUT / "download"
    dl.mkdir(parents=True, exist_ok=True)

    from config import VERSION

    published = {}

    if exe:
        dst = dl / "stxdesk-host.exe"
        shutil.copy2(exe, dst)
        published["exe"] = {
            "name": dst.name,
            "size": dst.stat().st_size,
            "sha256": sha256(dst),
        }

    if apk:
        dst = dl / "stxdesk.apk"
        shutil.copy2(apk, dst)
        published["apk"] = {
            "name": dst.name,
            "size": dst.stat().st_size,
            "sha256": sha256(dst),
        }

    if setup:
        dst = OUT / "stxdesk-Setup.exe"
        shutil.copy2(setup, dst)
        published["setup"] = {
            "name": dst.name,
            "size": dst.stat().st_size,
            "sha256": sha256(dst),
        }

    # ---- 自动更新清单
    manifest = {
        "version": VERSION,
        "url": "%s/download/stxdesk-Setup.exe" % PUBLIC_BASE,
        "sha256": published.get("setup", {}).get("sha256", ""),
        "size": published.get("setup", {}).get("size", 0),
        "notes": "见发布说明",
        "released": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "min_version": "0.1.0",
        "forced": False,
        "files": published,
    }
    (OUT / "version.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- 拷贝静态站
    if SITE.exists():
        site_out = OUT / "site"
        if site_out.exists():
            shutil.rmtree(site_out, ignore_errors=True)
        shutil.copytree(SITE, site_out)
        # 把 download 目录挂到站点下
        target = site_out / "download"
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(dl, target)

    log("")
    log("=" * 58)
    log(" 发布产物：%s" % OUT)
    for key, info in published.items():
        log("  %-6s %-22s %8.1f MB  %s"
            % (key, info["name"], info["size"] / 1024 / 1024,
               info["sha256"][:16]))
    log(" 版本号：%s" % VERSION)
    log("=" * 58)
    log("")
    log("部署到服务器：把 %s 下的内容整个上传到 %s" % (OUT, PUBLIC_BASE))
    log("然后 cloudflared 指向该目录即可。")
    return True


def main():
    ap = argparse.ArgumentParser(description="stxdesk 一键发布")
    ap.add_argument("--skip-exe", action="store_true")
    ap.add_argument("--skip-apk", action="store_true")
    ap.add_argument("--no-installer", action="store_true")
    ap.add_argument("--skip-icons", action="store_true")
    args = ap.parse_args()

    os.chdir(BASE)
    sys.path.insert(0, str(BASE))

    from config import VERSION
    log("stxdesk v%s 发布开始" % VERSION)

    if not args.skip_icons:
        if not step_icons():
            return 1

    exe = None if args.skip_exe else step_exe()
    apk = None if args.skip_apk else step_apk()
    setup = None if (args.no_installer or exe is None) else step_installer(exe)

    if exe is None and apk is None:
        log("没有任何产物，终止")
        return 1

    ok = step_publish(exe, apk, setup)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
