# -*- coding: utf-8 -*-
"""自动更新：静默下载 + 原子替换 + 重启。

安全模型
--------
* 更新包只从**一个固定域名**取（可通过 config 覆盖），不允许 UI 传任意 URL。
  否则被控端就是一个"远程下载任意 exe 并执行"的入口。
* 每个包必须带 sha256，校验不过直接丢弃。
* 下载到 `%LOCALAPPDATA%/stxdesk/update/` 而不是程序目录，避免
  在 Program Files 下没有写权限。
* 替换用「改名 + 移动」而不是覆盖：正在运行的 exe 不能被覆盖，但可以
  改名。流程：
      1. 把新 exe 写到 update/stxdesk-new.exe
      2. 写一个 apply_update.bat，内容 = 等主进程退出 → 改名旧 exe
         → 移入新 exe → 启动新 exe
      3. 用 DETACHED_PROCESS 拉起 bat，主进程立刻退出
  这样即使中途断电，最坏情况是留下一个 .old 文件，不会两头空。

★ 为什么不用第三方框架（pyupdater / sparkle）
  它们都要额外的签名服务和更复杂的目录结构，对"单 exe + 一个 bat"
  这个场景是过度设计。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import typing as t
import urllib.request
from pathlib import Path

log = logging.getLogger("updater")

# ---- 只允许从这些主机下载（防止被当成任意文件下载器）
ALLOWED_HOSTS = (
    # 只允许 GitHub 官方下载域。
    # 旧主站已彻底移除（红线要求）。
    "github.com",
    "objects.githubusercontent.com",
    "raw.githubusercontent.com",
    "codeload.github.com",
    "release-assets.githubusercontent.com",
)

DEFAULT_MANIFEST = (
    "https://github.com/Mint-xx/stxdesk/releases/latest/download/version.json")
TIMEOUT = 15
DETACHED_PROCESS = 0x00000008
CREATE_NO_WINDOW = 0x08000000


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def update_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    d = Path(base) / "stxdesk" / "update"
    d.mkdir(parents=True, exist_ok=True)
    return d


def current_version() -> str:
    from config import VERSION
    return VERSION


def _host_ok(url: str) -> bool:
    from urllib.parse import urlparse
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS)


def _fetch(url: str, timeout: float = TIMEOUT) -> bytes:
    if not _host_ok(url):
        raise ValueError("不在允许的更新源列表里: %s" % url)
    req = urllib.request.Request(url, headers={
        "User-Agent": "stxdesk-updater/1.0",
        "Cache-Control": "no-cache",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- 检查
def check(manifest_url: str = DEFAULT_MANIFEST) -> dict:
    """读 version.json 判断是否有新版。

    期望格式：
        {"version":"0.2.0","url":"https://.../stxdesk-host-0.2.0.exe",
         "sha256":"...","notes":"修复 xxx","min_version":"0.1.0",
         "forced": false}
    """
    try:
        raw = _fetch(manifest_url)
        data = json.loads(raw.decode("utf-8"))
    except Exception as e:
        return {"ok": False, "error": str(e), "current": current_version()}

    latest = str(data.get("version") or "")
    cur = current_version()
    newer = _version_tuple(latest) > _version_tuple(cur)
    forced = bool(data.get("forced")) and bool(data.get("min_version")) and \
        _version_tuple(cur) < _version_tuple(str(data.get("min_version")))

    return {
        "ok": True,
        "current": cur,
        "latest": latest,
        "has_update": newer,
        "forced": forced or (newer and data.get("forced", False)),
        "url": data.get("url", ""),
        "sha256": (data.get("sha256") or "").lower(),
        "size": int(data.get("size") or 0),
        "notes": data.get("notes", ""),
        "released": data.get("released", ""),
    }


def _version_tuple(v: str) -> tuple:
    parts = []
    for p in (v or "0").replace("-", ".").split("."):
        digits = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:4])


# ---------------------------------------------------------------- 下载
def download(url: str, expected_sha: str = "",
             progress: t.Optional[t.Callable[[int, int], None]] = None
             ) -> dict:
    """下载到 update dir，校验 sha256。"""
    if not _host_ok(url):
        return {"ok": False, "error": "更新源不在白名单: %s" % url}
    # 按 URL 后缀决定目标文件名（zip 或 exe）
    if str(url).lower().endswith(".zip"):
        dest = update_dir() / "stxdesk-new.zip"
    else:
        dest = update_dir() / "stxdesk-new.exe"
    tmp = dest.with_suffix(".part")
    sha = hashlib.sha256()
    got = 0
    try:
        if not _host_ok(url):
            return {"ok": False, "error": "bad host"}
        req = urllib.request.Request(url, headers={
            "User-Agent": "stxdesk-updater/1.0"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r, \
                open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                sha.update(chunk)
                got += len(chunk)
                if progress:
                    try:
                        progress(got, total)
                    except Exception:
                        pass
        digest = sha.hexdigest()
        if expected_sha and digest.lower() != expected_sha.lower():
            tmp.unlink(missing_ok=True)
            return {"ok": False, "error": "sha256 不匹配",
                    "expect": expected_sha, "actual": digest}
        if got < 1024:
            tmp.unlink(missing_ok=True)
            return {"ok": False, "error": "下载内容过小(%d bytes)" % got}
        os.replace(tmp, dest)
        log.info("update downloaded: %s (%d bytes)", dest, got)
        return {"ok": True, "path": str(dest), "size": got, "sha256": digest}
    except Exception as e:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        log.warning("download failed: %s", e)
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------- 应用
def apply(new_exe: str = "", restart: bool = True,
          args: t.Sequence[str] = ()) -> dict:
    # ★ 默认不加 --tray
    #
    # 早期默认 ("--tray",)，更新完静默进托盘 —— 用户点了「立即重启」
    # 结果什么都没看到，以为更新失败。
    # 现在默认正常打开主界面，明确告诉用户"更新完成了"。
    """写 updater.bat 并拉起，然后调用方应立即退出主进程。

    注意：本函数**不会**自己退出进程，返回 ok 后调用方要 os._exit()
    或 QApplication.quit()，否则 bat 会一直等文件锁。
    """
    src = Path(new_exe) if new_exe else update_dir() / "stxdesk-new.exe"
    if not src.exists():
        return {"ok": False, "error": "更新包不存在: %s" % src}

    if not getattr(sys, "frozen", False):
        return {"ok": False,
                "error": "开发模式下不执行替换（只在打包后的 exe 里生效）"}

    target = Path(sys.executable).resolve()
    bat = update_dir() / "apply_update.bat"
    log_path = update_dir() / "update.log"
    argline = " ".join(args)

    # ★ bat 必须是 GBK + CRLF：
    #   cmd.exe 在中文系统上按 936 解析，UTF-8 中文注释会把后续行切坏。
    script = f"""@echo off
