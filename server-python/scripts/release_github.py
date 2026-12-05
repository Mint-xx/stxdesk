# -*- coding: utf-8 -*-
"""一键把打包产物发布到 GitHub Releases（解决 Cloudflare 下载慢）。

为什么不用 Cloudflare 直链
=========================
Cloudflare Tunnel 在国内拉大文件（EXE 90MB+ / APK 43MB）速度经常掉到
几十 KB/s，甚至中断。原因是 Cloudflare 免费版对**未经缓存的大文件**
走的是回源直连 + 国内出口拥塞，不是带宽问题而是路由问题。

GitHub Releases 的优势：
  · 有 Fastly/Fastly-CDN 全球加速，国内访问速度通常在 2~10 MB/s
  · 支持 HTTP Range 断点续传（下载工具友好）
  · 直链稳定：`/releases/latest/download/<filename>` 永远指向最新版
  · 免登录下载，无验证码

用法
====
    # 1) 装 gh CLI 并登录（推荐，最省事）
    winget install GitHub.cli
    gh auth login

    # 2) 配置仓库（写进 config.json 或环境变量）
    set STXDESK_GH_REPO=Mint-xx/stxdesk

    # 3) 发布
    python scripts/release_github.py --tag v0.1.0 --notes "首个版本"
    python scripts/release_github.py --dry-run          # 只看计划不执行

前置
====
需要 `gh` CLI 已登录，或设置 `GITHUB_TOKEN`（需 `repo` 权限）。
脚本优先用 gh（它会自动处理认证），没有 gh 时回退到 REST API。

产物来源
========
自动扫描以下位置，存在就上传：
    server-python/dist/stxdesk-host/        → 打包成 stxdesk-host-win64.zip
    server-python/dist/stxdesk-Setup.exe
    client-android/app/build/outputs/apk/**/app-*.apk → 重命名为 stxdesk.apk
    dist-release/version.json               → 自动更新清单

设计取舍
========
· **不自动 git push**：发布资产和推代码是两件事，混在一起容易出错。
  用户自己决定何时 commit。
· **不删旧 Release**：Release 是用户可见的历史，删了会让旧链接 404。
  只创建新 tag。
· **同名资产先删**：gh release upload 遇到同名会报 409，
  所以上传前先 `gh release view` 检查并删掉同名。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent          # server-python/
ROOT = BASE.parent                                      # stxdesk/
OUT = ROOT / "dist-release"

# ---------------------------------------------------------------- 配置
DEFAULT_OWNER = "Mint-xx"
DEFAULT_REPO = "stxdesk"


def log(msg: str):
    print("[gh-release] %s" % msg)


def warn(msg: str):
    print("[gh-release] ⚠ %s" % msg)


# ---------------------------------------------------------------- 工具
def run(cmd, cwd=None, timeout=1800, check=False) -> tuple[int, str]:
    """执行命令并捕获输出。

    ★ 不能用 `text=True`：Windows 下 subprocess 会用 GBK 解码管道，
      gh 输出里有 UTF-8 的 emoji / 中文时直接抛
      `UnicodeDecodeError: 'gbk' codec can't decode byte 0x93`，
      而且是在 reader thread 里抛 —— 主流程看不到，只留一堆噪音。

      正确做法：捕获 bytes，自己按 utf-8 → gbk 依次尝试解码。
    """
    log("$ %s" % " ".join(str(c) for c in cmd))
    try:
        p = subprocess.run(
            cmd, cwd=cwd, capture_output=True, timeout=timeout,
            shell=isinstance(cmd, str),
        )
        out = _decode(p.stdout) + _decode(p.stderr)
        if check and p.returncode != 0:
            warn("command failed rc=%d: %s" % (p.returncode, out[-600:]))
        return p.returncode, out
    except subprocess.TimeoutExpired:
        return -1, "timeout"
    except FileNotFoundError:
        return -2, "command not found: %s" % cmd[0]
    except Exception as e:
        return -1, str(e)


def _decode(raw: bytes | None) -> str:
    """按 utf-8 → gbk → latin-1 依次尝试。"""
    if not raw:
        return ""
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", "replace")


def have_gh() -> bool:
    rc, out = run(["gh", "--version"], timeout=15)
    if rc == 0:
        log("gh CLI: %s" % out.strip().splitlines()[0])
        return True
    return False


def gh_authed() -> bool:
    rc, out = run(["gh", "auth", "status"], timeout=20)
    return rc == 0


def token_from_env() -> str:
    return (os.environ.get("GITHUB_TOKEN")
            or os.environ.get("GH_TOKEN") or "").strip()


# ---------------------------------------------------------------- 版本
def read_version() -> str:
    try:
        sys.path.insert(0, str(BASE))
        from config import VERSION
        return VERSION
    except Exception:
        pass
    # 回退：从 version.json 读
    for p in (OUT / "version.json", ROOT / "version.json"):
        if p.exists():
            try:
                return str(json.loads(p.read_text(encoding="utf-8"))
                           .get("version") or "0.1.0")
            except Exception:
                pass
    return "0.1.0"


def read_notes(path: str | None) -> str:
    if path and Path(path).exists():
        return Path(path).read_text(encoding="utf-8")
    return ""


# ---------------------------------------------------------------- 收集产物
def _zip_dir(src: Path, dest: Path) -> bool:
    """把 onedir 目录打成 zip（Releases 只能上传文件，不能上传目录）。"""
    log("zipping %s -> %s" % (src.name, dest.name))
    try:
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=6) as z:
            total = 0
            count = 0
            for f in src.rglob("*"):
                if not f.is_file():
                    continue
                arc = f.relative_to(src.parent)
                z.write(f, arc.as_posix())
                total += f.stat().st_size
                count += 1
            log("  %d files, %.1f MB raw" % (count, total / 1024 / 1024))
        log("  zip: %.1f MB" % (dest.stat().st_size / 1024 / 1024))
        return True
    except Exception as e:
        warn("zip failed: %s" % e)
        try:
            dest.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def collect_assets(version: str, build_zip: bool = True) -> list[tuple[Path, str]]:
    """返回 [(本地路径, Release 上的文件名)]。"""
    assets: list[tuple[Path, str]] = []
    tmpdir = Path(tempfile.gettempdir()) / "stxdesk-release"
    tmpdir.mkdir(parents=True, exist_ok=True)

    # ---- 1) EXE（onedir → zip）
    host_dir = BASE / "dist" / "stxdesk-host"
    host_exe = host_dir / "stxdesk-host.exe"
    if host_exe.exists():
        if build_zip:
            # ★ 用固定名不带版本号：这样网站里的
            #   /releases/latest/download/stxdesk-host-win64.zip
            #   永远指向最新版，发新版不用改 HTML。
            zpath = tmpdir / "stxdesk-host-win64.zip"
            if _zip_dir(host_dir, zpath):
                assets.append((zpath, zpath.name))
        # 同时提供"只换 exe"的轻量包（老用户增量更新用）
        assets.append((host_exe, "stxdesk-host.exe"))
    else:
        warn("未找到 %s（先跑 pyinstaller build.spec）" % host_exe)

    # ---- 2) 安装器
    #
    # ★ 路径优先级（踩过的坑）
    # -----------------------
    # `server-python/dist/stxdesk-Setup.exe` 是早期 Inno Setup 留下的
    # 113.6 MB 旧包 —— Inno 方案已废弃，但文件还躺在那儿。
    # 如果只查这一个路径，Release 上永远传的是那个旧的、未签名的、
    # 且按本项目实测根本跑不起来的包。
    #
    # 正确顺序：
    #   1) dist-release/      ← make_installer_exe.py + 签名后的最终产物
    #   2) build_setup/dist/  ← 同上，构建中间目录
    #   3) dist/              ← 最后兜底（可能是 Inno 遗留）
    setup_candidates = [
        ROOT / "dist-release" / "stxdesk-Setup.exe",
        BASE / "build_setup" / "dist" / "stxdesk-Setup.exe",
        BASE / "dist" / "stxdesk-Setup.exe",
    ]
    setup = next((p for p in setup_candidates if p.exists()), None)
    if setup is not None:
        size_mb = setup.stat().st_size / 1024 / 1024
        # 小于 150 MB 的一律警告 —— Inno 那个旧包是 113 MB，
        # 正确产物（含 payload）应在 170 MB 左右。
        if size_mb < 150:
            warn("Setup.exe 只有 %.1f MB，疑似 Inno 旧包（应为 ~170 MB）：%s"
                 % (size_mb, setup))
        assets.append((setup, "stxdesk-Setup.exe"))
        log("安装器: %.1f MB  %s" % (size_mb, setup.parent.name))
    else:
        warn("未找到 stxdesk-Setup.exe（先跑 make_installer_exe.py）")

    # ---- 3) APK（release 优先，debug 只作为回退）
    apk_release = (ROOT / "client-android" / "app" / "build" / "outputs"
                   / "apk" / "release" / "app-release.apk")
    apk_debug = (ROOT / "client-android" / "app" / "build" / "outputs"
                 / "apk" / "debug" / "app-debug.apk")

    if apk_release.exists():
        # ★ 优先 release：已签名 + R8 压缩（20MB vs debug 43MB）。
        #   只传这一个 —— debug 版带 .debug 后缀包名，用户装了两份会冲突。
        assets.append((apk_release, "stxdesk.apk"))
        log("APK: release 签名版 %.1f MB"
            % (apk_release.stat().st_size / 1024 / 1024))
    elif apk_debug.exists():
        assets.append((apk_debug, "stxdesk.apk"))
        warn("只有 debug APK（未签名，43MB）。正式发布请先："
             "keytool 生成 keystore → gradle :app:assembleRelease")
    else:
        warn("未找到 APK（先跑 gradle :app:assembleDebug 或 assembleRelease）")

    # ---- 4) 自动更新清单
    manifest = OUT / "version.json"
    if manifest.exists():
        assets.append((manifest, "version.json"))
    else:
        # 现生成一份
        m = {
            "version": version,
            "url": "",          # 下面由 publish 填 GitHub 直链
            "sha256": "",
            "size": 0,
            "notes": "见 Release 说明",
            "released": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "min_version": "0.1.0",
            "forced": False,
        }
        p = tmpdir / "version.json"
        p.write_text(json.dumps(m, ensure_ascii=False, indent=2),
                     encoding="utf-8")
        assets.append((p, "version.json"))

    # ---- 5) 下载页（可选，方便用户拿到最新 HTML）
    dl = ROOT / "site" / "download.html"
    if dl.exists():
        assets.append((dl, "download.html"))

    return assets


def sha256_of(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- gh 路径
def gh_release_exists(repo: str, tag: str) -> bool:
    rc, _ = run(["gh", "release", "view", tag, "--repo", repo], timeout=40)
    return rc == 0


def gh_create_or_get(repo: str, tag: str, title: str,
                     notes: str, prerelease: bool) -> bool:
    if gh_release_exists(repo, tag):
        log("Release %s 已存在，追加资产" % tag)
        return True

    cmd = ["gh", "release", "create", tag, "--repo", repo,
           "--title", title, "--notes", notes or "见附件"]
    if prerelease:
        cmd.append("--prerelease")

    rc, out = run(cmd, timeout=180)
    if rc != 0:
        warn("gh release create 失败：%s" % out[-800:])
        return False
    log("Release %s 已创建" % tag)
    return True


def gh_upload(repo: str, tag: str, path: Path, name: str,
              clobber: bool = True) -> bool:
    """上传一个资产。

    ★ 关键：`gh release upload` **默认用本地文件名**，无法直接指定远端的名字。
      要让远端叫 `stxdesk.apk` 而本地是 `app-debug.apk`，必须先复制到
      一个临时目录并改成目标名，再上传。否则链接
      `/releases/latest/download/stxdesk.apk` 会是 404。

      （`--clobber` 只解决同名覆盖，不解决改名。）
    """
    src = path
    tmp_copy: Path | None = None
    if path.name != name:
        try:
            tmpdir = Path(tempfile.gettempdir()) / "stxdesk-release" / "renamed"
            tmpdir.mkdir(parents=True, exist_ok=True)
            tmp_copy = tmpdir / name
            if (tmp_copy.exists()
                    and tmp_copy.stat().st_size == path.stat().st_size):
                pass                      # 已有同尺寸副本，直接复用
            else:
                shutil.copy2(path, tmp_copy)
            src = tmp_copy
            log("  改名上传：%s -> %s" % (path.name, name))
        except Exception as e:
            warn("改名失败（将用原名上传）：%s" % e)
            src = path

    cmd = ["gh", "release", "upload", tag, str(src),
           "--repo", repo, "--clobber"]
    rc, out = run(cmd, timeout=1800)
    if rc != 0:
        warn("上传 %s 失败：%s" % (name, out[-500:]))
        return False
    log("  ✓ %s (%.1f MB)" % (name, src.stat().st_size / 1024 / 1024))
    return True


# ---------------------------------------------------------------- REST 回退
def api_request(method: str, url: str, token: str,
                data: dict | bytes | None = None,
                content_type: str = "application/json",
                timeout: float = 300):
    headers = {
        "Authorization": "Bearer %s" % token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "stxdesk-release/1.0",
    }
    body = None
    if isinstance(data, dict):
        body = json.dumps(data).encode("utf-8")
    elif isinstance(data, bytes):
        body = data
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, headers=headers,
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            if r.headers.get("Content-Type", "").startswith("application/json"):
                return json.loads(raw.decode("utf-8")), r.status
            return raw, r.status
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "ignore")
        return {"error": text, "status": e.code}, e.code
    except Exception as e:
        return {"error": str(e)}, -1


def api_publish(repo: str, tag: str, title: str, notes: str,
                assets: list[tuple[Path, str]], token: str,
                prerelease: bool) -> bool:
    log("使用 REST API 发布（gh 不可用）")
    api = "https://api.github.com"

    # ---- 1) 查/建 Release
    rel, code = api_request("GET", "%s/repos/%s/releases/tags/%s"
                            % (api, repo, tag), token)
    if code != 200:
        payload = {
            "tag_name": tag,
            "name": title,
            "body": notes or "见附件",
            "draft": False,
            "prerelease": prerelease,
        }
        rel, code = api_request("POST", "%s/repos/%s/releases"
                                % (api, repo), token, payload)
        if code not in (200, 201):
            warn("创建 Release 失败：%s" % str(rel)[:500])
            return False
        log("Release %s 已创建" % tag)

    upload_url = str(rel.get("upload_url", "")).split("{")[0]
    if not upload_url:
        warn("拿不到 upload_url")
        return False

    # ---- 2) 删同名资产
    existing = {a.get("name"): a.get("id")
                for a in (rel.get("assets") or [])}
    for _, name in assets:
        if name in existing:
            api_request("DELETE", "%s/repos/%s/releases/assets/%s"
                        % (api, repo, existing[name]), token)
            log("  删除同名旧资产 %s" % name)

    # ---- 3) 上传
    ok_any = False
    for path, name in assets:
        if not path.exists():
            warn("资产不存在：%s" % path)
            continue
        with open(path, "rb") as f:
            data = f.read()
        ctype = "application/zip" if name.endswith(".zip") else \
            "application/octet-stream"
        resp, code = api_request(
            "POST",
            "%s?name=%s&label=%s" % (upload_url, name,
                                     urllib.parse.quote(name)),
            token, data, ctype, timeout=1800,
        )
        if code in (200, 201):
            log("  ✓ %s (%.1f MB)" % (name, len(data) / 1024 / 1024))
            ok_any = True
        else:
            warn("上传 %s 失败：%s" % (name, str(resp)[:400]))
    return ok_any


# ---------------------------------------------------------------- 发布
def publish(args) -> int:
    owner = args.owner or os.environ.get("STXDESK_GH_OWNER") or DEFAULT_OWNER
    repo_name = args.repo or os.environ.get("STXDESK_GH_REPO") or DEFAULT_REPO
    repo = "%s/%s" % (owner, repo_name)
    version = args.version or read_version()
    tag = args.tag or ("v%s" % version)
    title = args.title or ("stxdesk v%s" % version)
    notes = read_notes(args.notes_file) or args.notes or ""

    log("仓库：%s" % repo)
    log("版本：%s  →  tag：%s" % (version, tag))

    # ---- 收集
    assets = collect_assets(version, build_zip=not args.no_zip)
    if not assets:
        warn("没有任何可上传的产物")
        return 1

    log("")
    log("待上传 %d 个文件：" % len(assets))
    for p, name in assets:
        log("  %-42s %8.1f MB  %s"
            % (name, p.stat().st_size / 1024 / 1024, sha256_of(p)[:16]))

    if args.dry_run:
        log("")
        log("--dry-run：不执行上传")
        _print_direct_links(repo, tag, [n for _, n in assets])
        return 0

    # ---- 选通道
    use_gh = have_gh() and gh_authed()
    token = token_from_env()

    if use_gh:
        log("")
        if not gh_create_or_get(repo, tag, title, notes, args.prerelease):
            return 1
        ok = 0
        for path, name in assets:
            if path.exists() and gh_upload(repo, tag, path, name):
                ok += 1
        success = ok > 0
    elif token:
        success = api_publish(repo, tag, title, notes, assets, token,
                              args.prerelease)
    else:
        warn("既没有 gh CLI（或未登录），也没有 GITHUB_TOKEN")
        warn("请二选一：")
        warn("  · winget install GitHub.cli && gh auth login")
        warn("  · set GITHUB_TOKEN=ghp_xxx  （需 repo 权限）")
        return 1

    if not success:
        return 1

    log("")
    log("=" * 66)
    log(" 发布成功：%s @ %s" % (repo, tag))
    _print_direct_links(repo, tag, [n for _, n in assets])
    log("=" * 66)
    log("")
    log("下一步：把 website/download.html 里的链接改成上面的直链")
    return 0


def _print_direct_links(repo: str, tag: str, names: list[str]):
    log("")
    log("GitHub Release 页：")
    log("  https://github.com/%s/releases/tag/%s" % (repo, tag))
    log("")
    log("★ 免登录直链（推荐用 latest，永远指向最新版）：")
    for n in names:
        if n == "version.json" or n == "download.html":
            continue
        log("  https://github.com/%s/releases/latest/download/%s"
            % (repo, n))
    log("")
    log("固定版本直链（发版后不变）：")
    for n in names:
        if n == "version.json" or n == "download.html":
            continue
        log("  https://github.com/%s/releases/download/%s/%s"
            % (repo, tag, n))


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(
        description="把 stxdesk 产物发布到 GitHub Releases")
    ap.add_argument("--owner", default=None, help="GitHub 用户名/组织")
    ap.add_argument("--repo", default=None, help="仓库名")
    ap.add_argument("--tag", default=None, help="tag，默认 v<version>")
    ap.add_argument("--version", default=None, help="覆盖版本号")
    ap.add_argument("--title", default=None)
    ap.add_argument("--notes", default=None, help="Release 说明（短）")
    ap.add_argument("--notes-file", default=None, help="Release 说明（文件）")
    ap.add_argument("--prerelease", action="store_true")
    ap.add_argument("--no-zip", action="store_true",
                    help="不打包 onedir 目录（只传 exe）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只列出计划和直链，不上传")
    args = ap.parse_args()

    os.chdir(BASE)
    return publish(args)


if __name__ == "__main__":
    sys.exit(main())
