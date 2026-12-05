# -*- coding: utf-8 -*-
"""音频传输：被控端系统声音 → 控制端。

技术选型
--------
Windows 采集系统声音有三条路：

1. **WASAPI loopback**（正确做法）
   通过 `IAudioClient` 在环回模式下抓默认播放设备。这是所有商业远控
   （ToDesk / 向日葵）用的方案，无延迟、无驱动。
   Python 实现需要 `pyaudiowpatch`（PyAudio 的 WASAPI 分支）。

2. **Stereo Mix**
   声卡驱动提供的"立体声混音"录音设备。用户机器上经常被禁用或没有，
   不可靠。

3. **虚拟声卡（VB-Cable）**
   需要用户装驱动，商业软件绝不会要求这个。

本模块用 ①：`pyaudiowpatch` 采集 → 重采样到 48kHz 单声道 → OPUS 编码
（aiortc 的 AudioStreamTrack 直接吃 av.AudioFrame）。
pyaudiowpatch 装不上时自动降级为「无音频」，不影响视频和输入。

为什么单声道 48kHz
------------------
WebRTC 的 OPUS 协商默认就是 48kHz。立体声在远控里意义很小（主要是提示音、
视频人声），但码率翻倍。单声道 24kbps 已经够听清语音，对端解出来也不闷。
"""
from __future__ import annotations

import fractions
import logging
import queue
import threading
import time
import typing as t

import numpy as np

log = logging.getLogger("audio")

SAMPLE_RATE = 48000
CHANNELS = 1
FRAME_MS = 20                       # OPUS 标准帧长
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000      # 960


def _try_import_pyaudio():
    try:
        import pyaudiowpatch as pa       # 支持 WASAPI loopback
        return pa, "pyaudiowpatch"
    except ImportError:
        pass
    try:
        import pyaudio as pa             # 原版 PyAudio 没有 loopback
        return pa, "pyaudio"
    except ImportError:
        return None, "none"


class LoopbackCapture:
    """采系统声音到环形队列。独立线程，不阻塞 event loop。"""

    def __init__(self):
        self._pa = None
        self._stream = None
        self._thread: t.Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._q: queue.Queue = queue.Queue(maxsize=64)
        self._backend = "none"
        self._rate = SAMPLE_RATE
        self._channels = 2
        self._errors = 0
        self._captured = 0
        self.available = False
        self.device_name = ""

    # ---------------------------------------------------------- 探测
    def probe(self) -> dict:
        pa_mod, backend = _try_import_pyaudio()
        if pa_mod is None:
            return {"ok": False, "error": "缺少 pyaudiowpatch/pyaudio",
                    "backend": "none"}
        try:
            pa = pa_mod.PyAudio()
        except Exception as e:
            return {"ok": False, "error": str(e), "backend": backend}

        try:
            # 找默认输出设备的 loopback 副本
            dev = None
            if hasattr(pa, "get_default_wasapi_loopback"):
                dev = pa.get_default_wasapi_loopback()
            elif hasattr(pa, "get_loopback_device_info_generator"):
                dev = next(iter(pa.get_loopback_device_info_generator()), None)

            if dev is None:
                return {"ok": False,
                        "error": "没有可用的 WASAPI 环回设备（系统声音采集不可用）",
                        "backend": backend}

            info = {
                "ok": True,
                "backend": backend,
                "device": dev.get("name", ""),
                "rate": int(dev.get("defaultSampleRate", SAMPLE_RATE)),
                "channels": int(dev.get("maxInputChannels", 2)),
            }
            self.available = True
            self.device_name = info["device"]
            return info
        except Exception as e:
            return {"ok": False, "error": str(e), "backend": backend}
        finally:
            try:
                pa.terminate()
            except Exception:
                pass

    # ---------------------------------------------------------- 启停
    def start(self) -> t.Tuple[bool, str]:
        if self._thread and self._thread.is_alive():
            return True, "已在采集"
        probe = self.probe()
        if not probe.get("ok"):
            log.info("audio capture unavailable: %s", probe.get("error"))
            return False, probe.get("error", "unavailable")

        self._rate = int(probe.get("rate") or SAMPLE_RATE)
        self._channels = max(1, int(probe.get("channels") or 2))
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="AudioCapture")
        self._thread.start()
        return True, "系统声音采集中（%s）" % probe.get("device", "")

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
        try:
            if self._stream:
                self._stream.stop_stream()
                self._stream.close()
                self._stream = None
        except Exception:
            pass
        try:
            if self._pa:
                self._pa.terminate()
                self._pa = None
        except Exception:
            pass
        log.info("audio capture stopped")

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # ---------------------------------------------------------- 采集线程
    def _run(self):
        pa_mod, backend = _try_import_pyaudio()
        if pa_mod is None:
            return
        self._backend = backend
        try:
            self._pa = pa_mod.PyAudio()
            dev = None
            if hasattr(self._pa, "get_default_wasapi_loopback"):
                dev = self._pa.get_default_wasapi_loopback()
            if dev is None:
                log.warning("loopback device lost")
                return

            chunk = 512
            self._stream = self._pa.open(
                format=pa_mod.paInt16,
                channels=self._channels,
                rate=self._rate,
                frames_per_buffer=chunk,
                input=True,
                input_device_index=dev["index"],
            )
            log.info("audio stream open: %d Hz x%d ch", self._rate,
                     self._channels)

            while not self._stop.is_set():
                try:
                    raw = self._stream.read(chunk, exception_on_overflow=False)
                except Exception as e:
                    self._errors += 1
                    log.debug("audio read error: %s", e)
                    time.sleep(0.05)
                    continue
                pcm = np.frombuffer(raw, dtype=np.int16)
                if self._channels > 1:
                    pcm = pcm.reshape(-1, self._channels).mean(axis=1)
                samples = pcm.astype(np.int16)
                with_queue = samples
                try:
                    self._q.put_nowait(with_queue)
                    self._captured += len(samples)
                except queue.Full:
                    # 消费端跟不上就丢最旧的，绝不阻塞采集
                    try:
                        self._q.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        self._q.put_nowait(with_queue)
                    except queue.Full:
                        pass
        except Exception as e:
            log.warning("audio thread failed: %s", e)
            self._errors += 1
        finally:
            try:
                if self._stream:
                    self._stream.stop_stream()
                    self._stream.close()
            except Exception:
                pass
            self._stream = None

    # ---------------------------------------------------------- 取帧
    def read_frame(self, timeout: float = 0.5) -> t.Optional[np.ndarray]:
        """凑够 FRAME_SAMPLES 个采样。不够就补静音，保证节奏稳定。"""
        deadline = time.time() + timeout
        parts: t.List[np.ndarray] = []
        got = 0
        while got < FRAME_SAMPLES and time.time() < deadline:
            try:
                blk = self._q.get(timeout=0.05)
            except queue.Empty:
                if parts:
                    break
                continue
            parts.append(blk)
            got += len(blk)

        if not parts:
            return None
        data = np.concatenate(parts) if len(parts) > 1 else parts[0]

        # 重采样到 48kHz（线性插值够用，OPUS 对音质不敏感）
        if self._rate != SAMPLE_RATE and len(data) > 1:
            n_out = max(1, int(len(data) * SAMPLE_RATE / self._rate))
            idx = np.linspace(0, len(data) - 1, n_out)
            data = np.interp(idx, np.arange(len(data)), data).astype(np.int16)

        if len(data) < FRAME_SAMPLES:
            data = np.pad(data, (0, FRAME_SAMPLES - len(data)))
        elif len(data) > FRAME_SAMPLES:
            data = data[:FRAME_SAMPLES]
        return data

    def stats(self) -> dict:
        return {
            "running": self.running,
            "backend": self._backend,
            "device": self.device_name,
            "rate": self._rate,
            "samples": self._captured,
            "errors": self._errors,
            "queue": self._q.qsize(),
        }