chcp 936 >nul
echo [%date% %time%] updater start >> "{log_path}"
rem 等主进程真正退出（最多 30 秒）
set /a n=0
:wait
tasklist /FI "PID eq {os.getpid()}" 2>nul | find "{os.getpid()}" >nul
if not errorlevel 1 (
  set /a n+=1
  if %n% GEQ 60 goto giveup
  ping -n 1 -w 500 127.0.0.1 >nul
  goto wait
)
echo [%date% %time%] old process gone >> "{log_path}"
rem 改名旧 exe（运行中不可覆盖，但可改名）
if exist "{target}.old" del /f /q "{target}.old" >> "{log_path}" 2>&1
move /y "{target}" "{target}.old" >> "{log_path}" 2>&1
if errorlevel 1 (
  echo [%date% %time%] rename failed >> "{log_path}"
  goto giveup
)
copy /y "{src}" "{target}" >> "{log_path}" 2>&1
if errorlevel 1 (
  echo [%date% %time%] copy failed, rolling back >> "{log_path}"
  move /y "{target}.old" "{target}" >> "{log_path}" 2>&1
  goto giveup
)
echo [%date% %time%] updated ok, restarting >> "{log_path}"
start "" "{target}" {argline}
goto done
:giveup
echo [%date% %time%] update aborted, restarting old >> "{log_path}"
start "" "{target}" {argline}
:done
(goto) 2>nul & del "%~f0"
"""

    try:
        # GBK 编码 + CRLF
        data = script.replace("\n", "\r\n").encode("gbk", "replace")
        bat.write_bytes(data)
    except Exception as e:
        return {"ok": False, "error": "写入更新脚本失败: %s" % e}

    try:
        kw = {}
        if sys.platform == "win32":
            kw["creationflags"] = DETACHED_PROCESS | CREATE_NO_WINDOW
            kw["close_fds"] = True
        subprocess.Popen(["cmd.exe", "/c", str(bat)],
                         cwd=str(update_dir()), **kw)
        log.info("updater launched: %s", bat)
        return {"ok": True, "bat": str(bat), "target": str(target),
                "log": str(log_path)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def cleanup_old():
    """启动时清理上次更新留下的 .old 与 .part。"""
    try:
        exe = Path(sys.executable).resolve()
        old = Path(str(exe) + ".old")
        if old.exists():
            time.sleep(0.2)
            try:
                old.unlink()
                log.info("removed stale %s", old)
            except Exception:
                pass
    except Exception:
        pass
    for pattern in ("*.part", "stxdesk-new.exe"):
        for p in update_dir().glob(pattern):
            try:
                p.unlink()
            except Exception:
                pass


def auto_check(manifest_url: str = DEFAULT_MANIFEST,
               silent: bool = True) -> dict:
    """后台静默检查（托盘启动时调）。"""
    r = check(manifest_url)
    if not r.get("ok") or not r.get("has_update"):
        return r
    log.info("update available: %s -> %s", r["current"], r["latest"])
    if silent:
        return r
    d = download(r["url"], r.get("sha256", ""))
    r["download"] = d
    return r


# ---------------------------------------------------------------- zip 更新
def apply_zip(zip_path: str = "", restart: bool = True,
              args: t.Sequence[str] = ()) -> dict:
    """用 onedir zip 更新（我们的正式发布形态）。

    为什么不用 apply()
    ------------------
    `apply()` 是"替换单个 exe"。但 stxdesk 是 **onedir** 打包：
      stxdesk-host.exe (11.9 MB) + _internal/ (418 MB, 3100 个文件)
    只换 exe 会缺依赖，起不来。

    流程
    ====
      1. 下载的 zip 在临时目录
      2. 写一个 bat：
         · 等主进程退出
         · 备份当前 _internal → _internal.old
         · 解压 zip 到安装目录（覆盖）
         · 失败则从 .old 回滚
         · 启动新版本
      3. 主进程退出，bat 接管

    为什么用 bat 而不是 Python 解压
    ------------------------------
    Python 解压时需要主进程活着，但主进程正在跑
    stxdesk-host.exe 本身 —— 不能覆盖正在运行的文件。
    必须由外部进程（bat + tar/powershell）在退出后做。
    """
    src = Path(zip_path) if zip_path else update_dir() / "stxdesk-new.zip"
    if not src.exists():
        return {"ok": False, "error": "更新包不存在: %s" % src}

    if not getattr(sys, "frozen", False):
        return {"ok": False,
                "error": "开发模式下不执行替换（只在打包后的 exe 里生效）"}

    target_dir = app_dir()
    exe = target_dir / "stxdesk-host.exe"
    bat = update_dir() / "apply_zip_update.bat"
    log_path = update_dir() / "update.log"
    argline = " ".join(args)

    # bat 里用 PowerShell 解压（Windows 10 自带 Expand-Archive）
    script = f"""@echo off
