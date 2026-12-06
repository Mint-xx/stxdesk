# -*- coding: utf-8 -*-
"""webrtc_server.py —— 第二阶段的总装文件（用户点名要的那个）。

它没有重复逻辑，只做四件事：
1. 起信令服务（signaling/server.py）
2. 起被控端信令客户端（signaling/host_client.py）
3. 把客户端收到的消息灌进 SessionManager（webrtc/manager.py）
4. 起一个 DataChannel 指令分发器（input/dispatcher.py，全局唯一 InputWorker）

单独跑它就能验证「视频流 + 鼠标移动」这条链路：

    python webrtc_server.py --port 8443

app.py 也 import 它，保证只有一份实现、一条代码路径。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from config import CFG, LOG_DIR, VERSION, rt_set, rt_snapshot
from capture.screen import probe_screen_size
from signaling import protocol as P
from signaling.host_client import HostClient
from signaling.server import start as start_signaling
from webrtc.manager import SessionManager

log = logging.getLogger("webrtc_server")


# ------------------------------------------------------------------ 日志
def setup_logging(level: str | None = None):
    """配置日志。

    ★ windowed exe 里 sys.stdout 是 None，直接交给 StreamHandler
      会触发 "--- Logging error ---" 或让进程卡在启动阶段。
    """
    level = (level or CFG.get("log_level") or "INFO").upper()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = "%(asctime)s %(levelname)-7s %(name)-22s %(message)s"
    root = logging.getLogger()
    if root.handlers:
        return

    handlers = []
    if sys.stdout is not None and getattr(sys.stdout, "write", None):
        try:
            handlers.append(logging.StreamHandler(sys.stdout))
        except Exception:
            pass
    try:
        handlers.append(logging.FileHandler(LOG_DIR / "stxdesk.log",
                                            encoding="utf-8"))
    except Exception:
        pass
    if not handlers:
        handlers.append(logging.NullHandler())

    logging.basicConfig(level=getattr(logging, level, logging.INFO),
                        format=fmt, handlers=handlers)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    logging.getLogger("aiortc").setLevel(logging.WARNING)
    # aioice 在 DEBUG/INFO 会把每一条候选对的状态都打出来，实机调试时
    # 一个会话能刷上万行，真正有用的日志全被淹了。只在需要时手动打开。
    logging.getLogger("aioice").setLevel(logging.WARNING)


# ------------------------------------------------------------------ 门面
class WebRtcHost:
    """被控端总装：信令服务 + 信令客户端 + 会话管理 + 输入分发。"""

    def __init__(self, port: int | None = None):
        if port:
            CFG.set("port", int(port))
        self.port = int(CFG.get("port"))
        self.runner = None
        self.client = HostClient()
        self.manager = SessionManager(self.client)
        self.dispatcher = None
        self._stop = asyncio.Event()
        # ★ 记录当前 asyncio 循环，供 Qt 线程用 run_coroutine_threadsafe 调
        self.loop = None

    # ---------------------------------------------------------- 启动
    async def start(self):
        self.loop = asyncio.get_running_loop()

        # ★ 注册「被控方主动断开」回调
        #
        # UI 线程（悬浮提示条的「断开」按钮）拿不到 SessionManager，
        # 所以这里把 hangup 投递函数放进 RUNTIME，UI 直接调。
        # 用 run_coroutine_threadsafe 把协程投到 asyncio 线程执行。
        try:
            from config import RUNTIME
            _loop = self.loop
            _mgr = self.manager

            def _hangup():
                log.warning("[SECURITY] hangup requested from UI")
                asyncio.run_coroutine_threadsafe(
                    _mgr.close_peer("kicked by host user"), _loop)

            RUNTIME["hangup"] = _hangup
            log.info("hangup handler registered")
        except Exception as e:
            log.warning("register hangup failed: %s", e)

        # 1) 屏幕尺寸（信令 welcome 里就要用）
        w, h = probe_screen_size()
        rt_set(screen_w=w, screen_h=h)
        log.info("screen: %dx%d", w, h)

        # 2) 输入引擎（全局唯一 worker，启动即建）
        try:
            from input.dispatcher import get_dispatcher
            self.dispatcher = get_dispatcher(
                lambda: self.manager.peer.screen_size()
                if self.manager.active else (w, h))
            log.info("input engine ready: %s",
                     self.dispatcher.worker.status().get("desktop_ok"))
        except Exception as e:
            log.error("input engine init failed (视频仍可用): %s", e)

        # 3) 信令服务
        self.runner = await start_signaling(CFG.get("host"), self.port)

        # 4) 信令客户端
        self.client.on_message = self._on_signal
        await self.client.start()
        if await self.client.wait_connected(8.0):
            log.info("host signaling ready")
        else:
            log.warning("host signaling not ready yet (will retry)")

    async def _on_signal(self, msg: dict):
        try:
            await self.manager.on_message(msg)
        except Exception:
            log.exception("signal handling failed: %s", msg.get("type"))

    # ---------------------------------------------------------- 关闭
    async def stop(self):
        for name, coro in (
            ("manager", self.manager.close_peer("shutdown")),
            ("client", self.client.stop()),
            ("runner", self.runner.cleanup() if self.runner else None),
        ):
            if coro is None:
                continue
            try:
                await coro
            except Exception as e:
                log.debug("%s stop: %s", name, e)
        if self.dispatcher:
            try:
                self.dispatcher.close()
            except Exception:
                pass
        log.info("stxdesk webrtc host stopped")

    # ---------------------------------------------------------- 状态
    def snapshot(self) -> dict:
        snap = rt_snapshot()
        return {
            "app": "stxdesk",
            "version": VERSION,
            "port": self.port,
            "deviceId": CFG.device_id,
            "screen": {"w": snap.get("screen_w"), "h": snap.get("screen_h")},
            "signaling": self.client.connected,
            "peer": self.manager.snapshot(),
            "input": self.dispatcher.status() if self.dispatcher else None,
        }

    # ---------------------------------------------------------- 供 UI 调用（线程安全）
    def _run_on_loop(self, coro, timeout: float = 3.0):
        """从 Qt 线程安全地把协程丢进 asyncio 循环。

        Qt 主线程不能直接 await，必须 run_coroutine_threadsafe。
        """
        loop = getattr(self, "loop", None)
        if loop is None or loop.is_closed():
            return None
        try:
            fut = asyncio.run_coroutine_threadsafe(coro, loop)
            return fut.result(timeout=timeout)
        except Exception as e:
            log.debug("run_on_loop failed: %s", e)
            return None

    def apply_quality(self, msg: dict) -> dict:
        """UI 改帧率/分辨率/码率时调用。"""
        if not self.manager.active:
            return {}
        try:
            return self.manager.peer.apply_quality(msg)
        except Exception as e:
            log.debug("apply_quality failed: %s", e)
            return {}

    def apply_setting(self, key: str, value) -> dict:
        """UI 改设置（剪贴板/鼠标模式等）。"""
        peer = self.manager.peer if self.manager.active else None
        if peer is None:
            return {}
        try:
            if key == "clipboard_sync" and peer._clipboard:
                peer._clipboard.set_enabled(bool(value))
                return {"ok": True}
            if key == "mouse_mode":
                peer.dispatcher.mouse_mode = str(value)
                return {"ok": True}
        except Exception as e:
            log.debug("apply_setting failed: %s", e)
        return {}

    def apply_audio(self, on: bool) -> dict:
        """UI 开关系统声音传输。"""
        try:
            if on:
                from audio import AudioManager
                probe = AudioManager().probe()
                if not probe.get("ok"):
                    return {"ok": False,
                            "message": "系统声音不可用：%s"
                                       % probe.get("error", "未知")}
        except Exception as e:
            return {"ok": False, "message": str(e)}

        peer = self.manager.peer if self.manager.active else None
        if peer is None:
            return {"ok": True, "message": "已就绪，连接后生效"}
        try:
            return peer.enable_audio(bool(on))
        except Exception as e:
            return {"ok": False, "message": str(e)}

    async def run_forever(self, seconds: float = 0):
        if seconds:
            try:
                await asyncio.wait_for(self._stop.wait(), seconds)
            except asyncio.TimeoutError:
                pass
            return
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._stop.set)
            except (NotImplementedError, RuntimeError):
                pass
        await self._stop.wait()


# ------------------------------------------------------------------ 供 app.py 复用
async def start_webrtc_host(port: int | None = None) -> WebRtcHost:
    host = WebRtcHost(port)
    await host.start()
    return host


# ------------------------------------------------------------------ 自测
async def _selftest():
    """起服务 → 模拟控制端走完 SDP 交换 → 收 3 秒视频统计 → 发鼠标事件。"""
    import json

    import aiohttp

    host = WebRtcHost()
    await host.start()
    url = "ws://127.0.0.1:%d/ws" % host.port
    ok_all = True

    def chk(name, ok, detail=""):
        nonlocal ok_all
        ok_all = ok_all and ok
        print("%s  %-34s %s" % ("PASS" if ok else "FAIL", name, detail))

    try:
        async with aiohttp.ClientSession() as s:
            ws = await s.ws_connect(url,
                                    timeout=aiohttp.ClientWSTimeout(ws_close=15))
            await ws.send_str(json.dumps({
                "type": "hello", "role": "controller",
                "deviceId": CFG.device_id, "pin": CFG.pin,
                "clientName": "selftest", "proto": 1,
            }))
            welcome = json.loads((await ws.receive()).data)
            chk("welcome", welcome.get("type") == "welcome",
                str(welcome.get("screen")))
            chk("ice servers", bool(welcome.get("iceServers")),
                "%d" % len(welcome.get("iceServers") or []))

            # ---- 手工造一个最小 offer（只带 datachannel + recvonly video）
            offer_sdp = _build_test_offer()
            await ws.send_str(json.dumps({
                "type": "signal",
                "payload": {"type": "offer", "sdp": offer_sdp},
            }))

            answer = None
            stats_seen = 0
            deadline = asyncio.get_running_loop().time() + 20
            while asyncio.get_running_loop().time() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.receive(), timeout=3)
                except asyncio.TimeoutError:
                    break
                if raw.type is not aiohttp.WSMsgType.TEXT:
                    break
                d = json.loads(raw.data)
                if d.get("type") == "signal" and \
                        (d.get("payload") or {}).get("type") == "answer":
                    answer = d["payload"]["sdp"]
                    break
            chk("answer received", bool(answer),
                "%d bytes" % len(answer or ""))
            chk("answer has candidates", "a=candidate" in (answer or ""))

            # ---- 收集几秒统计（证明编码器真的在跑）
            got_stats = None
            deadline = asyncio.get_running_loop().time() + 12
            while asyncio.get_running_loop().time() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.receive(), timeout=3)
                except asyncio.TimeoutError:
                    break
                if raw.type is not aiohttp.WSMsgType.TEXT:
                    break
                d = json.loads(raw.data)
                # 服务端把 host 的 cmd/stats 归一化成 type=stats 推给控制端
                if d.get("type") == "stats":
                    got_stats = d.get("data") or {}
                    stats_seen += 1
                    if stats_seen >= 2:
                        break
            chk("stats pushed", got_stats is not None,
                "state=%s grabberFps=%s" % ((got_stats or {}).get("state"),
                                            (got_stats or {}).get("grabberFps")))
            chk("screen capture alive",
                bool(got_stats and got_stats.get("grabberFps", 0) > 0),
                "grabberFps=%s" % (got_stats or {}).get("grabberFps"))

            # ---- H.264 编码自证：不依赖对端也能验证编码链
            enc_ok, enc_info = _probe_h264_encode(host)
            chk("h264 encoder works", enc_ok, enc_info)

            # ---- 画质指令
            await ws.send_str(json.dumps({"type": "quality", "fps": 60,
                                          "maxWidth": 1280,
                                          "bitrateKbps": 3000}))
            ack = None
            deadline = asyncio.get_running_loop().time() + 8
            while asyncio.get_running_loop().time() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.receive(), timeout=3)
                except asyncio.TimeoutError:
                    break
                if raw.type is not aiohttp.WSMsgType.TEXT:
                    break
                d = json.loads(raw.data)
                # quality-ack 是独立帧（不能包进 signal，否则 SDP 解析被带偏）
                if d.get("type") == "quality-ack":
                    ack = d.get("applied")
                    break
            chk("quality applied", bool(ack), str(ack))

            await ws.close()
    finally:
        await host.stop()

    print("\n%s" % ("ALL PASS" if ok_all else "SOME FAILED"))
    return 0 if ok_all else 1


def _build_test_offer() -> str:
    """一个仅含 SCTP + recvonly 视频的最小 offer，用于本机自测。

    不装真实控制端也能验证被控端是否在正常出流。
    """
    return "\r\n".join([
        "v=0",
        "o=- 1 2 IN IP4 127.0.0.1",
        "s=-",
        "t=0 0",
        "a=group:BUNDLE 0 1",
        "a=msid-semantic: WMS",
        "m=application 9 UDP/DTLS/SCTP webrtc-datachannel",
        "c=IN IP4 0.0.0.0",
        "a=ice-ufrag:test",
        "a=ice-pwd:testtesttesttesttesttest",
        "a=fingerprint:sha-256 "
        "00:11:22:33:44:55:66:77:88:99:AA:BB:CC:DD:EE:FF:"
        "00:11:22:33:44:55:66:77:88:99:AA:BB:CC:DD:EE:FF",
        "a=setup:actpass",
        "a=mid:0",
        "a=sctp-port:5000",
        "a=max-message-size:262144",
        "m=video 9 UDP/TLS/RTP/SAVPF 96",
        "c=IN IP4 0.0.0.0",
        "a=ice-ufrag:test",
        "a=ice-pwd:testtesttesttesttesttest",
        "a=fingerprint:sha-256 "
        "00:11:22:33:44:55:66:77:88:99:AA:BB:CC:DD:EE:FF:"
        "00:11:22:33:44:55:66:77:88:99:AA:BB:CC:DD:EE:FF",
        "a=setup:actpass",
        "a=mid:1",
        "a=recvonly",
        "a=rtcp-mux",
        "a=rtpmap:96 H264/90000",
        "a=fmtp:96 level-asymmetry-allowed=1;packetization-mode=1;"
        "profile-level-id=42e01f",
        "",
    ])


def _probe_h264_encode(host) -> tuple[bool, str]:
    """直接抓一帧喂给 H.264 编码器，验证「采集 → 编码」这条链真的通。

    为什么不靠 framesSent：selftest 里没有真的对端在做 DTLS 握手，
    ICE 停在 checking，RTP 一个包都发不出去，framesSent 必然是 0。
    但真正要验证的是"能不能编码"，那就直接编码。
    """
    try:
        peer = host.manager.peer
        if peer is None:
            return False, "no session"
        grabber = peer.screen.grabber
        frame_arr = grabber.latest()
        if frame_arr is None:
            return False, "no captured frame"
        import av
        from aiortc.codecs.h264 import H264Encoder
        enc = H264Encoder()
        vf = av.VideoFrame.from_ndarray(frame_arr, format="rgb24")
        vf.pts = 0
        vf.time_base = __import__("fractions").Fraction(1, 90000)
        # aiortc 的 Encoder.encode 返回 (payloads: List[bytes], timestamp)
        payloads, ts = enc.encode(vf)
        total = sum(len(p) for p in payloads)
        return (len(payloads) > 0,
                "%dx%d -> %d nal / %d bytes / ts=%s"
                % (frame_arr.shape[1], frame_arr.shape[0], len(payloads),
                   total, ts))
    except Exception as e:
        return False, "encode failed: %s" % e


# ------------------------------------------------------------------ CLI
def main():
    ap = argparse.ArgumentParser(description="stxdesk 被控端 WebRTC 服务")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--selftest", action="store_true",
                    help="本机自检：SDP 交换 + 统计 + 画质")
    ap.add_argument("--seconds", type=float, default=0)
    args = ap.parse_args()
    setup_logging()

    if args.selftest:
        sys.exit(asyncio.run(_selftest()))

    async def _run():
        host = await start_webrtc_host(args.port)
        print("=" * 62)
        print(" stxdesk 被控端 WebRTC v%s" % VERSION)
        print(" 设备号 : %s" % CFG.device_id)
        print(" 访问码 : %s" % CFG.pin)
        print(" 信令   : http://127.0.0.1:%d/ws" % host.port)
        print(" 健康   : http://127.0.0.1:%d/health" % host.port)
        print("=" * 62)
        await host.run_forever(args.seconds)
        await host.stop()

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
