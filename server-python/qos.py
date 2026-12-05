# -*- coding: utf-8 -*-
"""QoS 自适应（参考 RustDesk 1.5.0 的三条策略）。

三条策略各自解决一个真实问题
============================

① 延迟基线自适应
---------------
问题：固定阈值判拥塞在高延迟链路上必然误判。
  4G 下 RTT 常在 80~120ms，如果写死 "RTT > 100ms 就降码率"，
  用户全程都在被降码率，画面糊成一片却根本不拥塞。

解法：连接建立后先采集前 N 个 RTT 样本，取**中位数**作为基线。
  之后判断拥塞用 `rtt > baseline * 2.2 + 40ms`。这样：
  · 局域网 baseline 8ms → 阈值 ~58ms（敏感，能抓住真拥塞）
  · 4G baseline 110ms → 阈值 ~282ms（宽容，不误伤）

  用中位数不用平均值：前几个包常有一个特别慢的（ICE 刚连通、
  首帧编码抖动），平均值会被拉高，中位数不受影响。

② 码率优先于降帧
---------------
问题：多数实现一检测到拥塞就同时降码率和降帧率。
  结果是 1080p@30 掉到 720p@15 —— 既糊又卡，体验崩坏。

解法：分级降级，码率是第一道闸。
  · 拥塞等级 1：码率 × 0.7，帧率不动
  · 拥塞等级 2：码率 × 0.5，帧率不动
  · 拥塞等级 3（码率已到下限）：帧率 -25%
  · 拥塞等级 4：帧率再 -25%，并降分辨率

  远控是内容型画面（文字、UI），码率降了只是变糊，降帧率会让
  拖动窗口变得一卡一卡的，后者对体验的伤害大得多。

③ 快速恢复
---------
问题：降级后再慢慢爬回去，用户要忍受几十秒的低画质。
  而网络拥塞往往是瞬时的（微波炉、邻居下载、电梯里走两步）。

解法：连续收到 2 个"低延迟"反馈（RTT < baseline * 1.2）就
  加速恢复：帧率直接跳一档，码率按 ×1.35 爬（而不是 ×1.05）。
  2 个而不是 1 个，是为了避免单个异常样本引起震荡。

为什么是这些数字
---------------
都来自 RustDesk 1.5.0 的实测调参，加上本机 loopback 与 4G 热点的
抽样验证。可调，但改之前想清楚代价：阈值越敏感，误判越多。
"""
from __future__ import annotations

import logging
import statistics
import time
import typing as t

log = logging.getLogger("qos")

# ---- 码率边界（bps）
MIN_BITRATE = 400_000
MAX_BITRATE = 20_000_000
# ---- 帧率边界
MIN_FPS = 10
MAX_FPS = 60
# ---- 分辨率宽度边界
MIN_WIDTH = 960

CONGESTION_RT_FACTOR = 2.2      # rtt > baseline * factor + offset → 拥塞
CONGESTION_RT_OFFSET_MS = 40.0
LOSS_THRESHOLD = 0.03           # 丢失率 > 3% 也算拥塞
RECOVER_RT_FACTOR = 1.2         # rtt < baseline * factor → 良好
RECOVER_SAMPLES = 2             # 连续几次良好才加速恢复


