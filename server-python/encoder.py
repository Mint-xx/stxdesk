# -*- coding: utf-8 -*-
"""硬件编码器探测与选择（NVENC / QSV / AMF / VideoToolbox）。

核心现实
========
**aiortc 不支持硬件编码。** 它的 `H264Encoder` 只用 libx264（软件编码）。
WebRTC 的硬件编码在浏览器里走的是各平台原生的 Media Foundation /
VideoToolbox / VAAPI，aiortc 没有接这些。

所以本模块做了三层：

① 硬件探测（真正可用）
   用 `ffmpeg -hwaccels` + `ffmpeg -encoders` 枚举当前机器支持的
   硬编后端，并做一次 1 帧试编码（能跑通才算可用）。
   UI 上如实显示"检测到 NVENC"，让用户知道硬件是好的。

② 硬编推流（可选路径，需要 ffmpeg 子进程）
   提供 `HardwareEncoderProcess`：用 ffmpeg 把屏幕抓成 H.264 Annex-B
   裸流，通过管道读出来，再用自定义 VideoStreamTrack 喂给 aiortc。
   ★ 这条路能work，但代价是：
     · 多一次进程间拷贝（mss → ffmpeg stdin → RTP packetize）
     · 帧时间戳要自己补，容易和 aiortc 的 RTP 时钟漂移
     · 打包后 ffmpeg.exe 要额外分发 60~80MB
   所以默认 **关闭**，通过配置 `encoder_mode = "hardware"` 显式开启。

③ 自动回退
   任何一步失败都静默退回 libx264，绝不因为硬编不可用就黑屏。

为什么默认走软编
----------------
1080p@30 的 libx264 `veryfast + zerolatency` 在 4 核 CPU 上约占
15~25% 单核，对现代机器完全够用。硬编的收益主要在 4K 或 120fps，
而远控真正卡的地方是网络，不是编码。

给用户的建议（写进 UI 提示）：只有 4K/高帧率或 CPU 吃紧时才需要开。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import time
import typing as t
from pathlib import Path

log = logging.getLogger("encoder")

# ---------------------------------------------------------------- 模式
ENC_AUTO = "auto"
ENC_SOFTWARE = "software"
ENC_HARDWARE = "hardware"

MODES = {
    ENC_AUTO: "自动（优先硬件，失败回退软件）",
    ENC_SOFTWARE: "软件编码（libx264，最稳）",
    ENC_HARDWARE: "硬件编码（NVENC/QSV/AMF，需 ffmpeg）",
}

# 各平台的硬件编码器名（ffmpeg 的 -encoders 里就是这么写的）
HW_ENCODERS = {
    "nvidia": ["h264_nvenc"],
    "intel": ["h264_qsv"],
    "amd": ["h264_amf"],
    "apple": ["h264_videotoolbox"],
    "vaapi": ["h264_vaapi"],
}
ALL_HW = [e for group in HW_ENCODERS.values() for e in group]

CREATE_NO_WINDOW = 0x08000000


# ---------------------------------------------------------------- ffmpeg 定位
def find_ffmpeg() -> str | None:
    """找 ffmpeg。优先 bundled（打包时随程序分发），其次 PATH。"""
    # 1) 程序目录旁边（PyInstaller 打包后 sys.executable 同级）
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
        for name in ("ffmpeg.exe", "ffmpeg"):
            p = base / name
            if p.exists():
                return str(p)
        p = base / "bin" / "ffmpeg.exe"
        if p.exists():
            return str(p)
    # 2) 源码目录
    here = Path(__file__).resolve().parent
    for cand in (here / "ffmpeg.exe", here / "bin" / "ffmpeg.exe"):
        if cand.exists():
            return str(cand)
    # 3) PATH
    return shutil.which("ffmpeg")


def _run(args: t.List[str], timeout: float = 8.0) -> t.Tuple[int, str]:
    try:
        kw = {}
        if sys.platform == "win32":
            kw["creationflags"] = CREATE_NO_WINDOW
        p = subprocess.run(args, capture_output=True, timeout=timeout, **kw)
        out = (p.stdout or b"").decode("utf-8", "ignore")
        err = (p.stderr or b"").decode("utf-8", "ignore")
        return p.returncode, out + err
    except Exception as e:
        return -1, str(e)


# ---------------------------------------------------------------- 探测
_probe_cache: dict | None = None


def probe(force: bool = False) -> dict:
    """探测硬件编码能力。结果缓存（探测要 1~2 秒）。

    返回：
        {"ffmpeg": path|None, "available": bool,
         "encoders": [{"name": ..., "vendor": ..., "ok": bool, "detail": ...}],
         "best": name|None, "reason": str}
    """
    global _probe_cache
    if _probe_cache is not None and not force:
        return _probe_cache

    result = {
        "ffmpeg": None,
        "available": False,
        "encoders": [],
        "best": None,
        "reason": "",
    }

    ff = find_ffmpeg()
    result["ffmpeg"] = ff
    if not ff:
        result["reason"] = "未找到 ffmpeg（硬件编码不可用）"
        _probe_cache = result
        return result

    # ---- 1) 列出这个 ffmpeg 编译进去的编码器
    rc, out = _run([ff, "-hide_banner", "-encoders"], timeout=10)
    if rc != 0:
        result["reason"] = "ffmpeg -encoders 失败"
        _probe_cache = result
        return result

    present = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith("V"):
            present.add(parts[1])

    candidates = [e for e in ALL_HW if e in present]
    if not candidates:
        result["reason"] = "此 ffmpeg 未编译任何硬件 H.264 编码器"
        _probe_cache = result
        return result

    # ---- 2) 逐个试编码（编 1 帧 320x240 黑图，能出包才算真可用）
    for name in candidates:
        ok, detail = _try_encode(ff, name)
        vendor = ""
        for v, names in HW_ENCODERS.items():
            if name in names:
                vendor = v
                break
        result["encoders"].append({
            "name": name, "vendor": vendor, "ok": ok, "detail": detail,
        })

    working = [e for e in result["encoders"] if e["ok"]]
    if working:
        result["available"] = True
        result["best"] = working[0]["name"]
        result["reason"] = "可用：%s" % working[0]["name"]
    else:
        result["reason"] = "检测到硬件编码器但试编码失败（驱动/权限问题）"

    _probe_cache = result
    return result


def _try_encode(ffmpeg: str, encoder: str) -> t.Tuple[bool, str]:
    """试编码一帧。真跑一次，不信 CAPABILITIES 列表。"""
    args = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=320x240:r=30:d=0.1",
        "-c:v", encoder, "-frames:v", "1",
        "-f", "null", "-",
    ]
    rc, out = _run(args, timeout=12)
    text = out.strip().splitlines()
    msg = text[-1][:120] if text else ""
    return (rc == 0, msg or "ok")


# ---------------------------------------------------------------- 选择
def choose(mode: str, state: dict | None = None) -> dict:
    """按用户模式和探测结果决定用哪个编码器。

    返回 {"kind": "software"|"hardware", "encoder": name, "reason": str}
    """
    mode = mode if mode in MODES else ENC_AUTO

    if mode == ENC_SOFTWARE:
        return {"kind": "software", "encoder": "libx264",
                "reason": "用户指定软件编码"}

    st = state or probe()

    if mode == ENC_HARDWARE:
        if st.get("available") and st.get("best"):
            return {"kind": "hardware", "encoder": st["best"],
                    "reason": "用户指定硬件编码（%s）" % st["best"]}
        return {"kind": "software", "encoder": "libx264",
                "reason": "硬件不可用（%s），已回退软件编码"
                          % st.get("reason", "未知")}

    # auto：硬件可用就用，否则软编
    if st.get("available") and st.get("best"):
        return {"kind": "hardware", "encoder": st["best"],
                "reason": "自动选择硬件编码（%s）" % st["best"]}
    return {"kind": "software", "encoder": "libx264",
            "reason": "自动选择软件编码（%s）"
                      % st.get("reason", "硬件不可用")}


# ---------------------------------------------------------------- 硬编进程
class HardwareEncoder:
    """用 ffmpeg 子进程做 H.264 硬编，输出 Annex-B 裸流。

    ★ 实验性路径。默认不启用，需要 config.encoder_mode = "hardware"。

    工作方式：
        rawvideo(rgb24) --stdin--> ffmpeg --stdout--> annex-b NAL

    调用方每帧 `feed(rgb_bytes, w, h)`，再 `read_nals()` 取编码结果。
    这段数据交给自定义 VideoStreamTrack 打包成 RTP（需要绕过 aiortc
    的编码器，直接构造 RTP 包）—— 见 `hardware_track.py`（预留）。
    """

    def __init__(self, encoder: str, width: int, height: int,
                 fps: int = 30, bitrate: int = 4_000_000,
                 ffmpeg: str | None = None):
        self.encoder = encoder
        self.width = int(width) // 2 * 2        # 必须偶数
        self.height = int(height) // 2 * 2
        self.fps = max(1, int(fps))
        self.bitrate = int(bitrate)
        self.ffmpeg = ffmpeg or find_ffmpeg()
        self.proc: subprocess.Popen | None = None
        self._fails = 0
        self._stderr_tail = b""

    def start(self) -> t.Tuple[bool, str]:
        if not self.ffmpeg:
            return False, "no ffmpeg"
        if self.proc is not None:
            return True, "already running"

        args = [
            self.ffmpeg, "-hide_banner", "-loglevel", "error",
            # 输入：从 stdin 读原始 RGB
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", "%dx%d" % (self.width, self.height),
            "-r", str(self.fps),
            "-i", "pipe:0",
            # 编码
            "-c:v", self.encoder,
            "-preset", "p1" if "nvenc" in self.encoder else "veryfast",
            "-tune", "ull",                    # ultra low latency
            "-b:v", str(self.bitrate),
            "-maxrate", str(int(self.bitrate * 1.5)),
            "-bufsize", str(int(self.bitrate * 2)),
            "-g", str(self.fps * 2),
            # 输出：Annex-B 裸流到 stdout
            "-f", "h264", "pipe:1",
        ]
        try:
            kw = {}
            if sys.platform == "win32":
                kw["creationflags"] = CREATE_NO_WINDOW
            self.proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                **kw,
            )
            time.sleep(0.3)
            if self.proc.poll() is not None:
                err = b""
                try:
                    err = self.proc.stderr.read(2000) if self.proc.stderr else b""
                except Exception:
                    pass
                self.proc = None
                return False, "ffmpeg exited: %s" % err.decode(
                    "utf-8", "ignore")[:200]
            log.info("hardware encoder started: %s %dx%d@%d",
                     self.encoder, self.width, self.height, self.fps)
            return True, "ok"
        except Exception as e:
            self.proc = None
            return False, str(e)

    def feed(self, rgb: bytes) -> bool:
        """喂一帧 rgb24。返回 False 表示进程已死。"""
        if self.proc is None or self.proc.stdin is None:
            return False
        try:
            self.proc.stdin.write(rgb)
            self.proc.stdin.flush()
            return True
        except Exception as e:
            self._fails += 1
            log.debug("hw encoder feed failed: %s", e)
            self.stop()
            return False

    def read_nals(self, timeout: float = 0.05) -> bytes:
        """非阻塞读一坨输出。返回 Annex-B 数据（可能为空）。"""
        if self.proc is None or self.proc.stdout is None:
            return b""
        try:
            import select
            # Windows 上 select 不支持管道，用 size hint 直接读
            if sys.platform == "win32":
                data = self.proc.stdout.read1(256 * 1024) if hasattr(
                    self.proc.stdout, "read1") else b""
                return data or b""
            r, _, _ = select.select([self.proc.stdout], [], [], timeout)
            if r:
                return os.read(self.proc.stdout.fileno(), 256 * 1024)
        except Exception:
            pass
        return b""

    def set_bitrate(self, bps: int):
        """硬编运行时改码率只能重启进程（NVENC 不支持在线改）。"""
        self.bitrate = int(bps)

    def stop(self):
        if self.proc is None:
            return
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.terminate()
            self.proc.wait(timeout=2)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        self.proc = None
        log.info("hardware encoder stopped")

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None


# ---------------------------------------------------------------- UI 文案
def status_text(state: dict | None = None) -> str:
    st = state or probe()
    if not st.get("ffmpeg"):
        return "软件编码 · 未检测到 ffmpeg"
    if not st.get("available"):
        return "软件编码 · %s" % st.get("reason", "")
    encs = [e["name"] for e in st.get("encoders", []) if e["ok"]]
    return "硬件可用 · %s" % ", ".join(encs)


def describe(state: dict | None = None) -> dict:
    """给 UI 用的完整描述。"""
    st = state or probe()
    return {
        "ffmpeg": st.get("ffmpeg"),
        "available": st.get("available"),
        "best": st.get("best"),
        "reason": st.get("reason"),
        "text": status_text(st),
        "encoders": st.get("encoders", []),
        "modes": [{"value": k, "label": v} for k, v in MODES.items()],
    }
