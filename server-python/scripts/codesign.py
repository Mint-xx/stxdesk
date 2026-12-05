# -*- coding: utf-8 -*-
"""给 stxdesk 的 exe / 安装器做自签名（不需要 Windows SDK）。

为什么自签名有用
================
用户双击未签名的 exe 时，SmartScreen 显示「未知发布者」，
点「更多信息」才能看到「仍要运行」。自签名后至少显示：

    发布者：Mint-xx

虽然自签证书不被系统信任链承认（仍会有一次 UAC/SmartScreen 提示），
但「发布者」一栏有名字，用户心理上更容易接受 —— 这比
「未知发布者」的观感好得多。

更重要的是：**这能证明 exe 从发布后没被人改过**。
用户如果从别处拿到同名 exe，签名指纹对不上就是假的。

技术路线
========
没有 signtool（Windows SDK）时用 .NET 的 SignedCms：

    · New-SelfSignedCertificate 生成代码签名证书（PowerShell 原生命令）
    · 导出为 .pfx（带私钥）+ .cer（公钥，给用户导入用）
    · 用 [System.Security.Cryptography.Pkcs.SignedCms] 做 PE 签名

PE 签名需要 Authenticode 结构，.NET 没有直接 API 写 PE 头。
所以这里分两步：
  1) 生成证书（本脚本负责，任何时候都能跑）
  2) 有 signtool 时调用它签名；没有就给出明确的安装指引

用法
====
    python scripts/codesign.py --make-cert        # 只生成证书
    python scripts/codesign.py --sign FILE...     # 签名（需 signtool）
    python scripts/codesign.py --info             # 查看证书与签名状态
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent          # server-python/
ROOT = BASE.parent
CERT_DIR = BASE / "certs"
PFX = CERT_DIR / "stxdesk-codesign.pfx"
CER = CERT_DIR / "stxdesk-codesign.cer"

SUBJECT = "CN=Mint-xx, O=stxdesk, OU=Remote Desktop, C=CN"
PASSWORD = "StxDesk-Sign-2026"      # 仅本地使用，不进版本控制
CREATE_NO_WINDOW = 0x08000000

# signtool 的常见位置（Windows SDK / VS）
SIGNTOOL_CANDIDATES = [
    r"C:\Program Files (x86)\Windows Kits\10\bin\10.0.22621.0\x64\signtool.exe",
    r"C:\Program Files (x86)\Windows Kits\10\bin\10.0.19041.0\x64\signtool.exe",
    r"C:\Program Files (x86)\Windows Kits\10\bin\x64\signtool.exe",
    r"C:\Program Files\Windows Kits\10\bin\x64\signtool.exe",
]


def log(m):
    print("[codesign] %s" % m)


def warn(m):
    print("[codesign] ⚠ %s" % m)


def find_signtool() -> str | None:
    p = shutil.which("signtool")
    if p:
        return p
    for c in SIGNTOOL_CANDIDATES:
        if Path(c).exists():
            return c
    # 递归找一下 SDK 目录
    for base in (r"C:\Program Files (x86)\Windows Kits\10\bin",
                 r"C:\Program Files\Windows Kits\10\bin"):
        if not os.path.isdir(base):
            continue
        for dp, _dns, fns in os.walk(base):
            if "signtool.exe" in fns and "x64" in dp:
                return os.path.join(dp, "signtool.exe")
    return None


def find_makeappx() -> str | None:
    return shutil.which("makeappx")


# ---------------------------------------------------------------- 生成证书
def make_cert(force: bool = False) -> bool:
    """用 PowerShell New-SelfSignedCertificate 生成代码签名证书。"""
    CERT_DIR.mkdir(parents=True, exist_ok=True)

    if PFX.exists() and not force:
        log("证书已存在：%s（加 --force 重新生成）" % PFX)
        return True

    ps = r'''
$ErrorActionPreference = "Stop"
$certDir = "%s"
$pfx = "%s"
$cer = "%s"
$pwdPlain = "%s"

# 已有同名证书先删掉，避免多份混淆
Get-ChildItem Cert:\CurrentUser\My |
    Where-Object { $_.Subject -like "*CN=Mint-xx*" } |
    ForEach-Object { Remove-Item $_.PSPath -Force -ErrorAction SilentlyContinue }

$cert = New-SelfSignedCertificate `
    -Type CodeSigningCert `
    -Subject "%s" `
    -KeyUsage DigitalSignature `
    -KeyExportPolicy Exportable `
    -NotAfter (Get-Date).AddYears(10) `
    -CertStoreLocation Cert:\CurrentUser\My `
    -TextExtension @("2.5.29.37={text}1.3.6.1.5.5.7.3.3")

if (-not $cert) { throw "证书创建失败" }

$pwd = ConvertTo-SecureString -String $pwdPlain -Force -AsPlainText

# 导出 pfx（带私钥，用于签名）
Export-PfxCertificate -Cert $cert -FilePath $pfx -Password $pwd | Out-Null
# 导出 cer（公钥，给用户导入信任）
Export-Certificate -Cert $cert -FilePath $cer | Out-Null

Write-Host "OK"
Write-Host "Thumbprint: $($cert.Thumbprint)"
Write-Host "Subject:    $($cert.Subject)"
'''  % (str(CERT_DIR), str(PFX), str(CER), PASSWORD, SUBJECT)

    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-Command", ps],
            capture_output=True, timeout=120,
            creationflags=CREATE_NO_WINDOW)
        out = (r.stdout or b"").decode("utf-8", "replace") + \
              (r.stderr or b"").decode("utf-8", "replace")
        if r.returncode != 0 or "OK" not in out:
            warn("生成失败：")
            print(out[-1200:])
            return False
        for line in out.splitlines():
            if line.strip():
                log("  " + line.strip())
        log("证书已生成：")
        log("  pfx（签名用，含私钥）：%s" % PFX)
        log("  cer（给用户导入信任）：%s" % CER)
        log("  密码：%s" % PASSWORD)
        return True
    except Exception as e:
        warn("异常：%s" % e)
        return False


def cert_info() -> dict:
    """读证书信息（主题、指纹、有效期）。"""
    if not CER.exists() and not PFX.exists():
        return {}
    target = CER if CER.exists() else PFX
    ps = (
        "$c = New-Object System.Security.Cryptography.X509Certificates."
        "X509Certificate2('%s'); "
        "Write-Host \"Subject=$($c.Subject)\"; "
        "Write-Host \"Thumbprint=$($c.Thumbprint)\"; "
        "Write-Host \"NotAfter=$($c.NotAfter.ToString('yyyy-MM-dd'))\""
        % str(target))
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, timeout=30,
            creationflags=CREATE_NO_WINDOW)
        out = (r.stdout or b"").decode("utf-8", "replace")
        d = {}
        for line in out.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip()
        return d
    except Exception:
        return {}


# ---------------------------------------------------------------- 签名
def sign_via_powershell(files: list[str]) -> int:
    """用 PowerShell 的 Set-AuthenticodeSignature 签名。

    为什么这条路可行
    ================
    `Set-AuthenticodeSignature` 是 Windows 自带的 cmdlet
    （Microsoft.PowerShell.Security 模块），底层调用
    SignTool 同样的 Win32 API（SignerSign），**不需要 Windows SDK**。

    限制：它只能签 CurrentUser\\My 里已有的证书，
    不能像 signtool 那样直接从 pfx 文件读 —— 所以先用
    Import-PfxCertificate 把 pfx 临时导入证书库，签完再删。

    时间戳：PowerShell 5.1 的 Set-AuthenticodeSignature 支持
    -TimestampServer，但部分环境会因网络问题失败。
    失败时降级为「无时间戳签名」—— 签名本身仍有效，
    只是证书过期后签名会一起失效（本地自用够）。
    """
    if not PFX.exists():
        warn("证书不存在，先跑 --make-cert")
        return 1

    ok = 0
    for f in files:
        p = Path(f)
        if not p.exists():
            warn("不存在：%s" % p)
            continue
        log("签名 %s (%.1f MB)" % (p.name, p.stat().st_size / 1048576))

        ps = r'''
$ErrorActionPreference = "Stop"
Import-Module PKI -ErrorAction SilentlyContinue
$pwd = ConvertTo-SecureString -String "%s" -Force -AsPlainText
$pfx = "%s"
$target = "%s"

# 临时导入 pfx（CurrentUser\My）
$imported = Import-PfxCertificate -FilePath $pfx `
    -CertStoreLocation Cert:\CurrentUser\My -Password $pwd

# 先试带时间戳
$done = $false
try {
    Set-AuthenticodeSignature -FilePath $target `
        -Certificate $imported `
        -TimestampServer "http://timestamp.digicert.com" `
        -HashAlgorithm SHA256 -ErrorAction Stop | Out-Null
    $done = $true
    Write-Host "TIMESTAMPED"
} catch {
    # 降级：无时间戳
    try {
        Set-AuthenticodeSignature -FilePath $target `
            -Certificate $imported -HashAlgorithm SHA256 `
            -ErrorAction Stop | Out-Null
        $done = $true
        Write-Host "NO_TIMESTAMP"
    } catch {
        Write-Host "FAILED: $($_.Exception.Message)"
    }
}

# 清理证书库
Remove-Item $imported.PSPath -Force -ErrorAction SilentlyContinue
if (-not $done) { exit 1 }
''' % (PASSWORD, str(PFX).replace("\\", "\\\\"),
       str(p).replace("\\", "\\\\"))

        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-Command", ps],
                capture_output=True, timeout=180,
                creationflags=CREATE_NO_WINDOW)
            out = (r.stdout or b"").decode("utf-8", "replace") + \
                  (r.stderr or b"").decode("utf-8", "replace")
            if "TIMESTAMPED" in out:
                log("  ✓ 已签名（带时间戳）")
                ok += 1
            elif "NO_TIMESTAMP" in out:
                log("  ✓ 已签名（无时间戳，网络问题）")
                ok += 1
            else:
                warn("  ✗ 失败：%s" % out[-500:])
        except Exception as e:
            warn("  ✗ 异常：%s" % e)

    return 0 if ok == len(files) else 1


def sign(files: list[str]) -> int:
    """签名入口：有 signtool 用它，没有就用 PowerShell。"""
    st = find_signtool()
    if not st:
        log("未找到 signtool，改用 PowerShell Set-AuthenticodeSignature")
        return sign_via_powershell(files)

    if not PFX.exists():
        warn("证书不存在，先跑 --make-cert")
        return 1

    ok = 0
    for f in files:
        p = Path(f)
        if not p.exists():
            warn("不存在：%s" % p)
            continue
        log("签名 %s (%.1f MB)" % (p.name, p.stat().st_size / 1048576))
        cmd = [st, "sign", "/fd", "sha256",
               "/f", str(PFX), "/p", PASSWORD,
               "/tr", "http://timestamp.digicert.com", "/td", "sha256",
               "/d", "stxdesk Remote Desktop",
               str(p)]
        r = subprocess.run(cmd, capture_output=True, timeout=180,
                           creationflags=CREATE_NO_WINDOW)
        out = (r.stdout or b"").decode("utf-8", "replace") + \
              (r.stderr or b"").decode("utf-8", "replace")
        if r.returncode == 0:
            log("  ✓ 已签名")
            ok += 1
        else:
            warn("  ✗ 失败：%s" % out[-600:])
    return 0 if ok == len(files) else 1


def verify(files: list[str]):
    for f in files:
        p = Path(f)
        if not p.exists():
            continue
        ps = (
            "$s = Get-AuthenticodeSignature '%s'; "
            "Write-Host \"Status=$($s.Status)\"; "
            "$s.SignerCertificate | ForEach-Object { "
            "Write-Host \"Signer=$($_.Subject)\" }" % str(p))
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, timeout=60,
                creationflags=CREATE_NO_WINDOW)
            out = (r.stdout or b"").decode("utf-8", "replace").strip()
            log("%s → %s" % (p.name, out.replace("\n", " | ")))
        except Exception as e:
            warn("%s 检查失败：%s" % (p.name, e))


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser(
        description="stxdesk 代码签名（自签名证书）")
    ap.add_argument("--make-cert", action="store_true",
                    help="生成自签名代码签名证书")
    ap.add_argument("--force", action="store_true",
                    help="强制重新生成证书")
    ap.add_argument("--sign", nargs="+", metavar="FILE",
                    help="签名指定文件")
    ap.add_argument("--info", action="store_true", help="查看证书信息")
    ap.add_argument("--verify", nargs="+", metavar="FILE",
                    help="检查文件签名状态")
    ap.add_argument("--auto", action="store_true",
                    help="自动签名 dist-release 下的所有 exe")
    args = ap.parse_args()

    if args.make_cert or args.force:
        if not make_cert(force=args.force):
            return 1

    if args.info:
        d = cert_info()
        if not d:
            warn("还没有证书，跑 --make-cert")
        else:
            log("证书信息：")
            for k, v in d.items():
                log("  %-12s %s" % (k, v))

    if args.auto:
        out = ROOT / "dist-release"
        targets = []
        if out.is_dir():
            targets = [str(p) for p in out.glob("*.exe")]
        if not targets:
            warn("dist-release 下没有 exe")
            return 1
        log("将签名 %d 个文件" % len(targets))
        rc = sign(targets)
        verify(targets)
        return rc

    if args.sign:
        rc = sign(args.sign)
        verify(args.sign)
        return rc

    if args.verify:
        verify(args.verify)
        return 0

    # 无参数：显示当前状态
    d = cert_info()
    if d:
        log("证书已就绪：")
        for k, v in d.items():
            log("  %-12s %s" % (k, v))
    else:
        log("还没有证书。跑：python scripts/codesign.py --make-cert")
    st = find_signtool()
    log("signtool: %s" % (st or "未安装（签名需要它）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