# ---- aiortc 可选依赖：没装也能 import 本模块（网络电话/音频不可用而已）
try:
    from aiortc import AudioStreamTrack as _BaseAudioTrack
except Exception:                                   # aiortc 没装
    class _BaseAudioTrack:                          # type: ignore
        kind = "audio"

        def __init__(self):
            pass

        def stop(self):
            pass


class PcmAudioTrack(_BaseAudioTrack):
    """系统声音 → OPUS（由 aiortc 自动编码）。

    `read_frame` 是阻塞的，必须 run_in_executor，否则整条 event loop
    被音频线程拖住，视频立刻掉帧。
    """

    kind = "audio"

    def __init__(self, capture: LoopbackCapture):
        super().__init__()
        self._capture = capture
        self._pts = 0

    async def recv(self):
        import asyncio

        import av

        loop = asyncio.get_running_loop()
        data = await loop.run_in_executor(None, self._capture.read_frame, 0.5)
        if data is None:
            data = np.zeros(FRAME_SAMPLES, dtype=np.int16)

        arr = data.reshape(1, -1)            # (channels=1, samples)
        frame = av.AudioFrame.from_ndarray(arr, format="s16", layout="mono")
        frame.sample_rate = SAMPLE_RATE
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, SAMPLE_RATE)
        self._pts += FRAME_SAMPLES
        return frame


class AudioManager:
    """进程级单例：省得每次连都重新探测设备。"""

    def __init__(self):
        self.capture = LoopbackCapture()
        self.track: t.Optional[PcmAudioTrack] = None
        self._enabled = False
        self._probe: t.Optional[dict] = None

    def probe(self) -> dict:
        if self._probe is None:
            self._probe = self.capture.probe()
        return self._probe

    def enable(self, on: bool) -> t.Tuple[bool, str]:
        if not on:
            self.capture.stop()
            self._enabled = False
            return True, "系统声音已关闭"
        ok, msg = self.capture.start()
        self._enabled = ok
        return ok, msg

    def get_track(self) -> t.Optional[PcmAudioTrack]:
        if not self._enabled:
            return None
        if self.track is None:
            self.track = PcmAudioTrack(self.capture)
        return self.track

    def stop_track(self):
        if self.track:
            try:
                self.track.stop()
            except Exception:
                pass
            self.track = None

    @property
    def enabled(self) -> bool:
        return self._enabled and self.capture.running

    def status(self) -> dict:
        p = self.probe()
        return {
            "available": bool(p.get("ok")),
            "reason": p.get("error", ""),
            "enabled": self.enabled,
            "capture": self.capture.stats(),
        }
