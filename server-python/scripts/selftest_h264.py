# -*- coding: utf-8 -*-
"""H.264 编码器补丁自检：验证 level / 码率 / SDP 三项都真的改了。"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import av

from capture.screen_track import ScreenTrackFactory  # noqa: F401  (触发 webrtc 补丁)
from webrtc.h264_patch import (level_option, patch_h264_sdp, pick_h264_level,
                               set_encoder_fps)

PASS, FAIL = "\033[92mPASS\033[0m", "\033[91mFAIL\033[0m"
ok_all = True


def chk(name, ok, detail=""):
    global ok_all
    ok_all = ok_all and ok
    print("%s  %-40s %s" % (PASS if ok else FAIL, name, detail))


def _sps_level(payloads) -> int | None:
    """从 aiortc 输出的 RTP payload 里找 SPS(type 7)，读 level_idc。

    两层封装要拆
    ------------
    * 外层是 RFC 6184 的 payload descriptor，首字节低 5 位是 nal_type：
      1..23 = 单包，24 = STAP-A（聚合，前面还有 2 字节长度）。
    * SPS 本体：`67 42 c0 28 ...` → [3] 就是 level_idc。

    为什么不用 ctx.options 断言：PyAV 的 CodecContext 把 options 交给
    ffmpeg 之后回读永远是 `{}`。真正生效与否只能看码流。
    """
    for p in payloads:
        if not p:
            continue
        ntype = p[0] & 0x1F
        if ntype == 7 and len(p) >= 4:          # 单包 SPS
            return int(p[3])
        if ntype == 24 and len(p) >= 6:         # STAP-A
            off = 1
            while off + 2 <= len(p):
                size = (p[off] << 8) | p[off + 1]
                off += 2
                if off + size > len(p) or size < 4:
                    break
                if (p[off] & 0x1F) == 7:
                    return int(p[off + 3])
                off += size
        if ntype == 28 and len(p) >= 6:         # FU-A，首片带 SPS 头
            if (p[1] & 0x1F) == 7 and (p[1] & 0x80):
                return int(p[4])
    return None


def main():
    # 1) level 选择表
    cases = [
        (1280, 720, 30, 3.1),
        (1920, 1080, 30, 4.0),
        (1920, 1080, 60, 4.2),
        (2560, 1440, 30, 5.0),     # 14400 MB > 8704(4.2)，宏块率 432000 < 589824
        (2560, 1440, 60, 5.1),
        (3840, 2160, 30, 5.1),
    ]
    for w, h, fps, want in cases:
        got = pick_h264_level(w, h, fps)
        chk("level %dx%d@%d" % (w, h, fps), got == want,
            "%.1f (want %.1f)" % (got, want))

    # 2) SDP 补丁
    sdp = ("m=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
           "a=rtpmap:96 H264/90000\r\n"
           "a=fmtp:96 level-asymmetry-allowed=1;packetization-mode=1;"
           "profile-level-id=42e01f\r\n")
    out = patch_h264_sdp(sdp, 1920, 1080, 60)
    chk("sdp level 3.1 -> 4.2", "profile-level-id=42e02a" in out, out.split("fmtp")[-1][:60])
    chk("sdp keeps profile", out.count("profile-level-id=42e0") == 1)

    out720 = patch_h264_sdp(sdp, 1280, 720, 30)
    chk("sdp 720p stays 3.1", "profile-level-id=42e01f" in out720)

    # 3) 编码器真的用了新 level
    set_encoder_fps(30)
    from aiortc.codecs.h264 import H264Encoder
    enc = H264Encoder()
    enc.target_bitrate = 8_000_000

    frame = av.VideoFrame(1920, 1080, "yuv420p")
    frame.pts = 0
    frame.time_base = __import__("fractions").Fraction(1, 30)
    payloads, ts = enc.encode(frame, force_keyframe=True)
    total = sum(len(p) for p in payloads)
    chk("encode 1080p works", len(payloads) > 0,
        "%d nal / %d bytes" % (len(payloads), total))

    ctx = enc.codec
    chk("encoder codec exists", ctx is not None)
    if ctx is not None:
        lv = _sps_level(payloads)
        chk("SPS level_idc == 40 (1080p30)", lv == 40,
            "level_idc=%s" % lv)
        chk("encoder bitrate honoured", int(ctx.bit_rate) == 8_000_000,
            "%d bps" % int(ctx.bit_rate))
        chk("encoder framerate", str(ctx.framerate) == "30", str(ctx.framerate))

    # 4) 码率上限放开了
    enc2 = H264Encoder()
    enc2.target_bitrate = 15_000_000
    chk("bitrate cap raised to 15M",
        enc2._H264Encoder__target_bitrate == 15_000_000,
        "%d" % enc2._H264Encoder__target_bitrate)

    # 5) 60fps 时 SPS level 自动升到 4.2
    set_encoder_fps(60)
    enc3 = H264Encoder()
    enc3.target_bitrate = 12_000_000
    f60 = av.VideoFrame(1920, 1080, "yuv420p")
    f60.pts = 0
    f60.time_base = __import__("fractions").Fraction(1, 60)
    p3, _ = enc3.encode(f60, force_keyframe=True)
    chk("1080p@60 SPS level_idc == 42", _sps_level(p3) == 42,
        "level_idc=%s" % _sps_level(p3))

    print("\n%s" % ("ALL PASS" if ok_all else "SOME FAILED"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
