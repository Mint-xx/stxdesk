# -*- coding: utf-8 -*-
"""ScreenTrack：把 ScreenGrabber 的 numpy 帧喂给 aiortc。

要点
----
* 时间戳自己算，不用 `VideoStreamTrack.next_timestamp()`。
  基类把 VIDEO_PTIME 写死成 1/30，我们支持 30/60/120fps 动态切换，
  必须自己发 pts。
* 时钟 `90000 Hz`（RTP 标准），`time_base = 1/90000`。
* 画面静止时也要持续出帧：H.264 需要有帧才能维持 GOP 与 RTT 探测，
  否则控制端会觉得"卡死"。所以拿不到新帧时复用上一帧。
* pts 必须单调递增，否则解码端直接黑屏。切 fps 时只改增量。
"""
from __future__ import annotations

import asyncio
import fractions
import logging
import time

import av
import numpy as np
from aiortc import VideoStreamTrack
from aiortc.mediastreams import MediaStreamError

log = logging.getLogger("capture.track")

CLOCK_RATE = 90000
TIME_BASE = fractions.Fraction(1, CLOCK_RATE)

# 关键帧间隔（秒）：太小带宽爆炸，太大会让新接入端等很久才出画面
KEYFRAME_INTERVAL = 2.0


class ScreenTrack(VideoStreamTrack):
    """屏幕视频轨。一个会话一条。"""

    kind = "video"

    def __init__(self, grabber, fps: int = 30, qos_pipeline=None):
        super().__init__()
        self._grabber = grabber
        self._fps = max(1, min(int(fps), 120))
        self._pts = 0
        self._seq = -1
        self._frames = 0
        self._last_frame: np.ndarray | None = None
        self._last_emit = 0.0
        self._force_keyframe = True
        self._closed = False
        # QoS 管线（可选）：每帧喂给它做帧间差异分析
        self._qos = qos_pipeline
        self._scene = {"class": "unknown", "diff": 0.0}

    # ------------------------------------------------------------ 参数
    def set_fps(self, fps: int):
        self._fps = max(1, min(int(fps), 120))
        # 同步给 H.264 编码器：level 与 framerate 都跟它算的
        try:
            from webrtc.h264_patch import set_encoder_fps
            set_encoder_fps(self._fps)
        except Exception:
            pass
        log.info("track fps -> %d", self._fps)

    def request_keyframe(self):
        """控制端 PLI 之外的手动请求（比如切分辨率后）。"""
        self._force_keyframe = True

    @property
    def stats(self) -> dict:
        return {"frames": self._frames, "fps": self._fps}

    def stop(self):
        self._closed = True
        super().stop()

    # ------------------------------------------------------------ 出帧
    async def recv(self) -> av.VideoFrame:
        if self._closed or self.readyState != "live":
            raise MediaStreamError

        # ---- 节奏控制：按当前 fps 精确 sleep
        interval = 1.0 / self._fps
        now = time.time()
        if self._last_emit:
            wait = self._last_emit + interval - now
            if wait > 0:
                await asyncio.sleep(wait)
        self._last_emit = time.time()

        # ---- 取帧（拿不到就复用上一帧，保证流不断）
        frame_arr, seq = await asyncio.get_running_loop().run_in_executor(
            None, self._grabber.wait_frame, self._seq, 0.1)
        if frame_arr is not None:
            self._seq = seq
            self._last_frame = frame_arr
        elif self._last_frame is None:
            # 还没有任何一帧：出一张黑图，避免协商阶段卡死
            self._last_frame = np.zeros((720, 1280, 3), dtype=np.uint8)

        frame = av.VideoFrame.from_ndarray(self._last_frame, format="rgb24")
        frame.pts = self._pts
        frame.time_base = TIME_BASE
        self._pts += max(1, int(CLOCK_RATE / self._fps))
        self._frames += 1

        # ---- 帧间差异分析（静态清晰度策略）
        #   每 3 帧算一次：measure 本身很轻（降采样到 1/8 再比对），
        #   但没必要每帧都算，静止画面的判断有滞后几帧完全无所谓。
        if self._qos is not None and self._frames % 3 == 0:
            try:
                self._scene = self._qos.on_frame(self._last_frame)
            except Exception:
                pass

        if self._force_keyframe:
            # aiortc 的 H264/VP8 编码器每次都能出关键帧，这里只是显式记录
            self._force_keyframe = False

        return frame

    @property
    def scene(self) -> dict:
        """当前画面场景分类（static / mixed / motion）。"""
        return dict(self._scene)


class ScreenTrackFactory:
    """会话级：抓屏器 + 轨道，一起启停。"""

    def __init__(self, fps: int = 30, max_width: int = 0, qos_pipeline=None):
        from capture.screen import ScreenGrabber
        self.grabber = ScreenGrabber(fps=fps, max_width=max_width)
        self.track: ScreenTrack | None = None
        self._qos = qos_pipeline

    def start(self) -> ScreenTrack:
        if self.track is None:
            self.grabber.start()
            self.track = ScreenTrack(self.grabber, self.grabber.fps,
                                     qos_pipeline=self._qos)
        return self.track

    def apply_quality(self, fps: int | None = None,
                      max_width: int | None = None,
                      monitor: int | None = None) -> dict:
        out = {}
        if fps:
            out["fps"] = self.grabber.set_fps(fps)
            if self.track:
                self.track.set_fps(out["fps"])
        if max_width is not None:
            out["maxWidth"] = self.grabber.set_max_width(max_width)
        if monitor is not None:
            self.grabber.set_monitor(int(monitor))
            out["monitor"] = int(monitor)
        return out

    def stop(self):
        try:
            if self.track:
                self.track.stop()
        except Exception:
            pass
        self.track = None
        self.grabber.stop()

    @property
    def stats(self) -> dict:
        return {"grabber": self.grabber.stats,
                "track": self.track.stats if self.track else None}
