# -*- coding: utf-8 -*-
"""aiortc H.264 编码器补丁（必须尽早 import，早于任何 PeerConnection 创建）。

问题
----
aiortc 1.9.0 的 `create_encoder_context()` 把 libx264 参数写死：

```python
codec.options = {"profile": "baseline", "level": "31", "tune": "zerolatency"}
```

`level 3.1` 的硬上限是 **3600 宏块 / 108000 宏块每秒**。而 1080p 一帧就是
120×68 = 8160 宏块，@30fps 是 244800 MB/s —— 超了 2 倍多。

后果分两层：
1. libx264 只打警告（`frame MB size (120x68) > level limit (3600)`），
   编码继续，所以**在 PC 上看起来一切正常**。
2. 但 SDP 里声明的是 `profile-level-id=42e01f`（= baseline level 3.1），
   Android 的 **MediaCodec 硬解会严格校验 level**，声明 3.1 却收到 1080p，
   多数机型直接拒绝初始化 → 用户看到永久黑屏，日志里只有一句
   `buffer size mismatch` 或干脆没有日志。这是最典型的"本地好好的、手机上黑屏"。

修复
----
1. 按实际分辨率与帧率算出匹配的 level，替换 `create_encoder_context`。
2. 放开 `H264Encoder.target_bitrate` 的 3Mbps 上限（远控要 8~15Mbps 才清晰）。
3. 帧率写进 framerate/time_base，压码率更准。

`webrtc/__init__.py` 里 import 本模块即生效，之后任何 PeerConnection 都吃到。
"""
from __future__ import annotations

import fractions
import logging

log = logging.getLogger("webrtc.h264patch")

_APPLIED = False

# (level, 最大宏块数, 最大宏块率)
_LEVELS = [
    (3.1, 3600, 108000),
    (3.2, 5120, 216000),
    (4.0, 8192, 245760),
    (4.1, 8192, 245760),
    (4.2, 8704, 522240),
    (5.0, 22080, 589824),
    (5.1, 36864, 983040),
    (5.2, 36864, 2073600),
]


def pick_h264_level(width: int, height: int, fps: int = 30) -> float:
    """按 H.264 Annex A 表 A-1 选最小可用 level。"""
    mb_w = (max(16, int(width)) + 15) // 16
    mb_h = (max(16, int(height)) + 15) // 16
    mbs = mb_w * mb_h
    rate = mbs * max(1, int(fps))
    for level, max_mbs, max_rate in _LEVELS:
        if mbs <= max_mbs and rate <= max_rate:
            return level
    return 5.2


def level_option(width: int, height: int, fps: int = 30) -> str:
    """转成 libx264 认的 options 字符串（3.1 → "31"，4.2 → "42"）。"""
    return "%d" % int(round(pick_h264_level(width, height, fps) * 10))


def patch_h264_sdp(sdp: str, width: int, height: int, fps: int = 30) -> str:
    """把 SDP 里 H.264 的 profile-level-id 改成与画面匹配的 level。

    只改最后两位（level_idc），前四位（profile + constraint flags）保持
    aiortc 原本的 Constrained Baseline，Android 兼容性最好。
    """
    import re
    level_idc = int(round(pick_h264_level(width, height, fps) * 10))
    new_hex = "%02x" % level_idc

    def _sub(m):
        prefix, old = m.group(1), m.group(2)
        return ("profile-level-id=%s%s"
                % (prefix, new_hex) if old.lower() != new_hex else m.group(0))

    out = re.sub(r"profile-level-id=([0-9a-fA-F]{4})([0-9a-fA-F]{2})", _sub, sdp)
    if "level-asymmetry-allowed" not in out:
        # 两端 level 不一致时也允许协商，兜底防止硬解端拒绝
        out = out.replace("packetization-mode=1",
                          "packetization-mode=1;level-asymmetry-allowed=1")
    return out


def apply_patch() -> bool:
    """猴子补丁。重复调用无害。"""
    global _APPLIED
    if _APPLIED:
        return True
    try:
        import av
        import aiortc.codecs.h264 as h264
    except Exception as e:
        log.warning("aiortc not available, h264 patch skipped: %s", e)
        return False

    original_create = h264.create_encoder_context
    state = {"fps": 30}

    def create_encoder_context(codec_name, width, height, bitrate):
        """替换版：profile/level/tune 按实际画面与帧率来。"""
        codec = av.CodecContext.create(codec_name, "w")
        codec.width = int(width)
        codec.height = int(height)
        codec.bit_rate = int(bitrate)
        codec.pix_fmt = "yuv420p"
        fps = int(state["fps"]) or 30
        codec.framerate = fractions.Fraction(fps, 1)
        codec.time_base = fractions.Fraction(1, fps)
        lvl = level_option(width, height, fps)
        codec.options = {
            # Constrained Baseline：Android 硬解兼容性最好，且远控不需要 B 帧
            "profile": "baseline",
            "level": lvl,
            "tune": "zerolatency",
            # 远控是内容型画面（文字、UI），不是电影：
            "preset": "veryfast",       # 降延迟优先
            "x264-params": "bframes=0:keyint=%d:min-keyint=%d:scenecut=0"
                           % (fps * 2, fps * 2),
        }
        codec.open()
        log.info("h264 encoder: %dx%d @%dfps bitrate=%dkbps level=%s",
                 width, height, fps, int(bitrate) // 1000, lvl)
        return codec, codec_name == "h264_omx"

    h264.create_encoder_context = create_encoder_context

    # ---- 放开码率上限（原版 3Mbps 对 1080p 完全不够）
    try:
        h264.MAX_BITRATE = 20_000_000
        h264.MIN_BITRATE = 300_000
    except Exception:
        pass

    # ---- 让编码器知道当前 fps
    _orig_init = h264.H264Encoder.__init__

    def _init(self):
        _orig_init(self)
        try:
            self._stx_fps = state["fps"]
        except Exception:
            pass

    h264.H264Encoder.__init__ = _init

    # 对外暴露 fps 设置点（ScreenTrack 调用）
    def set_encoder_fps(fps: int):
        state["fps"] = max(1, min(int(fps), 120))

    h264.stx_set_fps = set_encoder_fps
    globals()["set_encoder_fps"] = set_encoder_fps

    _APPLIED = True
    log.debug("h264 patch applied")
    return True


def set_encoder_fps(fps: int):
    """ScreenTrack 切换帧率时同步给编码器，压码率才准。"""
    try:
        import aiortc.codecs.h264 as h264
        fn = getattr(h264, "stx_set_fps", None)
        if fn:
            fn(fps)
    except Exception:
        pass


apply_patch()
