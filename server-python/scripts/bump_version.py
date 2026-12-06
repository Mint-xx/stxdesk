# -*- coding: utf-8 -*-
"""版本号统一升级工具。

规则（用户确认）：每次更新末位 +1
    v0.1.0 → v0.1.1 → v0.1.2 → ...

为什么需要这个脚本
==================
版本号分散在三个地方，手工改容易漏：

    server-python/config.py              VERSION = "0.1.0"
    client-android/app/build.gradle.kts  versionName = "0.1.0"
                                         versionCode = 1
    server-python/installer/stxdesk_setup.py  APP_VER = "0.1.0"

漏改的后果：
  · 漏 config.py     → 自动更新检测失效（以为还是旧版）
  · 漏 versionCode   → 手机装新 APK 会被当成降级而拒绝
  · 漏 APP_VER       → 安装器显示的版本和实际不符

用法
====
    python scripts/bump_version.py            # 自动 +1（0.1.0 → 0.1.1）
    python scripts/bump_version.py --show     # 只看当前版本不改
    python scripts/bump_version.py --set 0.2.0  # 手动指定
"""
import argparse
import io
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent      # server-python/
ROOT = BASE.parent

TARGETS = [
    # (文件, 正则, 替换模板)
    (BASE / "config.py",
     r'^VERSION\s*=\s*"([\d.]+)"',
     'VERSION = "%s"'),

    (ROOT / "client-android" / "app" / "build.gradle.kts",
     r'versionName\s*=\s*"([\d.]+)"',
     'versionName = "%s"'),

    (BASE / "installer" / "stxdesk_setup.py",
     r'^APP_VER\s*=\s*"([\d.]+)"',
     'APP_VER = "%s"'),
]

GRADLE = ROOT / "client-android" / "app" / "build.gradle.kts"


def read(p: Path) -> str:
    return io.open(p, encoding="utf-8").read()


def write(p: Path, s: str):
    io.open(p, "w", encoding="utf-8", newline="").write(s)


def current_version() -> str:
    s = read(BASE / "config.py")
    m = re.search(r'^VERSION\s*=\s*"([\d.]+)"', s, re.M)
    return m.group(1) if m else "0.0.0"


def bump(v: str) -> str:
    """语义化版本递增（用户明确要求的规则）。

    规则：
        patch < 9   ->  patch 加 1        例 0.2.0 -> 0.2.1
        patch >= 9  ->  minor 加 1，patch 归 0   例 0.2.9 -> 0.3.0

    为什么不再用 0.1.10 / 0.1.11：
      · 第三段超过 9 会让版本号看起来像日期，不直观
      · 与 SemVer 实践惯例冲突（patch 通常保持个位）
      · 用户要求：小修复走 patch，大更新走 minor

    要手工升 minor 用 --set（例如 --set 0.3.0）。
    """
    parts = v.split(".")
    while len(parts) < 3:
        parts.append("0")
    try:
        major = int(parts[0])
        minor = int(parts[1])
        patch = int(parts[2])
    except ValueError:
        return "0.1.0"

    patch += 1
    if patch > 9:
        minor += 1
        patch = 0
        if minor > 9:
            major += 1
            minor = 0
    return "%d.%d.%d" % (major, minor, patch)


def show():
    print("当前版本：%s" % current_version())
    print()
    for p, pat, _tpl in TARGETS:
        if not p.exists():
            print("  %-52s 文件不存在" % p.name)
            continue
        m = re.search(pat, read(p), re.M)
        print("  %-52s %s" % (p.name, m.group(1) if m else "未找到"))
    # versionCode
    m = re.search(r"versionCode\s*=\s*(\d+)", read(GRADLE))
    print("  %-52s %s" % ("versionCode", m.group(1) if m else "未找到"))


def main():
    ap = argparse.ArgumentParser(description="版本号升级")
    ap.add_argument("--show", action="store_true", help="只看不改")
    ap.add_argument("--set", metavar="VER", help="指定版本号（如 0.2.0）")
    args = ap.parse_args()

    if args.show:
        show()
        return 0

    old = current_version()
    new = args.set or bump(old)

    if new == old:
        print("版本号未变化：%s" % old)
        return 0

    print("版本：%s → %s" % (old, new))
    changed = 0

    # ---- 三处版本号
    for p, pat, tpl in TARGETS:
        if not p.exists():
            print("  跳过（不存在）：%s" % p.name)
            continue
        s = read(p)
        m = re.search(pat, s, re.M)
        if not m:
            print("  跳过（未匹配）：%s" % p.name)
            continue
        if m.group(1) == new:
            print("  已是最新：%s" % p.name)
            continue
        s2 = s[:m.start()] + (tpl % new) + s[m.end():]
        write(p, s2)
        print("  ✓ %-46s %s → %s" % (p.name, m.group(1), new))
        changed += 1

    # ---- versionCode（Android 用它判断升级，必须单调递增）
    s = read(GRADLE)
    m = re.search(r"versionCode\s*=\s*(\d+)", s)
    if m:
        code = int(m.group(1))
        # 用 主版本*10000 + 次版本*100 + 修订 保证单调
        parts = [int(x) for x in new.split(".")] + [0, 0, 0]
        want = parts[0] * 10000 + parts[1] * 100 + parts[2]
        if want <= code:
            want = code + 1
        s2 = s[:m.start()] + ("versionCode = %d" % want) + s[m.end():]
        write(GRADLE, s2)
        print("  ✓ %-46s %d → %d" % ("versionCode", code, want))
        changed += 1

    print()
    if changed:
        print("完成，%d 处已更新。" % changed)
        print()
        print("下一步：")
        print("  1) cd server-python && python -m PyInstaller build.spec "
              "--noconfirm --clean")
        print("  2) python scripts\\make_installer_exe.py --onefile")
        print("  3) 签名 Setup.exe")
        print("  4) cd ..\\client-android && gradle :app:assembleRelease")
        print("  5) cd ..\\server-python && python scripts\\publish_to_desktop.py")
    else:
        print("没有需要更新的地方。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