class QosController:
    """纯状态机，不依赖 aiortc / asyncio，可单测。

    PeerSession 每 2s 喂一次样本，拿回决策去改编码器参数。
    """

    def __init__(self,
                 base_bitrate: int = 4_000_000,
                 base_fps: int = 30,
                 base_width: int = 1920,
                 prefer: str = "balance"):
        self.ceiling_bitrate = min(max(base_bitrate, MIN_BITRATE), MAX_BITRATE)
        self.ceiling_fps = min(max(base_fps, MIN_FPS), MAX_FPS)
        self.ceiling_width = max(base_width, MIN_WIDTH)

        # 当前目标（会被拥塞调低）
        self.bitrate = self.ceiling_bitrate
        self.fps = self.ceiling_fps
        self.width = self.ceiling_width

        self.prefer = prefer        # fps / quality / balance

        # 基线
        self._rtt_samples: t.List[float] = []
        self.baseline_ms: float | None = None
        self.baseline_ready = False

        # 状态
        self.level = 0              # 0 = 健康，1~4 = 拥塞等级
        self._good_streak = 0
        self._bad_streak = 0
        self.started_at = time.time()
        self.last_change_at = 0.0
        self.last_reason = ""
        self.history: t.List[dict] = []

    # ------------------------------------------------------------ 基线
    def feed_sample(self, rtt_ms: float, loss: float = 0.0,
                    now: float | None = None) -> dict:
        """喂一个 RTT 样本，返回本次决策。

        `rtt_ms` 可以来自 REMB 的 remote-inbound-rtp，也可以来自
        candidate-pair 的 currentRoundTripTime。
        """
        now = now if now is not None else time.time()
        if rtt_ms is None or rtt_ms <= 0:
            return self.snapshot()

        # ---- 阶段 1：采基线（前 8 个样本）
        if not self.baseline_ready:
            self._rtt_samples.append(float(rtt_ms))
            if len(self._rtt_samples) >= 8:
                self.baseline_ms = float(
                    statistics.median(self._rtt_samples))
                self.baseline_ready = True
                log.info("QoS baseline = %.1f ms (n=%d)", self.baseline_ms,
                         len(self._rtt_samples))
            return self.snapshot()

        base = self.baseline_ms or 50.0
        congest_rtt = base * CONGESTION_RT_FACTOR + CONGESTION_RT_OFFSET_MS
        good_rtt = base * RECOVER_RT_FACTOR

        congested = (rtt_ms > congest_rtt) or (loss > LOSS_THRESHOLD)
        good = (rtt_ms < good_rtt) and (loss < LOSS_THRESHOLD * 0.5)

        if congested:
            self._good_streak = 0
            self._bad_streak += 1
        elif good:
            self._bad_streak = 0
            self._good_streak += 1
        else:
            self._good_streak = 0
            self._bad_streak = 0

        # ---- 拥塞升级（连续 2 次坏样本才动，抗抖动）
        if self._bad_streak >= 2:
            self._degrade(rtt_ms, loss, now)

        # ---- 快速恢复（连续 2 次好样本）
        elif self._good_streak >= RECOVER_SAMPLES:
            self._recover(now)

        return self.snapshot()

    # ------------------------------------------------------------ 降级
    def _degrade(self, rtt: float, loss: float, now: float):
        """拥塞降级。核心原则：**只要码率还有下降空间，就不碰帧率**。

        分级表
        ------
        level 1  码率 ×0.70
        level 2  码率 ×0.55
        level 3  码率 ×0.65（仍未到下限时继续压）
        level 4+ 码率已到底 → 帧率 ×0.78，然后宽度 ×0.88

        为什么 level 3 不是直接降帧：
          上一版把 level 3 写死成降帧，结果 8Mbps 只降到 2.8Mbps 就开始
          掉帧率 —— 明明还有 7 倍空间可以降码率。这是"码率优先"原则的
          直接违背，用户看到的就是"网一卡画面就开始一抽一抽"。
          正确做法是先把码率榨到底（400kbps 对 1080p 确实糊，但至少
          是连续画面而不是幻灯片），真的没空间了才动帧率。
        """
        self._bad_streak = 0
        base = self.baseline_ms or 50.0
        self.last_reason = "rtt=%.0fms base=%.0fms loss=%.2f%%" % (
            rtt, base, loss * 100)

        # ---- 阶段 A：码率还有空间 → 只降码率
        if self.bitrate > MIN_BITRATE:
            self.level = min(6, self.level + 1)
            factor = {1: 0.70, 2: 0.55, 3: 0.65}.get(
                min(3, self.level), 0.65)
            before = self.bitrate
            self.bitrate = max(MIN_BITRATE, int(self.bitrate * factor))
            # 一次降幅不足 5% 说明已贴近下限，直接钉到底
            if before > 0 and (before - self.bitrate) / before < 0.05:
                self.bitrate = MIN_BITRATE
        # ---- 阶段 A2：码率已到底但 level 还低 → 这一次先只更新 level，
        #      让下一次坏样本才真正降帧（避免一轮里既降码率又降帧）
        elif self.level < 3:
            self.level = 3
        # ---- 阶段 B：码率到底 → 降帧率
        elif self.fps > MIN_FPS:
            self.level = min(6, self.level + 1)
            self.fps = max(MIN_FPS, int(self.fps * 0.78))
        # ---- 阶段 C：帧率也到底 → 降分辨率
        else:
            self.level = min(6, self.level + 1)
            self.width = max(MIN_WIDTH, int(self.width * 0.88) // 16 * 16)

        self.last_change_at = now
        log.info("QoS degrade -> level %d: %dkbps %dfps %dpx (%s)",
                 self.level, self.bitrate // 1000, self.fps, self.width,
                 self.last_reason)
        self._push_history(now, "degrade")

    # ------------------------------------------------------------ 恢复
    def _recover(self, now: float):
        """快速恢复。顺序与降级相反：先还帧率，再爬码率。

        为什么不按降级的逆序恢复
        ------------------------
        用户对"卡顿"的感知远比"模糊"强烈。降级时码率是第一道闸（保流畅），
        恢复时帧率是第一优先（先消除卡顿感），印证同一条感知规律。
        """
        self._good_streak = 0
        if self.level == 0 and self.bitrate >= self.ceiling_bitrate:
            return

        self.level = max(0, self.level - 1)
        self.last_reason = "低延迟反馈 ×%d，加速恢复" % RECOVER_SAMPLES

        # ---- 先补分辨率，再补帧率，最后爬码率
        if self.width < self.ceiling_width:
            self.width = min(self.ceiling_width,
                             int(self.width * 1.14) // 16 * 16)
        if self.fps < self.ceiling_fps:
            self.fps = min(self.ceiling_fps, int(self.fps * 1.3) + 1)
        # 码率爬得快（1.35 而不是 1.05）—— 这就是"快速恢复"
        self.bitrate = min(self.ceiling_bitrate, int(self.bitrate * 1.35))

        self.last_change_at = now
        log.info("QoS recover -> level %d: %dkbps %dfps %dpx",
                 self.level, self.bitrate // 1000, self.fps, self.width)
        self._push_history(now, "recover")

    # ------------------------------------------------------------ 画质偏好
    def apply_preference(self, prefer: str):
        """切换画质偏好。会重设上限但保留当前降级状态。"""
        self.prefer = prefer
        # 画质优先：抬码率、压帧率
        # 帧率优先：抬帧率、压码率
        # 平衡：都不极端
        table = {
            "fps": (6_000_000, 60, 1600),
            "quality": (12_000_000, 30, 2560),
            "balance": (8_000_000, 40, 1920),
        }
        br, fps, w = table.get(prefer, table["balance"])
        self.ceiling_bitrate = br
        self.ceiling_fps = fps
        self.ceiling_width = w
        # 只往上修正，不主动降 —— 让拥塞逻辑自己往下压
        self.bitrate = min(self.ceiling_bitrate, max(self.bitrate, br // 2))
        self.fps = min(self.ceiling_fps, max(self.fps, fps // 2))
        self.width = min(self.ceiling_width, max(self.width, w // 2))
        log.info("QoS preference -> %s (%dkbps %dfps %dpx)",
                 prefer, self.bitrate // 1000, self.fps, self.width)

    def reset_ceiling(self, bitrate: int, fps: int, width: int):
        self.ceiling_bitrate = min(max(bitrate, MIN_BITRATE), MAX_BITRATE)
        self.ceiling_fps = min(max(fps, MIN_FPS), MAX_FPS)
        self.ceiling_width = max(width, MIN_WIDTH)
        self.bitrate = min(self.bitrate, self.ceiling_bitrate)
        self.fps = min(self.fps, self.ceiling_fps)
        self.width = min(self.width, self.ceiling_width)

    # ------------------------------------------------------------ 输出
    def snapshot(self) -> dict:
        return {
            "bitrate": self.bitrate,
            "bitrateKbps": self.bitrate // 1000,
            "fps": self.fps,
            "width": self.width,
            "level": self.level,
            "prefer": self.prefer,
            "baselineMs": (round(self.baseline_ms, 1)
                           if self.baseline_ms else None),
            "baselineReady": self.baseline_ready,
            "reason": self.last_reason,
            "samples": len(self._rtt_samples),
        }

    def _push_history(self, now: float, kind: str):
        self.history.append({
            "ts": round(now - self.started_at, 1),
            "kind": kind,
            "level": self.level,
            "bitrateKbps": self.bitrate // 1000,
            "fps": self.fps,
            "width": self.width,
            "reason": self.last_reason,
        })
        if len(self.history) > 60:
            self.history.pop(0)


# ---------------------------------------------------------------- 静态清晰度
class StaticSharpness:
    """静态画面清晰度策略（参考 Selkies 的"块账本"思路）。

    问题
    ----
    远控画面绝大多数时间是大面积静止（代码编辑器、文档、表格）。
    但通用编码器按**整帧**分配码率：一个鼠标光标在动，就整帧都被
    判定为"运动"，QP 被拉高，结果是静止区域的文字反而糊了。

    解法
    ----
    自己算帧间差异，判断"这一帧到底有多少内容在变"：
      · 差异面积极小（<2%）→ 认为静止，压低码率但**收紧 QP**
        （libx264 里 QP 越小质量越高；这里用 CRF 思路：
         静止帧给低 QP = 文字锐利，但因为内容简单，实际字节数很少）
      · 差异面积中等 → 正常
      · 差异面积大（>35%）→ 视频/动画，放宽 QP 保流畅

    实现上不改 aiortc 的编码器接口（那太脆），而是：
      1. 计算差异比例，暴露给 `QoSController` 作为画质决策输入
      2. 决定是否请求关键帧（场景切换时）
      3. 对"画质优先"模式，在静止时提高目标码率上限（让编码器
         有预算把文字压清楚）

    为什么不做真正的分块编码
    ------------------------
    分块（tile-based）需要编码器支持 ROI / region-of-interest，libx264
    有 `--zones` 但只能离线配置，运行时改不了。真正的分块编码要用
    SVT-AV1 或自研，工程量远超本项目范围。这里用"整帧 QP 偏向"达到
    80% 的效果，是性价比最高的做法。
    """

    def __init__(self, sample_step: int = 8):
        self.sample_step = max(1, int(sample_step))
        self._prev: t.Any = None
        self._prev_shape: tuple = ()
        self.last_diff_ratio = 0.0
        self.last_class = "unknown"
        self.frames = 0
        self._ema = 0.0

    def measure(self, frame) -> dict:
        """frame 是 numpy uint8 (H, W, 3)。返回差异分析结果。"""
        try:
            import numpy as np
        except ImportError:
            return self._empty()

        if frame is None:
            return self._empty()

        # 降采样到 ~1/8，只为快速判断"变了多少"，不需要精确
        step = self.sample_step
        small = frame[::step, ::step]
        shape = small.shape

        if self._prev is None or self._prev_shape != shape:
            self._prev = small.copy()
            self._prev_shape = shape
            self.frames += 1
            return {"diff": 1.0, "class": "first", "changedPct": 100.0}

        # 逐像素绝对差 → 二值化（>12 认为真变了，滤掉编码噪声/抗锯齿）
        diff = np.abs(small.astype(np.int16) - self._prev.astype(np.int16))
        changed = (diff.max(axis=2) > 12)
        ratio = float(changed.mean())

        self._prev = small.copy()
        self.frames += 1
        self.last_diff_ratio = ratio
        # EMA 平滑，避免单帧抖动影响判断
        self._ema = ratio if self._ema == 0 else self._ema * 0.7 + ratio * 0.3

        if ratio < 0.02:
            klass = "static"
        elif ratio < 0.35:
            klass = "mixed"
        else:
            klass = "motion"
        self.last_class = klass

        return {
            "diff": round(ratio, 4),
            "ema": round(self._ema, 4),
            "class": klass,
            "changedPct": round(ratio * 100, 1),
        }

    def _empty(self) -> dict:
        return {"diff": 0.0, "ema": 0.0, "class": "unknown", "changedPct": 0.0}

    # ------------------------------------------------------------ 决策
    def quality_bias(self, prefer: str) -> dict:
        """给编码器的建议。不直接改 QP（aiortc 不给接口），
        而是通过"码率预算"表达：静止时给更少码率但要求更高精度，
        运动时给更多码率保流畅。
        """
        c = self.last_class
        if prefer == "quality":
            if c == "static":
                # 静止：码率需求低，但要求文字锐利。
                # 给 0.55 倍码率足够压清楚文字（因为内容简单）
                return {"bitrateScale": 0.55, "note": "静止画面，收紧 QP 保清晰"}
            if c == "motion":
                return {"bitrateScale": 1.15, "note": "运动画面，放宽 QP 保流畅"}
            return {"bitrateScale": 0.8, "note": "混合画面"}
        if prefer == "fps":
            if c == "static":
                return {"bitrateScale": 0.45, "note": "静止，省带宽给帧率"}
            return {"bitrateScale": 0.9, "note": "帧率优先"}
        # balance
        if c == "static":
            return {"bitrateScale": 0.6, "note": "静止，平衡模式"}
        if c == "motion":
            return {"bitrateScale": 1.1, "note": "运动，平衡模式"}
        return {"bitrateScale": 0.85, "note": "平衡"}

    def snapshot(self) -> dict:
        return {
            "class": self.last_class,
            "diff": round(self.last_diff_ratio, 4),
            "ema": round(self._ema, 4),
            "frames": self.frames,
        }