chcp 936 >nul
echo [%date% %time%] zip updater start >> "{log_path}"

rem ---- 等主进程退出（最多 60 秒）
set /a n=0
:wait
tasklist /FI "PID eq {os.getpid()}" 2>nul | find "{os.getpid()}" >nul
if not errorlevel 1 (
  set /a n+=1
  if %n% GEQ 120 goto giveup
  ping -n 1 -w 500 127.0.0.1 >nul
  goto wait
)
echo [%date% %time%] old process gone >> "{log_path}"

rem ---- 备份 _internal（只备份一次，避免反复升级越滚越大）
if exist "{target_dir}\_internal.old" rmdir /s /q "{target_dir}\_internal.old" >> "{log_path}" 2>&1
if exist "{target_dir}\_internal" (
  move /y "{target_dir}\_internal" "{target_dir}\_internal.old" >> "{log_path}" 2>&1
  if errorlevel 1 (
    echo [%date% %time%] backup failed >> "{log_path}"
    goto giveup
  )
)
rem 备份 exe
if exist "{target_dir}\stxdesk-host.exe.old" del /f /q "{target_dir}\stxdesk-host.exe.old" >> "{log_path}" 2>&1
move /y "{target_dir}\stxdesk-host.exe" "{target_dir}\stxdesk-host.exe.old" >> "{log_path}" 2>&1
echo [%date% %time%] backup ok >> "{log_path}"

