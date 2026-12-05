# -*- coding: utf-8 -*-
"""会话级 QoS 接线：把 QoS 控制器 / 静态清晰度 / 直连窗口挂到一条会话上。

为什么单独一层
--------------
`webrtc/peer.py` 已经很长了，再塞 QoS 逻辑会变成 700 行的大泥球。
这里把"会话生命周期内的自适应策略"抽出来，PeerSession 只持有
一个 `QosPipeline` 实例，定时喂样本、拿决策、改参数。
"""
from __future__ import annotations

import logging
import time
import typing as t

from connect_mode import (ICE_HOST_ONLY, classify_pair,
                          DirectPreferenceWindow)
from qos import QosController, StaticSharpness

log = logging.getLogger("webrtc.qos")


class QosPipeline:
    """一条会话的自适应策略集合。"""

    def __init__(self, ice_policy: str = "all",
                 prefer: str = "balance",
                 base_bitrate: int = 4_000_000,
                 base_fps: int = 30,
                 base_width: int = 1920,
                 direct_window_ms: int = 1500):
        self.qos = QosController(
            base_bitrate=base_bitrate,
            base_fps=base_fps,
            base_width=base_width,
            prefer=prefer,
        )
        self.sharp = StaticSharpness()
        self.ice_policy = ice_policy

        # IP 直连模式不启用中继，也就不需要偏好窗口
        allow_relay = ice_policy != ICE_HOST_ONLY
        self.window = DirectPreferenceWindow(
            window_ms=direct_window_ms, allow_relay=allow_relay)
        self.window.start()

        self._last_apply_at = 0.0
        self._applied = {"bitrate": base_bitrate, "fps": base_fps,
                         "width": base_width}
        self._relay_released = not allow_relay
        self.p2p_locked = False

    # ------------------------------------------------------------ 帧分析
    def on_frame(self, frame) -> dict:
        """每帧调用（在 ScreenTrack.recv 里）。很轻：只降采样比对。"""
        return self.sharp.measure(frame)

    # ------------------------------------------------------------ ICE
    def on_pair(self, local_type: str, remote_type: str) -> dict:
        """候选对成功回调。返回需要执行的动作。

        · lock_p2p  → PeerSession 可以停止等待中继
        · open_relay → PeerSession 需要把 relay 候选放回配置（重新协商）
        """
        pair = classify_pair(local_type, remote_type)
        decision = self.window.on_pair_succeeded(pair)

        if decision.get("action") == "lock_p2p":
            self.p2p_locked = True
            log.info("P2P locked (type=%s/%s, %.0fms)",
                     local_type, remote_type,
                     decision.get("elapsedMs", 0))
        elif decision.get("action") == "open_relay" and not self._relay_released:
            self._relay_released = True
            log.info("relay released after window")
        return decision

    def tick_window(self) -> dict:
        d = self.window.on_tick()
        if d.get("action") == "open_relay" and not self._relay_released:
            self._relay_released = True
        return d

    @property
    def path(self) -> str:
        return self.window.path

    @property
    def path_label(self) -> str:
        return self.window.label

    @property
    def relay_allowed(self) -> bool:
        return self._relay_released

    # ------------------------------------------------------------ QoS
    def on_stats(self, rtt_ms: float, loss: float = 0.0) -> dict:
        """喂一个统计样本。返回决策快照。"""
        return self.qos.feed_sample(rtt_ms, loss)

    def apply_preference(self, prefer: str) -> dict:
        self.qos.apply_preference(prefer)
        return self.targets()

    def targets(self) -> dict:
        """当前应当施加到编码器/采集器的参数。

        静态清晰度在这里参与计算：静止画面时按 `quality_bias` 缩放码率。
        """
        base = self.qos.snapshot()
        bias = self.sharp.quality_bias(self.qos.prefer)
        scaled = max(400_000, int(base["bitrate"] * bias["bitrateScale"]))
        return {
            "bitrate": scaled,
            "bitrateKbps": scaled // 1000,
            "fps": base["fps"],
            "maxWidth": base["width"],
            "level": base["level"],
            "prefer": base["prefer"],
            "baselineMs": base["baselineMs"],
            "sceneClass": self.sharp.last_class,
            "note": bias["note"],
        }

    def changed(self, now: float | None = None, min_interval: float = 1.5) -> bool:
        """距离上次应用是否够久（避免每 2s 都重建编码器上下文）。"""
        now = now if now is not None else time.time()
        if now - self._last_apply_at < min_interval:
            return False
        cur = self.targets()
        if (abs(cur["bitrate"] - self._applied["bitrate"])
                / max(1, self._applied["bitrate"]) > 0.12
                or cur["fps"] != self._applied["fps"]
                or cur["maxWidth"] != self._applied["width"]):
            self._last_apply_at = now
            self._applied = {
                "bitrate": cur["bitrate"],
                "fps": cur["fps"],
                "width": cur["maxWidth"],
            }
            return True
        return False

    # ------------------------------------------------------------ 输出
    def snapshot(self) -> dict:
        return {
            "path": self.path,
            "pathLabel": self.path_label,
            "window": self.window.snapshot(),
            "qos": self.qos.snapshot(),
            "sharp": self.sharp.snapshot(),
            "targets": self.targets(),
            "applied": dict(self._applied),
            "relayAllowed": self.relay_allowed,
            "p2pLocked": self.p2p_locked,
        }
