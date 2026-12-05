# -*- coding: utf-8 -*-
"""生成自解压安装包（不依赖 Inno Setup）。

为什么需要这个
==============
Inno Setup 在这台机器上无法工作（最小复现也失败：rc=1、不生成日志、
不创建目录）。排查排除了脚本、权限、路径、包大小、杀软等因素，
`/?` 能正常响应但任何安装流程都失败。

本脚本用「ZIP + 自解压 PowerShell 引导」替代 Inno：
    stxdesk-Setup.exe = 7z SFX 或 内嵌 zip 的 PS1 引导

产出两种形态
============
1. `stxdesk-Setup.exe` —— 单文件自解压（用 IExpress 或 7z SFX）
2. `install.cmd` + `payload.zip` —— 双文件免安装方案（最稳）

推荐 2 作为主方案：**完全不需要任何安装器框架**，双击 install.cmd
就能部署，且所有逻辑可见可审计。

安装逻辑（等价于 Inno 的 setup.iss）
====================================
    · 解压到 D:\\stxdesk（D 盘不存在则用 %LOCALAPPDATA%\\Programs\\stxdesk）
    · ★ 如果目标已存在 data\\config.json，绝不覆盖 → 设备号/PIN 保留
    · 创建桌面快捷方式（可选，问用户）
    · 写开机自启注册表（可选）
    · 添加防火墙规则（可选，需管理员，失败则提示）
    · 注册卸载项（控制面板可见）
    · 生成 uninstall.cmd

用法
====
    python scripts/make_installer.py
    python scripts/make_installer.py --no-exe      # 只出 install.cmd + zip
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
ROOT = BASE.parent
DIST = BASE / "dist"
HOST_DIR = DIST / "stxdesk-host"
OUT = ROOT / "dist-release"
APP_NAME = "stxdesk"
APP_EXE = "stxdesk-host.exe"

VERSION = "0.1.0"
try:
    sys.path.insert(0, str(BASE))
    from config import VERSION as _V
    VERSION = _V
except Exception:
    pass


def log(msg: str):
    print("[installer] %s" % msg)


def warn(msg: str):
    print("[installer] ⚠ %s" % msg)


# ---------------------------------------------------------------- 打包 payload
def build_payload() -> Path | None:
    """把 onedir 目录打成 payload.zip。

    ★ 必须排除运行时生成的文件：
      · data/config.json  —— 里面有开发机的 device_id / pin。
        打进去会覆盖用户的设备号，导致所有控制端失联。
      · data/logs/*       —— 无意义的旧日志
      · __pycache__/*     —— 编译缓存，占空间且可能版本不符

    只保留 data/assets/layout.json（默认布局模板），
    用户首次启动时 layout.py 会自动从它 seed 一份到 data/assets/。
    """
    if not (HOST_DIR / APP_EXE).exists():
        warn("未找到 %s，先跑 PyInstaller" % (HOST_DIR / APP_EXE))
        return None

    OUT.mkdir(parents=True, exist_ok=True)
    zp = OUT / "payload.zip"

    # 需要排除的相对路径前缀
    EXCLUDE_PREFIX = (
        "data/config.json",
        "data/logs/",
        "__pycache__/",
    )
    EXCLUDE_SUFFIX = (".pyc", ".pyo", ".log")

    log("打包 %s -> %s" % (HOST_DIR.name, zp.name))
    t0 = time.time()
    try:
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=6) as z:
            count = 0
            raw = 0
            skipped = 0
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

        # ---- 确保默认布局在包里（用户首次启动会用）
        layout = BASE / "assets" / "layout.json"
        if layout.exists():
            with zipfile.ZipFile(zp, "a", zipfile.ZIP_DEFLATED) as z:
                if "data/assets/layout.json" not in z.namelist():
                    z.write(layout, "data/assets/layout.json")
                    log("  补入默认布局 data/assets/layout.json")

        log("  %d 文件 %.1f MB -> %.1f MB (%.0fs, 跳过 %d)"
            % (count, raw / 1024 / 1024, zp.stat().st_size / 1024 / 1024,
               time.time() - t0, skipped))
        return zp
    except Exception as e:
        warn("打包失败：%s" % e)
        return None


# ---------------------------------------------------------------- 安装脚本
INSTALL_PS1 = r'''# ==================================================================
# stxdesk 安装脚本
#
# 由 make_installer.py 生成。双击 install.cmd 会以管理员以外的身份运行此脚本。
#
# ★ 核心原则：绝不覆盖用户已有的 data\config.json
#   那是设备号与访问码。覆盖了用户所有控制端都要重新配对。
# ==================================================================

param(
    [switch]$Silent,        # 静默：不弹任何对话框
    [switch]$NoShortcut,    # 不创建桌面快捷方式
    [switch]$NoStartup,     # 不设开机自启
    [switch]$NoFirewall,    # 不加防火墙规则
    [string]$TargetDir = ""
)

$ErrorActionPreference = "Stop"
$AppName  = "stxdesk"
$AppExe   = "stxdesk-host.exe"
$Version  = "__VERSION__"
$Here     = Split-Path -Parent $MyInvocation.MyCommand.Definition

function Say($msg) { if (-not $Silent) { Write-Host $msg } }
function Fail($msg) {
    Write-Host "安装失败：$msg" -ForegroundColor Red
    if (-not $Silent) { Read-Host "按回车退出" | Out-Null }
    exit 1
}

# ---------------------------------------------------------------- 选目录
function Choose-Target {
    param([string]$Prefer)
    if ($Prefer -ne "") { return $Prefer }
    # 优先 D 盘（用户要求），但必须是可写的
    if (Test-Path "D:\") {
        $cand = "D:\$AppName"
        try {
            if (-not (Test-Path $cand)) { New-Item -ItemType Directory -Path $cand -Force | Out-Null }
            $probe = Join-Path $cand ".w"
            Set-Content -Path $probe -Value "x" -ErrorAction Stop
            Remove-Item $probe -Force
            return $cand
        } catch {
            Say "D 盘不可写，改用用户目录"
        }
    }
    $fallback = Join-Path $env:LOCALAPPDATA "Programs\$AppName"
    New-Item -ItemType Directory -Path $fallback -Force | Out-Null
    return $fallback
}

$Target = Choose-Target -Prefer $TargetDir
Say "安装到：$Target"

# ---------------------------------------------------------------- 保留旧配置
$OldConfig = Join-Path $Target "data\config.json"
$KeepConfig = $false
$BackupConfig = $null
if (Test-Path $OldConfig) {
    $KeepConfig = $true
    $BackupConfig = Join-Path $env:TEMP "stxdesk-config-backup.json"
    Copy-Item $OldConfig $BackupConfig -Force
    Say "检测到已有配置，将保留设备号与访问码"
}

# ---------------------------------------------------------------- 停掉旧进程
$running = Get-Process -Name ($AppExe -replace '\.exe$','') -ErrorAction SilentlyContinue
if ($running) {
    Say "关闭正在运行的 stxdesk…"
    $running | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
}

# ---------------------------------------------------------------- 解压
$Zip = Join-Path $Here "payload.zip"
if (-not (Test-Path $Zip)) { Fail "找不到 payload.zip（应与 install.cmd 同目录）" }

Say "解压文件…"
try {
    Expand-Archive -Path $Zip -DestinationPath $Target -Force -ErrorAction Stop
} catch {
    Fail "解压失败：$($_.Exception.Message)"
}

# ---------------------------------------------------------------- 恢复配置
if ($KeepConfig -and (Test-Path $BackupConfig)) {
    $dataDir = Join-Path $Target "data"
    if (-not (Test-Path $dataDir)) { New-Item -ItemType Directory -Path $dataDir -Force | Out-Null }
    Copy-Item $BackupConfig $OldConfig -Force
    Remove-Item $BackupConfig -Force
    Say "✓ 已保留原有设备号与访问码"
}

# ---------------------------------------------------------------- 快捷方式
function New-Shortcut {
    param($Path, $TargetPath, $Args, $Desc)
    # ★ 必须用显式变量名，不能依赖 $ws 的隐式传递；
    #   WScript.Shell 的 COM 对象在某些 Session 下 CreateShortcut 会静默失败，
    #   所以每一步都 try/catch 并回写结果。
    $ws = New-Object -ComObject WScript.Shell
    $sc = $ws.CreateShortcut($Path)
    $sc.TargetPath = $TargetPath
    if ($Args -ne "") { $sc.Arguments = $Args }
    $sc.Description = $Desc
    $sc.WorkingDirectory = (Split-Path -Parent $TargetPath)
    $sc.IconLocation = "$TargetPath,0"
    $sc.Save()
    return (Test-Path $Path)
}

$ExePath = Join-Path $Target $AppExe
if (-not $NoShortcut) {
    # 桌面
    try {
        $desktop = [Environment]::GetFolderPath("Desktop")
        if ([string]::IsNullOrEmpty($desktop)) {
            $desktop = Join-Path $env:USERPROFILE "Desktop"
        }
        $lnk = Join-Path $desktop "$AppName.lnk"
        $ok = New-Shortcut -Path $lnk -TargetPath $ExePath -Args "" `
                           -Desc "stxdesk 远程控制"
        if ($ok) { Say "✓ 桌面快捷方式" }
        else { Say "桌面快捷方式未生成（$desktop 可能不存在）" }
    } catch {
        Say "桌面快捷方式失败：$($_.Exception.Message)"
    }
}

# 开始菜单
try {
    $sm = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\$AppName"
    if (-not (Test-Path $sm)) { New-Item -ItemType Directory -Path $sm -Force | Out-Null }
    $n = 0
    if (New-Shortcut -Path (Join-Path $sm "$AppName.lnk") `
                     -TargetPath $ExePath -Args "" -Desc "stxdesk 远程控制") { $n++ }
    if (New-Shortcut -Path (Join-Path $sm "查看接入码.lnk") `
                     -TargetPath $ExePath -Args "--show-code" -Desc "查看设备号与访问码") { $n++ }
    if (New-Shortcut -Path (Join-Path $sm "运行自检.lnk") `
                     -TargetPath $ExePath -Args "--diagnose" -Desc "全链路自检") { $n++ }
    Say "✓ 开始菜单（$n 个快捷方式）"
} catch {
    Say "开始菜单失败：$($_.Exception.Message)"
}

# ---------------------------------------------------------------- 开机自启
if (-not $NoStartup) {
    try {
        $runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
        if (-not (Test-Path $runKey)) { New-Item -Path $runKey -Force | Out-Null }
        # ★ --silent 让启动完全静默
        Set-ItemProperty -Path $runKey -Name $AppName `
            -Value "`"$ExePath`" --tray --silent"
        Say "✓ 开机自启（静默）"
    } catch {
        Say "开机自启设置失败：$($_.Exception.Message)"
    }
}

# ---------------------------------------------------------------- 防火墙
if (-not $NoFirewall) {
    $isAdmin = ([Security.Principal.WindowsPrincipal] `
        [Security.Principal.WindowsIdentity]::GetCurrent()
    ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($isAdmin) {
        try {
            & netsh advfirewall firewall add rule name="stxdesk" dir=in `
                action=allow "program=$ExePath" enable=yes profile=any | Out-Null
            & netsh advfirewall firewall add rule name="stxdesk-TCP-8443" dir=in `
                action=allow protocol=TCP localport=8443 | Out-Null
            & netsh advfirewall firewall add rule name="stxdesk-UDP-8443" dir=in `
                action=allow protocol=UDP localport=8443 | Out-Null
            Say "✓ 防火墙规则"
        } catch {
            Say "防火墙规则添加失败"
        }
    } else {
        Say "（未提权，跳过防火墙。首次连接时 Windows 会弹窗，选「允许」即可；"
        Say "  或以管理员身份重新运行 install.cmd）"
    }
}

# ---------------------------------------------------------------- 卸载项
try {
    $uninst = Join-Path $Target "uninstall.cmd"
    $lines = @(
        "@echo off",
        "chcp 65001 >nul",
        "echo 正在卸载 stxdesk…",
        "taskkill /F /IM $AppExe 2>nul",
        "reg delete `"HKCU\Software\Microsoft\Windows\CurrentVersion\Run`" /v $AppName /f 2>nul",
        "netsh advfirewall firewall delete rule name=`"stxdesk`" >nul 2>&1",
        "netsh advfirewall firewall delete rule name=`"stxdesk-TCP-8443`" >nul 2>&1",
        "netsh advfirewall firewall delete rule name=`"stxdesk-UDP-8443`" >nul 2>&1",
        "del `"$([Environment]::GetFolderPath('Desktop'))\$AppName.lnk`" 2>nul",
        "rmdir /S /Q `"$env:APPDATA\Microsoft\Windows\Start Menu\Programs\$AppName`" 2>nul",
        "echo 保留配置目录：$Target\data",
        "echo 如需彻底删除，请手动删除：$Target",
        "echo.",
        "pause"
    )
    # ★ 用 GBK 写，cmd 在中文系统按 936 解析
    $enc = [System.Text.Encoding]::GetEncoding(936)
    [System.IO.File]::WriteAllLines($uninst, $lines, $enc)
    Say "✓ 卸载脚本：$uninst"
} catch {
    Say "卸载脚本生成失败"
}

$regPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\stxdesk"
try {
    if (-not (Test-Path $regPath)) { New-Item -Path $regPath -Force | Out-Null }
    Set-ItemProperty -Path $regPath -Name "DisplayName"     -Value "stxdesk"
    Set-ItemProperty -Path $regPath -Name "DisplayVersion"  -Value $Version
    Set-ItemProperty -Path $regPath -Name "InstallLocation" -Value $Target
    Set-ItemProperty -Path $regPath -Name "UninstallString" -Value "`"$Target\uninstall.cmd`""
    Set-ItemProperty -Path $regPath -Name "DisplayIcon"     -Value $ExePath
    Set-ItemProperty -Path $regPath -Name "Publisher"       -Value "Mint-xx"
    Set-ItemProperty -Path $regPath -Name "NoModify"        -Value 1 -Type DWord
    Set-ItemProperty -Path $regPath -Name "NoRepair"        -Value 1 -Type DWord
    Say "✓ 已注册到「应用和功能」"
} catch {
    Say "卸载项注册失败（不影响使用）"
}

# ---------------------------------------------------------------- 完成
Say ""
Say "=============================================="
Say " stxdesk v$Version 安装完成"
Say "=============================================="

# 显示设备号（如果已有配置）
$cfg = Join-Path $Target "data\config.json"
if (Test-Path $cfg) {
    try {
        $j = Get-Content $cfg -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($j.device_id) {
            Say " 设备号 : $($j.device_id)"
            Say " 访问码 : $($j.pin)"
        }
    } catch { }
} else {
    Say " 首次启动会生成设备号与访问码"
}
Say " 安装位置：$Target"
Say "=============================================="
Say ""

if (-not $Silent) {
    $ans = Read-Host "现在启动 stxdesk？(Y/n)"
    if ($ans -eq "" -or $ans -match "^[Yy]") {
        Start-Process -FilePath $ExePath
    }
}
'''


INSTALL_CMD = r'''@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem ==================================================================
rem stxdesk 安装入口
rem
rem ★ 为什么用 cmd 包一层 PowerShell：
rem   · 双击 .ps1 在默认策略下会被拦（"无法加载文件，因为在此系统上
rem     禁止运行脚本"）
rem   · 用 powershell -ExecutionPolicy Bypass -File 绕过，且不用改
rem     系统全局策略
rem   · cmd 还能在出错时 pause 住窗口，用户看得到原因
rem
rem ★ 参数传递为什么这么写：
rem   PowerShell 的 -File 模式不支持把参数名直接拼在引号后面，
rem   必须分成独立 token。用 "%~1" "%~2" "%~3"... 逐个转发，
rem   否则 -TargetDir "xxx" 会被当成一个字符串丢掉（实测踩过）。
rem ==================================================================

set "PS1=%~dp0install.ps1"

if /i "%~1"=="/SILENT" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%PS1%" -Silent %2 %3 %4 %5
    exit /b %ERRORLEVEL%
)

rem ==================================================================
rem 首次运行提示：未签名 exe 会被 SmartScreen 拦
rem
rem 这段提示放在最前面 —— 它比「是否管理员」更常见。
rem 用户看不到解释就会直接关掉窗口，然后以为程序坏了。
rem 用 .installed_once 标记文件，只提示一次。
rem ==================================================================
if not exist "%~dp0.installed_once" (
    echo.
    echo  ============================================================
    echo   stxdesk - 开源个人项目，无商业代码签名证书
    echo  ============================================================
    echo.
    echo   如果刚才 Windows 提示「已保护你的电脑」：
    echo     点「更多信息」然后点「仍要运行」即可。
    echo.
    echo   如果被杀毒软件拦截：
    echo     把安装目录加入白名单，或临时关闭实时防护。
    echo     （远控软件需要注入键鼠、抓屏、开机自启，
    echo       这三件事本来就容易被误判）
    echo.
    echo   详细说明见同目录「安装说明.txt」。
    echo.
    echo  ============================================================
    echo.
    echo done> "%~dp0.installed_once"
    timeout /t 4 >nul
)

rem 检测是否有管理员权限
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo.
    echo  提示：当前不是管理员权限。
    echo        可以正常安装，但"添加防火墙规则"会被跳过。
    echo        如需完整安装，请右键此文件 -^> 以管理员身份运行。
    echo.
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%PS1%" %*
set RC=%ERRORLEVEL%
if %RC% neq 0 (
    echo.
    echo 安装未成功完成（退出码 %RC%）。
    pause
)
exit /b %RC%
'''


UNINSTALL_CMD_FALLBACK = r'''@echo off
chcp 65001 >nul
echo 正在卸载 stxdesk...
taskkill /F /IM stxdesk-host.exe 2>nul
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v stxdesk /f 2>nul
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\stxdesk" /f 2>nul
netsh advfirewall firewall delete rule name="stxdesk" >nul 2>&1
netsh advfirewall firewall delete rule name="stxdesk-TCP-8443" >nul 2>&1
netsh advfirewall firewall delete rule name="stxdesk-UDP-8443" >nul 2>&1
echo.
echo 已清除自启、防火墙规则、卸载项。
echo 请手动删除安装目录（其中的 data\ 含设备号）。
echo.
pause
'''


def write_installer_scripts(out_dir: Path) -> bool:
    out_dir.mkdir(parents=True, exist_ok=True)

    ps1 = out_dir / "install.ps1"
    cmd = out_dir / "install.cmd"
    un = out_dir / "uninstall.cmd"

    # PowerShell 脚本必须 UTF-8 with BOM，否则 PS 5.1 按 ANSI 解析中文会乱
    ps1_content = INSTALL_PS1.replace("__VERSION__", VERSION)
    ps1.write_text(ps1_content, encoding="utf-8-sig")

    # cmd 必须 GBK + CRLF
    try:
        cmd.write_bytes(
            INSTALL_CMD.replace("\n", "\r\n").encode("gbk", "replace"))
    except Exception:
        cmd.write_text(INSTALL_CMD, encoding="utf-8")
    try:
        un.write_bytes(
            UNINSTALL_CMD_FALLBACK.replace("\n", "\r\n").encode("gbk", "replace"))
    except Exception:
        un.write_text(UNINSTALL_CMD_FALLBACK, encoding="utf-8")

    log("生成 install.ps1 / install.cmd / uninstall.cmd")
    return True


# ---------------------------------------------------------------- 自解压 exe
def try_make_sfx(payload: Path, out_exe: Path) -> bool:
    """尝试用 7z SFX 做单文件 exe。

    没有 7-Zip 时跳过 —— 双文件方案（install.cmd + payload.zip）
    功能完全等价，只是用户要解压一次。
    """
    seven = None
    for p in (r"C:\Program Files\7-Zip\7z.exe",
              r"C:\Program Files (x86)\7-Zip\7z.exe"):
        if Path(p).exists():
            seven = p
            break
    if seven is None:
        warn("未装 7-Zip，跳过单文件 exe（双文件方案已足够）")
        return False

    sfx_module = Path(seven).parent / "7z.sfx"
    if not sfx_module.exists():
        warn("找不到 7z.sfx，跳过")
        return False

    tmp = Path(os.environ.get("TEMP", ".")) / "stxdesk-sfx"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)

    # 把 install.cmd/ps1 + payload 一起打进去
    work = tmp / "payload"
    work.mkdir(exist_ok=True)
    for name in ("install.cmd", "install.ps1", "uninstall.cmd"):
        src = OUT / name
        if src.exists():
            shutil.copy2(src, work / name)
    shutil.copy2(payload, work / "payload.zip")

    archive = tmp / "inner.7z"
    rc = subprocess.run([seven, "a", "-t7z", "-mx=5", str(archive),
                         str(work / "*")], capture_output=True)
    if rc.returncode != 0:
        warn("7z 打包失败")
        return False

    # 拼接：sfx模块 + 配置 + 7z包
    config = tmp / "config.txt"
    config.write_text(
        ";!@Install@!UTF-8!\r\n"
        'Title="stxdesk 安装"\r\n'
        'RunProgram="install.cmd"\r\n'
        ";!@InstallEnd@!\r\n",
        encoding="utf-8",
    )
    try:
        with open(out_exe, "wb") as out:
            out.write(sfx_module.read_bytes())
            out.write(config.read_bytes())
            out.write(archive.read_bytes())
        log("单文件 exe: %s (%.1f MB)"
            % (out_exe.name, out_exe.stat().st_size / 1024 / 1024))
        return True
    except Exception as e:
        warn("SFX 拼接失败：%s" % e)
        return False


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="生成 stxdesk 安装包")
    ap.add_argument("--no-exe", action="store_true",
                    help="只出 install.cmd + payload.zip（不出单文件 exe）")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)

    log("stxdesk v%s 安装包生成" % VERSION)

    payload = build_payload()
    if payload is None:
        return 1

    if not write_installer_scripts(OUT):
        return 1

    if not args.no_exe:
        try_make_sfx(payload, OUT / "stxdesk-Setup.exe")

    # ---- 汇总
    log("")
    log("=" * 62)
    log(" 产物目录：%s" % OUT)
    for f in sorted(OUT.glob("*")):
        if f.is_file() and f.suffix in (".exe", ".zip", ".cmd", ".ps1"):
            log("  %-28s %8.1f MB"
                % (f.name, f.stat().st_size / 1024 / 1024))
    log("=" * 62)
    log("")
    log("安装方式（任选一）：")
    log("  A) 双击 install.cmd           —— 需要有 payload.zip 在旁边")
    log("  B) 双击 stxdesk-Setup.exe     —— 单文件（需 7-Zip 才能生成）")
    log("")
    log("静默安装： install.cmd /SILENT")
    log("自定义目录： install.cmd -TargetDir \"E:\\apps\\stxdesk\"")
    return 0


if __name__ == "__main__":
    sys.exit(main())
