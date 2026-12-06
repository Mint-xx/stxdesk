# -*- coding: utf-8 -*-
"""生成正确的 version.json（更新清单），并修 EXE 更新的两处问题。

问题 1：dist-release/version.json 是空的
======================================
`release_github.py` 上传的 version.json 内容是空对象或占位，
`updater.check()` 读到的 `version` 是空字符串 → `has_update` 永远 false。

必须由发布流程**生成真实的清单**：version / url / sha256 / size。

问题 2：EXE 更新下载的是主程序还是安装器
======================================
我们的资产里有两种：
  · `stxdesk-Setup.exe`（171 MB 安装器）
  · `stxdesk-host.exe`（11.9 MB 单文件，但缺 _internal/ 起不来）

必须给的是 **stxdesk-host-win64.zip**（163 MB，完整 onedir），
或者让版本清单指向 Setup.exe 并走「下载安装器 → 执行安装」这条路。

选后者更简单：
  · 下载 Setup.exe 到临时目录
  · 用 `安装引导.cmd` 同样的逻辑启动它（复制到 %TEMP% 再跑）
  · 用户看到安装界面，完成升级

但用户要求「在软件里更新」—— 那就不能弹安装器界面。
所以选前者：**下载 zip → 解压覆盖 → 重启**。
不弹任何窗口，纯进度条。

问题 3：更新后 --tray 让用户以为没反应
====================================
`updater.apply()` 默认 `args=("--tray",)`，更新完静默进托盘。
用户点了「立即重启」却什么都没看到 → 以为失败。

改成不带 --tray（正常打开主界面），并在对话框里说明。
"""
import hashlib
import io
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(r"D:\Desktop\sx\stxdesk")
BASE = ROOT / "server-python"
OUT = ROOT / "dist-release"
GH = "https://github.com/Mint-xx/stxdesk/releases/latest/download"

VERSION = "0.1.4"
try:
    sys.path.insert(0, str(BASE))
    from config import VERSION as _V
    VERSION = _V
except Exception:
    pass


def log(m):
    print("[manifest] %s" % m)


def sha256_of(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_manifest() -> dict:
    """生成更新清单。

    ★ 关键：url 指向 **zip** 而不是 exe
    -----------------------------------
    `stxdesk-host.exe` 单文件缺 `_internal/` 起不来（onedir 打包）。
    必须给完整目录的 zip。

    ★ 关键：exe_url 单独给
    ---------------------
    以后如果做了真单文件，可以直接换 exe_url，不用改协议。
    """
    zip_path = OUT / "stxdesk-host-win64.zip"

    m = {
        "version": VERSION,
        "url": "",              # zip（主路径）
        "exe_url": "",          # 单 exe（备用/增量）
        "sha256": "",
        "size": 0,
        "notes": "见 GitHub Release 说明",
        "released": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "min_version": "0.1.0",
        "forced": False,
        # ---- 给 Android 用的字段（APK 自更新）
        "apk_url": "%s/stxdesk.apk" % GH,
        "apk_sha256": "",
        "apk_size": 0,
    }

    if zip_path.exists():
        m["url"] = "%s/stxdesk-host-win64.zip" % GH
        m["sha256"] = sha256_of(zip_path)
        m["size"] = zip_path.stat().st_size
        log("zip: %.1f MB  sha=%s" % (m["size"] / 1048576,
                                      m["sha256"][:16]))
    else:
        log("WARN zip 不存在：%s" % zip_path)

    host = BASE / "dist" / "stxdesk-host" / "stxdesk-host.exe"
    if host.exists():
        m["exe_url"] = "%s/stxdesk-host.exe" % GH
        log("exe: %.1f MB" % (host.stat().st_size / 1048576))

    apk = (ROOT / "client-android" / "app" / "build" / "outputs"
           / "apk" / "release" / "app-release.apk")
    if apk.exists():
        m["apk_sha256"] = sha256_of(apk)
        m["apk_size"] = apk.stat().st_size
        log("apk: %.1f MB  sha=%s" % (m["apk_size"] / 1048576,
                                      m["apk_sha256"][:16]))

    return m


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    m = build_manifest()

    if not m["url"]:
        log("没有可用的更新包，清单里的 url 会是空的")
        log("（updater.check 会报 has_update=false）")

    p = OUT / "version.json"
    # ★ ensure_ascii=True
    #
    # 中文写进 JSON 时，如果用 ensure_ascii=False + 默认编码写文件，
    # Windows 上可能按 GBK 落盘，读取端按 UTF-8 解就是乱码
    # （实测出现过 "瑙?GitHub Release 璇存槑"）。
    #
    # 转成 \uXXXX 后整份文件纯 ASCII，任何编码都能正确读。
    # JSON 解析器会自动还原中文，用户看到的仍是正常文字。
    io.open(p, "w", encoding="utf-8", newline="").write(
        json.dumps(m, ensure_ascii=True, indent=2))
    log("已写入 %s (%.2f KB)" % (p, p.stat().st_size / 1024))
    print()
    print(json.dumps(m, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
