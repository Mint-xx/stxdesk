# -*- coding: utf-8 -*-
"""清理 stxdesk 里所有旧主站域名 github.com/Mint-xx/stxdesk 的残留。

红线要求：stxdesk 不得再依赖旧主站。
只清代码/配置，docs/*.md 与 stxdesk_项目全记录.md 是历史记录，保留。

替换策略
========
  updater.py ALLOWED_HOSTS  -> 空元组（只允许 GitHub 官方域）
  updater.py DEFAULT_MANIFEST -> GitHub Releases 直链
  BuildConfig DEFAULT_SIGNAL_HOST -> ""（空，由用户填）
  MainActivity host.ifBlank{...}  -> ""（空则提示用户填）
  release.py PUBLIC_BASE -> GitHub Releases
  connect_info.py 示例串 -> 占位域名
  selftest_optimizations.py -> 用 example.com
"""
import io
import os
import re
import sys

ROOT = r"D:\Desktop\sx\stxdesk"
OLD = "github.com/Mint-xx/stxdesk"
GH = "github.com/Mint-xx/stxdesk"

# 不动的目录（历史记录 / 缓存）
SKIP_DIRS = {".git", "build", "dist", "build_setup", "build_inst",
             "build_inst2", "__pycache__", ".gradle", "data", "rt",
             "logs", "node_modules", ".dsh-project-memory", "docs"}
# 不动的文件（历史文档）
SKIP_FILES = {"stxdesk_项目全记录.md"}


def patch_file(path, rules):
    """按 (说明, 旧串/正则, 新串) 逐条替换，返回改动条数。"""
    try:
        s = io.open(path, encoding="utf-8").read()
    except Exception:
        return 0, []
    orig = s
    applied = []
    for desc, pat, rep in rules:
        if isinstance(pat, re.Pattern):
            s2, n = pat.subn(rep, s)
        else:
            n = s.count(pat)
            s2 = s.replace(pat, rep)
        if n:
            s = s2
            applied.append("%s x%d" % (desc, n))
    if s != orig:
        io.open(path, "w", encoding="utf-8", newline="").write(s)
        return len(applied), applied
    return 0, []


def main():
    total_files = 0
    total_rules = 0
    report = []

    for dp, dns, fns in os.walk(ROOT):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for f in fns:
            if f in SKIP_FILES:
                continue
            if not f.endswith((".py", ".kt", ".kts", ".json", ".iss",
                               ".xml", ".html", ".cmd", ".ps1", ".spec",
                               ".txt", ".gradle", ".md")):
                continue
            p = os.path.join(dp, f)
            rel = p.replace(ROOT + os.sep, "").replace("\\", "/")

            rules = []

            # ---- updater.py 专项
            if rel.endswith("updater.py"):
                rules += [
                    ("ALLOWED_HOSTS 清空",
                     re.compile(
                         r'ALLOWED_HOSTS\s*=\s*\([^)]*\)',
                         re.S),
                     'ALLOWED_HOSTS = (\n'
                     '    # 只允许 GitHub 官方下载域。\n'
                     '    # 旧主站已彻底移除（红线要求）。\n'
                     '    "github.com",\n'
                     '    "objects.githubusercontent.com",\n'
                     '    "raw.githubusercontent.com",\n'
                     '    "codeload.github.com",\n'
                     '    "release-assets.githubusercontent.com",\n'
                     ')'),
                    ("DEFAULT_MANIFEST → GitHub",
                     re.compile(r'DEFAULT_MANIFEST\s*=\s*"[^"]*"'),
                     'DEFAULT_MANIFEST = (\n'
                     '    "https://%s/releases/latest/download/version.json")'
                     % GH),
                ]

            # ---- BuildConfig 默认域名置空
            if rel.endswith("build.gradle.kts"):
                rules.append(
                    ("BuildConfig 默认域名置空",
                     'buildConfigField("String", "DEFAULT_SIGNAL_HOST", '
                     '"\\"%s\\"")' % OLD,
                     'buildConfigField("String", "DEFAULT_SIGNAL_HOST", '
                     '"\\"\\"")  // 空：必须由用户在设置页填写'))

            # ---- MainActivity 的 ifBlank 回退
            if rel.endswith("MainActivity.kt"):
                rules += [
                    ("host.ifBlank 回退置空",
                     'host.ifBlank { "%s" }' % OLD, 'host.ifBlank { "" }'),
                    ("placeholder 改提示文案",
                     'placeholder = { Text("%s", fontSize = 13.sp) }' % OLD,
                     'placeholder = { Text("填你的信令服务器域名", '
                     'fontSize = 13.sp) }'),
                ]

            # ---- release.py 发布基址
            if rel.endswith("release.py"):
                rules.append(
                    ("PUBLIC_BASE → GitHub",
                     re.compile(r'PUBLIC_BASE\s*=\s*"[^"]*"'),
                     'PUBLIC_BASE = "https://%s"' % GH))

            # ---- connect_info.py 示例串
            if rel.endswith("connect_info.py"):
                rules.append(("示例域名", "h=%s" % OLD, "h=example.com"))

            # ---- 自检脚本用 example.com
            if rel.endswith("selftest_optimizations.py"):
                rules += [
                    ("测试域名", OLD, "example.com"),
                ]

            # ---- 兜底：任何剩余出现都替换成 GitHub 域
            rules.append(("兜底替换", OLD, GH))

            n, applied = patch_file(p, rules)
            if n:
                total_files += 1
                total_rules += n
                report.append((rel, applied))

    print("=" * 66)
    print(" 清理完成")
    print("=" * 66)
    for rel, applied in report:
        print("%s" % rel)
        for a in applied:
            print("    - %s" % a)
    print()
    print("改动文件: %d   替换动作: %d" % (total_files, total_rules))

    # ---- 复查
    left = []
    for dp, dns, fns in os.walk(ROOT):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for f in fns:
            if f in SKIP_FILES:
                continue
            if not f.endswith((".py", ".kt", ".kts", ".json", ".iss",
                               ".xml", ".html", ".cmd", ".ps1", ".spec",
                               ".txt", ".gradle", ".md")):
                continue
            p = os.path.join(dp, f)
            try:
                s = io.open(p, encoding="utf-8", errors="replace").read()
            except Exception:
                continue
            if OLD in s:
                left.append(p.replace(ROOT + os.sep, ""))
    print()
    print("剩余残留:", left if left else "无")
    return 0 if not left else 1


if __name__ == "__main__":
    sys.exit(main())