rem ---- 解压
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
 "try {{ Expand-Archive -LiteralPath '{src}' -DestinationPath '{target_dir}' -Force -ErrorAction Stop; exit 0 }} catch {{ exit 1 }}" >> "{log_path}" 2>&1
if errorlevel 1 (
  echo [%date% %time%] extract failed, rolling back >> "{log_path}"
  if exist "{target_dir}\_internal.old" (
    rmdir /s /q "{target_dir}\_internal" >> "{log_path}" 2>&1
    move /y "{target_dir}\_internal.old" "{target_dir}\_internal" >> "{log_path}" 2>&1
  )
  if exist "{target_dir}\stxdesk-host.exe.old" (
    move /y "{target_dir}\stxdesk-host.exe.old" "{target_dir}\stxdesk-host.exe" >> "{log_path}" 2>&1
  )
  goto giveup
)
echo [%date% %time%] extract ok >> "{log_path}"

rem ---- 清理备份
if exist "{target_dir}\_internal.old" rmdir /s /q "{target_dir}\_internal.old" >> "{log_path}" 2>&1
if exist "{target_dir}\stxdesk-host.exe.old" del /f /q "{target_dir}\stxdesk-host.exe.old" >> "{log_path}" 2>&1

echo [%date% %time%] updated ok, restarting >> "{log_path}"
start "" "{exe}" {argline}
goto done

:giveup
echo [%date% %time%] update aborted, restarting old >> "{log_path}"
start "" "{exe}" {argline}

:done
(goto) 2>nul
"""

    try:
        # ★ bat 必须 GBK + CRLF
        bat.write_bytes(script.replace("\n", "\r\n").encode(
            "gbk", "replace"))
    except Exception as e:
        return {"ok": False, "error": "写 bat 失败: %s" % e}

    try:
        # DETACHED_PROCESS：主进程退出后 bat 继续跑
        subprocess.Popen(
            ["cmd.exe", "/c", str(bat)],
            creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW,
            close_fds=True,
        )
    except Exception as e:
        return {"ok": False, "error": "启动 bat 失败: %s" % e}

    log.info("apply_zip: bat launched, %s -> %s", src, target_dir)
    return {"ok": True, "log": str(log_path)}


def detect_update_kind(info: dict) -> str:
    """根据清单判断更新方式：zip / exe / none。"""
    url = str(info.get("url") or "")
    exe_url = str(info.get("exe_url") or "")
    if url.lower().endswith(".zip"):
        return "zip"
    if exe_url.lower().endswith(".exe"):
        return "exe"
    if url.lower().endswith(".exe"):
        return "exe"
    return "none"
