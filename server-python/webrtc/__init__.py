# -*- coding: utf-8 -*-
"""WebRTC 层。

★ `h264_patch` 必须最先 import：它替换 aiortc 内部的编码器上下文创建函数。
  其他模块只要 `from webrtc import ...`，补丁就已生效。
"""
from webrtc import h264_patch  # noqa: F401  (import 即打补丁)

from webrtc.h264_patch import (level_option, patch_h264_sdp,  # noqa: F401
                               pick_h264_level, set_encoder_fps)

__all__ = ["h264_patch", "patch_h264_sdp", "pick_h264_level",
           "level_option", "set_encoder_fps"]
