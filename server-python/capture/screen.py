# -*- coding: utf-8 -*-
"""屏幕采集：mss 抓屏 → numpy RGB，只保留最新帧。

三个必须遵守的约束（交接文档实测得出）
----------------------------------------
1. mss 实例必须在**创建它的线程**里使用，跨线程会抛
   `mss.exception.ScreenShotError`。所以采集独占一条线程，实例在
   该线程内创建、重建。
2. 队列只放最新一帧，旧的直接丢弃。WebRTC 编码永远追不上 60fps 的
   抓屏，堆队列只会让延迟线性增长。
3. 分辨率变化（换显示器、改缩放、拔投影）必须能被上层感知，
   控制端坐标换算要用它。
"""
from __future__ import annotations

import logging
import threading
import time

import numpy as np

log = logging.getLogger("capture.screen")


class ScreenGrabber:
    """单线程采集器。start() 后由线程自己维护 mss 实例。"""

    def __init__(self, fps: int = 30, max_width: int = 0):
        self._fps = max(1, min(int(fps), 120))
        self._max_width = int(max_width or 0)
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._frame: np.ndarray | None = None
        self._frame_seq = 0
        self._new_frame = threading.Event()
        self._screen = (1920, 1080)
        self._monitor = None
        self._monitor_index = 0
        self._need_rebuild = False
        self._errors = 0
        self._captured = 0
        self._last_capture_ts = 0.0
        self._actual_fps = 0.0
        self._scale = 1.0

    # ------------------------------------------------------------ 属性
    @property
    def size(self) -> tuple[int, int]:
        with self._lock:
            return self._screen

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    @property
    def stats(self) -> dict:
        with self._lock:
            return {"captured": self._captured, "errors": self._errors,
                    "fps": round(self._actual_fps, 1), "scale": self._scale,
                    "screen": list(self._screen),
                    "monitor": self._monitor_index}

    # ------------------------------------------------------------ 参数
    def set_fps(self, fps: int) -> int:
        with self._lock:
            self._fps = max(1, min(int(fps), 120))
            return self._fps

    def set_max_width(self, max_width: int) -> int:
        with self._lock:
            self._max_width = max(0, int(max_width or 0))
            return self._max_width

    def set_monitor(self, index: int):
        """切换推流的显示器。采集线程会在下一轮重建 mss 与采集区。"""
        with self._lock:
            self._monitor_index = int(index)
            self._need_rebuild = True
        self._new_frame.set()

    @property
    def fps(self) -> int:
        with self._lock:
            return self._fps

    @property
    def max_width(self) -> int:
        with self._lock:
            return self._max_width

    # ------------------------------------------------------------ 生命周期
    def start(self):
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="ScreenGrabber")
        self._thread.start()
        # 等首帧，最长 3 秒
        for _ in range(60):
            if self._frame is not None:
                break
            time.sleep(0.05)

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None

    # ------------------------------------------------------------ 取帧
    def latest(self) -> np.ndarray | None:
        """拿当前最新帧（不等待，不阻塞）。"""
        with self._lock:
            return self._frame

    def wait_frame(self, last_seq: int, timeout: float = 0.2):
        """等一帧比 last_seq 更新的画面，返回 (frame, seq)。

        编码器用这个而不是忙轮询：画面静止时 mss 也能出帧，
        但我们只在有新帧时唤醒，省 CPU。
        """
        deadline = time.time() + timeout
        while True:
            with self._lock:
                if self._frame_seq != last_seq and self._frame is not None:
                    return self._frame, self._frame_seq
            if time.time() >= deadline:
                with self._lock:
                    if self._frame is not None:
                        return self._frame, self._frame_seq
                return None, last_seq
            self._new_frame.wait(0.01)
            self._new_frame.clear()

    # ------------------------------------------------------------ 采集线程
    def _run(self):
        import mss

        sct = None
        mon = None
        last_ts = 0.0
        ema_fps = 0.0

        while not self._stop.is_set():
            # ---- 切屏：强制重建采集区
            if self._need_rebuild:
                with self._lock:
                    self._need_rebuild = False
                try:
                    if sct is not None:
                        sct.close()
                except Exception:
                    pass
                sct = None

            # ---- 采集区
            if sct is None:
                try:
                    sct = mss.mss()
                    idx = max(0, min(int(self._monitor_index),
                                     len(sct.monitors) - 1))
                    mon = sct.monitors[idx + 1 if idx + 1 < len(sct.monitors)
                                       else 1]
                    with self._lock:
                        self._screen = (int(mon["width"]), int(mon["height"]))
                        self._monitor = mon
                    log.info("screen monitor[%d]: %dx%d at (%d,%d)", idx,
                             mon["width"], mon["height"], mon["left"], mon["top"])
                except Exception as e:
                    self._bump_error()
                    log.warning("mss init failed: %s", e)
                    time.sleep(1.0)
                    continue

            t0 = time.time()
            try:
                shot = sct.grab(mon)
            except Exception as e:
                # 显示器拓扑变化 / 锁屏切换会话 → 重建实例
                self._bump_error()
                log.warning("grab failed (%s), rebuilding mss", e)
                try:
                    sct.close()
                except Exception:
                    pass
                sct = None
                time.sleep(0.2)
                continue

            # ---- RGB 转换，不经过 PIL
            try:
                buf = np.frombuffer(shot.rgb, dtype=np.uint8)
                frame = buf.reshape(shot.height, shot.width, 3)
            except Exception as e:
                self._bump_error()
                log.warning("reshape failed: %s", e)
                continue

            if frame.shape[1] != int(mon["width"]):
                with self._lock:
                    self._screen = (int(shot.width), int(shot.height))
                    self._monitor = {"left": mon["left"], "top": mon["top"],
                                     "width": shot.width, "height": shot.height}

            # ---- 降采样（按 max_width）
            mw = self._max_width
            if mw and frame.shape[1] > mw:
                frame = _resize_rgb(frame, mw)
                with self._lock:
                    self._scale = frame.shape[1] / max(1, shot.width)
            else:
                with self._lock:
                    self._scale = 1.0

            # ---- 交给消费方（只留最新）
            with self._lock:
                self._frame = frame
                self._frame_seq += 1
                self._captured += 1
                self._last_capture_ts = time.time()
            self._new_frame.set()

            # ---- 帧率统计
            now = time.time()
            if last_ts:
                inst = 1.0 / max(1e-6, now - last_ts)
                ema_fps = inst if ema_fps == 0 else ema_fps * 0.9 + inst * 0.1
                with self._lock:
                    self._actual_fps = ema_fps
            last_ts = now

            # ---- 帧率控制
            interval = 1.0 / max(1, self._fps)
            spent = time.time() - t0
            if spent < interval:
                self._stop.wait(interval - spent)

        try:
            if sct is not None:
                sct.close()
        except Exception:
            pass
        log.info("screen grabber stopped (%d frames)", self._captured)

    def _bump_error(self):
        with self._lock:
            self._errors += 1


def _resize_rgb(frame: np.ndarray, target_w: int) -> np.ndarray:
    """最近邻降采样（够快、无额外依赖，画面质量由 H.264 补回来）。

    用整数步长抽样，避免 PIL 转 numpy 的来回拷贝。
    """
    h, w = frame.shape[:2]
    ratio = w / float(target_w)
    if ratio <= 1.0:
        return frame
    new_h = max(2, int(round(h / ratio)))
    ys = np.linspace(0, h - 1, new_h).astype(np.int32)
    xs = np.linspace(0, w - 1, target_w).astype(np.int32)
    return frame[ys][:, xs]


def probe_screen_size() -> tuple[int, int]:
    """只问尺寸，不抓图。"""
    try:
        import mss
        with mss.mss() as s:
            m = s.monitors[1]
            return int(m["width"]), int(m["height"])
    except Exception as e:
        log.warning("probe_screen_size failed: %s", e)
        return 1920, 1080
