# -*- coding: utf-8 -*-
"""PeerSession：一个控制端对应一条 RTCPeerConnection（全功能版）。

职责
----
* 推视频轨（ScreenTrack）+ 可选音频轨（PcmAudioTrack）
* 三条 DataChannel：
    `input`  输入事件、设置、动作、剪贴板（可靠有序、低延迟）
    `bulk`   文件传输（可靠有序、带背压）
    `ctrl`   控制面：画质协商、统计、心跳
* 收 JSON → InputDispatcher / FileServer / ClipboardBridge
* 定时 getStats → 通过信令回传控制端

协商方向
--------
**控制端发 offer，被控端回 answer**。好处：
1. 被控端不必在无人连接时占编码资源；
2. 控制端重连就是重发 offer，被控端整体重建 session，状态永远干净；
3. Android 侧 offer 生成 API 更直观。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import typing as t

from aiortc import (RTCConfiguration, RTCIceServer, RTCPeerConnection,
                    RTCSessionDescription)

from config import CFG, rt_set
from capture.screen_track import ScreenTrackFactory
from connect_mode import ICE_HOST_ONLY, ice_servers_for
from webrtc.h264_patch import patch_h264_sdp, set_encoder_fps
from webrtc.qos_pipeline import QosPipeline

log = logging.getLogger("webrtc.peer")

STATS_INTERVAL = 2.0
DC_INPUT = "input"
DC_BULK = "bulk"
DC_CTRL = "ctrl"
GATHER_TIMEOUT = 4.0


def build_rtc_config(ice_policy: str = "all") -> RTCConfiguration:
    """按 ICE 策略生成配置。

    · all  → STUN + TURN（ID 模式，需要穿透）
    · host → 空列表（IP 直连，只用本机网卡地址）

    ★ host 策略下必须把 STUN 也去掉。STUN 会探测公网映射地址，
      一旦拿到 srflx 候选，aiortc 就会尝试打公网洞，局域网内反而
      绕远 —— 那正是用户选 IP 直连想避免的。
    """
    servers = []
    if ice_policy != ICE_HOST_ONLY:
        for srv in CFG.ice_servers():
            urls = srv.get("urls")
            if isinstance(urls, str):
                urls = [urls]
            servers.append(RTCIceServer(
                urls=list(urls),
                username=srv.get("username"),
                credential=srv.get("credential"),
            ))
    else:
        log.info("ICE policy=host: no STUN/TURN (direct mode)")
    return RTCConfiguration(iceServers=servers)


class PeerSession:
    def __init__(self, send_signal, on_closed=None, session_id: str = "",
                 ice_policy: str = "all", prefer: str = "balance",
                 direct_window_ms: int = 1500):
        self.session_id = session_id or "s%d" % int(time.time())
        self._send_signal = send_signal
        self._on_closed = on_closed
        self.ice_policy = ice_policy

        self.pc = RTCPeerConnection(build_rtc_config(ice_policy))
        self._closed = False
        self._remote_set = False
        self._ice_pending: list[dict] = []
        self._datachannels: dict[str, t.Any] = {}
        self._stats_task: asyncio.Task | None = None
        self._last_stats: dict = {}
        self.state = "new"
        self.created_at = time.time()

        # ---- QoS 管线（延迟基线 / 码率优先降级 / 快速恢复 / 静态清晰度）
        self.qos = QosPipeline(
            ice_policy=ice_policy,
            prefer=prefer,
            base_bitrate=int(CFG.get("video_bitrate_kbps", 4000)) * 1000,
            base_fps=int(CFG.get("fps", 30)),
            base_width=int(CFG.get("max_width", 1920)),
            direct_window_ms=direct_window_ms,
        )

        # ---- 采集 + 轨道
        self.screen = ScreenTrackFactory(
            fps=int(CFG.get("fps", 30)),
            max_width=int(CFG.get("max_width", 1920)),
            qos_pipeline=self.qos)
        self.track = self.screen.start()
        set_encoder_fps(self.screen.grabber.fps)
        # ★ 先加轨道再协商，否则 SDP 里没有 m=video
        self.video_sender = self.pc.addTrack(self.track)
        self._prefer_codec()

        # ---- 音频（按需）
        self.audio_sender = None
        self._audio_track = None

        # ---- 服务对象（延迟绑定，避免无控制端时的开销）
        self._dispatcher = None
        self._files = None
        self._clipboard = None

        self._wire_events()
        # 统计从会话建立就开始采样：即使 ICE 还没通，控制端也能看到
        # "已连接但无数据"，比一块空白面板有用得多。
        self._start_stats()

    # ------------------------------------------------------------ 服务绑定
    def _ensure_services(self):
        """控制端第一条消息到来时才创建服务对象。"""
        if self._dispatcher is not None:
            return
        from input.dispatcher import get_dispatcher
        from filetransfer import FileServer
        from clipboard_sync import ClipboardBridge
        from terminal import TerminalRelay

        # ★ 用 bind() 而不是 get_dispatcher(..., **kw)：
        #   单例可能已被 WebRtcHost 先建好，构造参数会被忽略，
        #   回调就永远挂不上（表现：剪贴板/文件"完全没反应、无日志"）。
        self._dispatcher = get_dispatcher(self.screen_size).bind(
            on_clipboard=self._on_clipboard_from_remote,
            on_file=self._on_file_msg,
            on_terminal=self._on_terminal_msg,
            send_json=lambda obj: self._send_json(DC_INPUT, obj),
            send_binary=lambda data: self._send_binary(DC_BULK, data),
        )

        # ---- 终端中继：走 input 通道，不需要额外端口
        self._terminal = TerminalRelay(
            send_json=lambda obj: self._send_json(DC_INPUT, obj),
            on_event=self._on_terminal_event,
        )

        self._files = FileServer(
            send_json=lambda obj: self._send_json(DC_BULK, obj),
            send_binary=lambda data: self._send_binary(DC_BULK, data),
            buffered_amount=self._bulk_buffered,
        )

        self._clipboard = ClipboardBridge(
            on_local_copy=self._on_clipboard_local_copy)
        # 剪贴板默认开（ToDesk 也是默认开，可在设置里关）
        self._clipboard.set_enabled(True)

    @property
    def dispatcher(self):
        self._ensure_services()
        return self._dispatcher

    @property
    def clipboard(self):
        self._ensure_services()
        return self._clipboard

    # ------------------------------------------------------------ 编解码偏好
    def _prefer_codec(self):
        """优先 H.264：Android 硬解支持最好，同码率下文字更清晰。

        ★ 为什么必须在 setRemoteDescription 之后调用
        ============================================
        `getTransceivers()` 在 offer 到达之前是**空列表**。
        如果在 `__init__` 里调（早期做法），什么都不会发生 ——
        被控端 answer 里仍然是 aiortc 的默认顺序：

            VP8  → rtx(VP8) → H264(42001f) → H264(42e01f)

        Android 端 MediaCodec 看到 VP8 排第一，可能：
          · 选了 VP8 解码（但我们发的是 H.264）→ 黑屏
          · 或拒绝整个 m=video → 黑屏

        所以必须在 `setRemoteDescription(offer)` 之后、`createAnswer()`
        之前重新应用一次。那时 transceiver 才存在。
        """
        try:
            if not CFG.get("prefer_h264", True):
                log.info("[codec] prefer_h264 disabled in config")
                return
            from aiortc import RTCRtpSender
            caps = RTCRtpSender.getCapabilities("video")
            if caps is None:
                log.warning("[codec] no video capabilities")
                return

            h264 = [c for c in caps.codecs
                    if c.mimeType.lower() == "video/h264"]
            rtx = [c for c in caps.codecs
                   if c.mimeType.lower() == "video/rtx"]
            rest = [c for c in caps.codecs
                    if c.mimeType.lower() not in ("video/h264", "video/rtx")]

            if not h264:
                log.error("[codec] no H.264 in aiortc capabilities!")
                return

            # H.264 里再按 profile 排：42e01f (constrained baseline) 优先，
            # 因为兼容性最好。42001f 是 baseline，部分老设备不支持。
            h264.sort(key=lambda c: 0 if (c.parameters or {}).get(
                "profile-level-id", "").lower().startswith("42e0") else 1)

            order = h264 + rest + rtx
            applied = 0
            for tr in self.pc.getTransceivers():
                kind = getattr(tr, "kind", None) or \
                    getattr(getattr(tr, "receiver", None), "kind", None)
                if kind != "video":
                    continue
                try:
                    tr.setCodecPreferences(order)
                    applied += 1
                except Exception as e:
                    log.warning("[codec] setCodecPreferences failed: %s", e)

            log.info("[codec] H.264 first applied to %d transceiver(s); "
                     "order=%s", applied,
                     [c.mimeType + "/" +
                      (c.parameters or {}).get("profile-level-id", "?")
                      for c in order[:4]])
        except Exception as e:
            log.warning("[codec] prefer codec skipped: %s", e)

    # ------------------------------------------------------------ 事件
    def _wire_events(self):
        pc = self.pc

        @pc.on("connectionstatechange")
        async def _on_conn():
            self.state = pc.connectionState
            log.info("[%s] connectionState=%s", self.session_id, self.state)
            await self._emit_state()
            if self.state == "connected":
                rt_set(connected=True)
                import privacy
                privacy.prevent_display_sleep(True)
                # ---- 连接时自动开黑屏防窥（设置页开关控制）
                #
                # 在 connected 之后立刻做，而不是等 DataChannel 打开 ——
                # 防窥的意义就是"对方一看到画面就看不到我本机屏幕"，
                # 晚半秒就等于露了半秒。
                try:
                    from config import CFG
                    if CFG.get("privacy_on_connect"):
                        log.info("[%s] privacy_on_connect: 自动开启黑屏防窥",
                                 self.session_id)
                        privacy.privacy_on()
                except Exception as e:
                    log.warning("auto privacy failed: %s", e)
            if self.state in ("failed", "closed"):
                await self.close()

        @pc.on("iceconnectionstatechange")
        async def _on_ice():
            log.info("[%s] iceConnectionState=%s", self.session_id,
                     pc.iceConnectionState)
            # ICE 连通后开始确认路径（p2p / relay）
            if pc.iceConnectionState in ("connected", "completed"):
                await self._probe_path()

        @pc.on("icegatheringstatechange")
        async def _on_gather():
            log.debug("[%s] iceGatheringState=%s", self.session_id,
                      pc.iceGatheringState)

        @pc.on("datachannel")
        def _on_dc(channel):
            self._attach_channel(channel)

        @pc.on("track")
        def _on_track(track):
            log.info("[%s] remote track: %s", self.session_id, track.kind)

    async def _emit_state(self):
        """连接状态单独发 `peer-state` 帧，不要塞进 signal。

        塞进 signal 会让控制端把状态通知误当成 answer/offer —— 这是实测
        踩过的坑：控制端按类型取第一条 signal 帧，正好撞上 peer-state，
        于是 setRemoteDescription 拿到一堆非法 SDP，链路永远不建。
        """
        snap = self.qos.snapshot()
        await self._safe_signal({
            "type": "peer-state",
            "state": self.state,
            "sessionId": self.session_id,
            "path": snap.get("path"),
            "pathLabel": snap.get("pathLabel"),
        })

    # ------------------------------------------------------------ 路径探测
    async def _probe_path(self):
        """从 getStats 里找出被 nominate 的候选对，判定 p2p / relay。

        为什么不在 onIceCandidate 里判断：
          那时候只是"收集到候选"，还没确定用哪一条。必须等
          candidate-pair 的 nominated=true 才代表真正选定的路径。
        """
        try:
            report = await self.pc.getStats()
            items = (list(report.values()) if hasattr(report, "values")
                     else list(report))
            local_type = ""
            remote_type = ""
            best = None
            for s in items:
                if getattr(s, "type", "") != "candidate-pair":
                    continue
                if not getattr(s, "nominated", False):
                    continue
                # aiortc 的 candidate-pair 带 localCandidateId / remoteCandidateId
                lcid = getattr(s, "localCandidateId", None)
                rcid = getattr(s, "remoteCandidateId", None)
                if lcid and rcid:
                    try:
                        local_type = getattr(report[lcid], "candidateType", "")
                        remote_type = getattr(report[rcid], "candidateType", "")
                    except Exception:
                        pass
                best = s
                break

            if best is None:
                # 没有 nominated 的 pair：用 relayProtocol 之类的字段兜底
                for s in items:
                    if getattr(s, "type", "") == "local-candidate":
                        if getattr(s, "candidateType", "") == "relay":
                            local_type = "relay"
                            break

            if not local_type and not remote_type:
                return

            decision = self.qos.on_pair(local_type, remote_type)
            log.info("[%s] path=%s (%s/%s) decision=%s", self.session_id,
                     self.qos.path, local_type, remote_type,
                     decision.get("action"))
            await self._safe_signal({
                "type": "path",
                "path": self.qos.path,
                "label": self.qos.path_label,
                "localType": local_type,
                "remoteType": remote_type,
                "elapsedMs": decision.get("elapsedMs", 0),
            })
        except Exception as e:
            log.debug("probe_path failed: %s", e)

    async def _tick_direct_window(self):
        """直连偏好窗口到期检查。由统计循环每 2s 调一次。"""
        d = self.qos.tick_window()
        if d.get("action") == "open_relay":
            log.info("[%s] 直连窗口超时，放开中继", self.session_id)
            await self._safe_signal({
                "type": "path",
                "path": "relay",
                "label": self.qos.path_label,
                "reason": "window_expired",
            })

    # ------------------------------------------------------------ 协商
    async def _wait_gathering(self, timeout: float = GATHER_TIMEOUT):
        """等本地 ICE 候选收集完。

        aiortc 没有 `icecandidate` 事件，所以没有 trickle 可用。
        必须等收集完再发 SDP，否则 answer/offer 里没有候选，对端只能靠
        自己的候选去打通，对称型 NAT 直接失败（表现为一直 connecting）。
        """
        try:
            await asyncio.wait_for(self.pc.wait_for_complete(), timeout)
            log.info("[%s] ice gathering complete", self.session_id)
        except asyncio.TimeoutError:
            log.warning("[%s] ice gathering timeout, sending partial SDP",
                        self.session_id)
        except Exception as e:
            log.debug("wait_for_complete: %s", e)

    def _patched_sdp(self) -> str:
        sdp = self.pc.localDescription.sdp
        w, h = self.screen.grabber.size
        fps = self.screen.grabber.fps
        out = patch_h264_sdp(sdp, w, h, fps)
        if out != sdp:
            log.info("[%s] h264 level patched for %dx%d@%d", self.session_id,
                     w, h, fps)
        return out

    async def create_offer(self) -> dict:
        """保留：被控端反向发起（文件直传、双机互控时用）。"""
        for label in (DC_INPUT, DC_BULK, DC_CTRL):
            if label not in self._datachannels:
                ch = self.pc.createDataChannel(label, ordered=True)
                if label == DC_BULK:
                    try:
                        ch.bufferedAmountLowThreshold = 256 * 1024
                    except Exception:
                        pass
                self._attach_channel(ch)

        offer = await self.pc.createOffer()
        await self.pc.setLocalDescription(offer)
        await self._wait_gathering()
        sdp = self._patched_sdp()
        log.info("[%s] offer created (%d bytes)", self.session_id, len(sdp))
        return {"type": "offer", "sdp": sdp}

    async def accept_offer(self, sdp: str) -> dict:
        """控制端发 offer，这里回 answer。"""
        await self.pc.setRemoteDescription(
            RTCSessionDescription(sdp=sdp, type="offer"))
        self._remote_set = True
        await self._flush_ice()

        # ★★ 必须在这里重新应用 codec 偏好
        #
        # 此刻 transceiver 才存在（由 offer 里的 m=video 创建）。
        # 在 __init__ 里调时 getTransceivers() 还是空列表，
        # 什么都不会发生 —— answer 里仍然是 VP8 优先，
        # Android MediaCodec 可能因此拒绝 H.264 流 → 黑屏。
        self._prefer_codec()

        # 顺手把 offer 里的 m=video 情况记下来，便于排查
        try:
            import re as _re
            vlines = [l for l in sdp.splitlines()
                      if l.startswith("m=video")]
            pt_lines = [l for l in sdp.splitlines()
                        if l.startswith("a=rtpmap:") and "H264" in l.upper()]
            log.info("[%s] offer video: %s | H264 rtpmap: %s",
                     self.session_id, vlines, pt_lines)
        except Exception:
            pass

        answer = await self.pc.createAnswer()
        await self.pc.setLocalDescription(answer)
        await self._wait_gathering()

        final = self._patched_sdp() or answer.sdp
        log.info("[%s] answer ready (%d bytes)", self.session_id, len(final))
        return {"type": "answer", "sdp": final}

    async def accept_answer(self, sdp: str):
        await self.pc.setRemoteDescription(
            RTCSessionDescription(sdp=sdp, type="answer"))
        self._remote_set = True
        await self._flush_ice()

    async def add_ice(self, payload: dict):
        if not self._remote_set:
            self._ice_pending.append(payload)
            return
        from aiortc.sdp import candidate_from_sdp
        cand = payload.get("candidate")
        if not cand:
            return                      # 空串 = 收集结束标记，无需处理
        try:
            obj = candidate_from_sdp(cand)
            obj.sdpMid = payload.get("sdpMid")
            obj.sdpMLineIndex = payload.get("sdpMLineIndex")
            await self.pc.addIceCandidate(obj)
        except Exception as e:
            log.debug("[%s] addIceCandidate failed: %s", self.session_id, e)

    async def _flush_ice(self):
        pending, self._ice_pending = self._ice_pending, []
        for p in pending:
            await self.add_ice(p)

    # ------------------------------------------------------------ 音频
    def enable_audio(self, on: bool) -> dict:
        """动态加/减音频轨。

        aiortc 支持 removeTrack；但 Android 端 transceiver 已经协商成
        recvonly，所以最简单的做法是**保留 transceiver，只换 track**。
        """
        try:
            from audio import AudioManager
            mgr = _audio_manager()
            if not on:
                if self.audio_sender:
                    try:
                        self.pc.removeTrack(self.audio_sender)
                    except Exception:
                        pass
                    self.audio_sender = None
                mgr.enable(False)
                return {"audio": False, "ok": True}

            ok, msg = mgr.enable(True)
            if not ok:
                return {"audio": False, "ok": False, "message": msg}
            track = mgr.get_track()
            if track and self.audio_sender is None:
                self.audio_sender = self.pc.addTrack(track)
                self._audio_track = track
            return {"audio": True, "ok": True, "message": msg}
        except Exception as e:
            log.warning("enable_audio failed: %s", e)
            return {"audio": False, "ok": False, "message": str(e)}

    # ------------------------------------------------------------ DataChannel
    def _attach_channel(self, channel):
        name = channel.label
        existing = self._datachannels.get(name)

        # ★ 同名通道只保留一条，否则回执会发到"孤儿通道"上。
        #
        # 控制端是 offerer，它 createDataChannel("input"/"bulk"/"ctrl") 时
        # 会通过 SDP 把通道协商过来，我们 on("datachannel") 收到的是
        # **控制端创建的那条**。如果我们自己也 createDataChannel 同名通道，
        # 就变成两条独立通道；`_datachannels[name]` 被后到的覆盖，
        # 于是 ack 发到对端根本没监听的那条，表现为"点了没反应"。
        #
        # 规则：谁先 open 用谁；都 open 时保留先注册的。
        if existing is not None:
            try:
                if existing.readyState == "open" and channel.readyState != "open":
                    log.debug("[%s] keep existing channel %s", self.session_id,
                              name)
                    return
            except Exception:
                pass

        self._datachannels[name] = channel
        log.info("[%s] datachannel: %s (state=%s)", self.session_id, name,
                 getattr(channel, "readyState", "?"))

        @channel.on("open")
        def _open():
            log.info("[%s] channel open: %s", self.session_id, name)
            self._ensure_services()
            if name == DC_INPUT:
                self._send_json(name, {
                    "type": "hello",
                    "channel": name,
                    "screen": list(self.screen.grabber.size),
                    "sessionId": self.session_id,
                    "monitors": self._monitor_list(),
                    "clipboard": self._clipboard.enabled
                    if self._clipboard else False,
                })

        @channel.on("close")
        def _close():
            log.info("[%s] channel closed: %s", self.session_id, name)

        @channel.on("message")
        def _msg(message):
            try:
                if name == DC_INPUT:
                    if isinstance(message, str):
                        self.dispatcher.handle(message)
                elif name == DC_BULK:
                    if isinstance(message, str):
                        try:
                            d = json.loads(message)
                        except Exception:
                            return
                        if d.get("type") == "file":
                            self._ensure_services()
                            self._files.handle_json(d)
                    else:
                        self._ensure_services()
                        self._files.handle_binary(bytes(message))
                elif name == DC_CTRL:
                    if isinstance(message, str):
                        self._on_ctrl(message)
            except Exception:
                log.exception("[%s] channel %s message failed",
                              self.session_id, name)

    def _on_ctrl(self, raw: str):
        try:
            d = json.loads(raw)
        except Exception:
            return
        t_ = d.get("type")
        if t_ == "quality":
            applied = self.apply_quality(d)
            self._send_json(DC_CTRL, {"type": "quality_ack", "applied": applied})
        elif t_ == "stats":
            self._send_json(DC_CTRL, {"type": "stats", "data": self._last_stats})

    def _monitor_list(self) -> list:
        try:
            from capture.displays import list_monitors
            return [{"index": m["index"], "w": m["width"], "h": m["height"],
                     "primary": m["primary"]} for m in list_monitors()]
        except Exception:
            return []

    # ------------------------------------------------------------ 发送
    def _send_json(self, channel_name: str, obj: dict) -> bool:
        ch = self._datachannels.get(channel_name)
        if ch is None or ch.readyState != "open":
            return False
        try:
            ch.send(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
            return True
        except Exception as e:
            log.debug("send on %s failed: %s", channel_name, e)
            return False

    def _send_binary(self, channel_name: str, data: bytes) -> bool:
        ch = self._datachannels.get(channel_name)
        if ch is None or ch.readyState != "open":
            return False
        try:
            ch.send(data)
            return True
        except Exception as e:
            log.debug("send binary on %s failed: %s", channel_name, e)
            return False

    def _bulk_buffered(self) -> int:
        ch = self._datachannels.get(DC_BULK)
        if ch is None:
            return 0
        try:
            return int(ch.bufferedAmount or 0)
        except Exception:
            return 0

    def send_input_feedback(self, obj: dict) -> bool:
        return self._send_json(DC_INPUT, obj)

    def screen_size(self) -> tuple[int, int]:
        return self.screen.grabber.size

    # ------------------------------------------------------------ 剪贴板中转
    def _on_clipboard_from_remote(self, payload: dict):
        """控制端 → 本机。payload 是 dispatcher 转发过来的 dict。"""
        if payload.get("type") == "set":
            text = payload.get("text") or ""
            if self._clipboard:
                self._clipboard.apply_remote(text)
        elif payload.get("type") == "enable":
            if self._clipboard:
                self._clipboard.set_enabled(bool(payload.get("value")))

    def _on_clipboard_local_copy(self, text: str):
        """本机复制 → 推给控制端。"""
        import dcproto as D
        self._send_json(DC_INPUT, D.clipboard(text, D.C_SET))

    def _on_file_msg(self, msg: dict):
        if self._files:
            self._files.handle_json(msg)

    def _on_terminal_msg(self, msg: dict):
        """终端命令走 DataChannel，不需要额外端口暴露。"""
        relay = getattr(self, "_terminal", None)
        if relay is None:
            return
        # dispatcher 是同步上下文，把协程丢进 loop
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.run_coroutine_threadsafe(relay.handle(msg), loop)
            else:
                loop.run_until_complete(relay.handle(msg))
        except Exception as e:
            log.debug("terminal relay failed: %s", e)

    def _on_terminal_event(self, ev: dict):
        log.info("[term] %s %s", ev.get("kind"), str(ev.get("cmd", ""))[:120])

    # ------------------------------------------------------------ 画质
    def apply_quality(self, msg: dict) -> dict:
        fps = msg.get("fps")
        max_w = msg.get("maxWidth", msg.get("max_width"))
        bitrate = msg.get("bitrateKbps", msg.get("bitrate_kbps"))
        monitor = msg.get("monitor")

        applied = self.screen.apply_quality(
            fps=int(fps) if fps else None,
            max_width=int(max_w) if max_w is not None else None,
            monitor=int(monitor) if monitor is not None else None,
        )
        if bitrate:
            self._set_bitrate(int(bitrate) * 1000)
            applied["bitrateKbps"] = int(bitrate)
        if applied:
            applied["screen"] = list(self.screen.grabber.size)
            log.info("[%s] quality -> %s", self.session_id, applied)
        return applied

    def _set_bitrate(self, bps: int):
        """改编码器目标码率（REMB 也会动态调整，这里给个起点）。"""
        enc = getattr(self.video_sender, "_RTCRtpSender__encoder", None)
        if enc is not None and hasattr(enc, "target_bitrate"):
            try:
                enc.target_bitrate = int(bps)
                log.info("[%s] encoder target_bitrate=%d", self.session_id, bps)
            except Exception as e:
                log.debug("set bitrate failed: %s", e)

    # ------------------------------------------------------------ 统计
    def _start_stats(self):
        if self._stats_task and not self._stats_task.done():
            return
        self._stats_task = asyncio.create_task(
            self._stats_loop(), name="stats-%s" % self.session_id)

    async def _stats_loop(self):
        prev = None
        while not self._closed:
            try:
                await asyncio.sleep(STATS_INTERVAL)
                report = await self.pc.getStats()
                data = self._digest_stats(report, prev)
                prev = data.get("_raw")
                data.pop("_raw", None)

                # ---- QoS：喂 RTT 与丢包，拿决策
                rtt = data.get("rttMs") or 0.0
                lost = data.get("packetsLost") or 0
                sent = data.get("packetsSent") or 0
                loss = (lost / float(sent)) if sent > 0 else 0.0
                if rtt > 0:
                    self.qos.on_stats(rtt, loss)

                # ---- 直连偏好窗口：到期未直连则放开中继
                await self._tick_direct_window()

                # ---- 把 QoS 决策施加到采集/编码器
                if self.qos.changed():
                    self._apply_qos_targets()

                data["qos"] = self.qos.snapshot()
                self._last_stats = data
                await self._safe_signal({"type": "stats", "data": data})
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.debug("stats loop error: %s", e)

    def _apply_qos_targets(self):
        """把 QoS 决策施加到采集器和编码器。

        ★ 顺序很关键：先改采集宽度，再改 fps，最后改码率。
          改宽度会让编码器上下文重建（aiortc 检测到 frame.width 变化时），
          如果先改码率再重建，那一次改码率就白做了。
        """
        try:
            t = self.qos.targets()
            self.screen.apply_quality(
                fps=t["fps"],
                max_width=t["maxWidth"],
            )
            self._set_bitrate(t["bitrate"])
            log.info("[%s] QoS applied: %dkbps %dfps %dpx (%s)",
                     self.session_id, t["bitrateKbps"], t["fps"],
                     t["maxWidth"], t.get("note", ""))
        except Exception as e:
            log.debug("apply qos targets failed: %s", e)

    def _sdp_codec(self) -> str:
        """从本地 SDP 里解析出实际协商的视频编码。

        aiortc 的 getStats() **不提供 codec 统计对象**（实测：只有
        outbound-rtp 和 transport，且 outbound-rtp 没有 codecId / framesSent
        字段）。控制端要显示"当前编码"只能从 SDP 里取。
        """
        try:
            sdp = (self.pc.localDescription or self.pc.remoteDescription).sdp
        except Exception:
            return ""
        in_video = False
        pts = []
        rtpmap = {}
        for line in (sdp or "").splitlines():
            line = line.strip()
            if line.startswith("m="):
                in_video = line.startswith("m=video")
                if in_video:
                    parts = line.split()
                    pts = [p for p in parts[3:] if p.isdigit()]
                continue
            if line.startswith("a=rtpmap:") and in_video:
                body = line.split(":", 1)[1]
                num, _, enc = body.partition(" ")
                rtpmap[num.strip()] = enc.split("/")[0].upper()
        for pt in pts:
            if pt in rtpmap:
                return rtpmap[pt]
        return ""

    def _digest_stats(self, report, prev) -> dict:
        """从 aiortc 的 report 里挑出控制端要显示的几个数字。"""
        out = {
            "state": self.state,
            "iceState": self.pc.iceConnectionState,
            "ts": int(time.time() * 1000),
            "codec": "", "bitrateKbps": 0.0, "fps": 0.0, "rttMs": 0.0,
            "packetsLost": 0, "jitterMs": 0.0, "framesSent": 0,
            "resolution": list(self.screen.grabber.size),
            "grabberFps": self.screen.grabber.stats.get("fps", 0),
            "bytesSent": 0, "path": "p2p",
            "packetsSent": 0,
            "monitor": self.screen.grabber.stats.get("monitor", 0),
        }
        out["codec"] = self._sdp_codec()
        raw_bytes = 0
        raw_ts = time.time()
        try:
            # aiortc 的 RTCStatsReport 是 dict 子类：直接 for-in 拿到的是
            # key 字符串，必须 .values()。
            items = (list(report.values()) if hasattr(report, "values")
                     else list(report))
            for s in items:
                stype = getattr(s, "type", "")
                kind = getattr(s, "kind", "")
                if stype == "outbound-rtp" and kind == "video":
                    out["bytesSent"] = int(getattr(s, "bytesSent", 0) or 0)
                    out["packetsSent"] = int(getattr(s, "packetsSent", 0) or 0)
                    # aiortc 不提供 framesSent/framesPerSecond，用编码器计数兜底
                    sent = int(getattr(s, "framesSent", 0) or 0)
                    out["framesSent"] = sent or self.track.stats.get("frames", 0)
                    out["fps"] = round(float(getattr(s, "framesPerSecond", 0)
                                             or 0), 1) or out["grabberFps"]
                    fw = int(getattr(s, "frameWidth", 0) or 0)
                    fh = int(getattr(s, "frameHeight", 0) or 0)
                    if fw and fh:
                        out["resolution"] = [fw, fh]
                    raw_bytes = out["bytesSent"]
                    raw_ts = float(getattr(s, "timestamp", time.time())
                                   or time.time())
                elif stype == "remote-inbound-rtp":
                    rr = getattr(s, "roundTripTime", None)
                    if rr is not None:
                        out["rttMs"] = round(float(rr) * 1000, 1)
                    j = getattr(s, "jitter", None)
                    if j is not None:
                        out["jitterMs"] = round(float(j) * 1000, 1)
                    lost = getattr(s, "packetsLost", None)
                    if lost is not None:
                        out["packetsLost"] = int(lost)
                elif stype == "candidate-pair" and getattr(s, "nominated", False):
                    rr = getattr(s, "currentRoundTripTime", None)
                    if rr is not None:
                        out["rttMs"] = round(float(rr) * 1000, 1)
        except Exception as e:
            log.debug("digest stats error: %s", e)

        # 码率 = 字节差 / 时间差
        if prev and prev.get("bytes") and prev.get("ts"):
            dt = max(0.001, raw_ts - prev["ts"])
            db = max(0, raw_bytes - prev["bytes"])
            out["bitrateKbps"] = round(db * 8 / dt / 1000, 1)
        out["_raw"] = {"bytes": raw_bytes, "ts": raw_ts}
        return out

    # ------------------------------------------------------------ 收尾
    async def close(self):
        if self._closed:
            return
        self._closed = True
        self.state = "closed"
        try:
            if self._stats_task:
                self._stats_task.cancel()
        except Exception:
            pass
        # ---- 关掉隐私模式：绝不能把用户锁在黑屏里
        try:
            import privacy
            if privacy.status().get("screen_off") or \
                    privacy.status().get("input_locked"):
                log.warning("session closed with privacy on, restoring")
                privacy.privacy_off()
        except Exception:
            pass
        try:
            if self._clipboard:
                self._clipboard.stop()
        except Exception:
            pass
        try:
            if self._files:
                self._files.cleanup()
        except Exception:
            pass
        try:
            self.screen.stop()
        except Exception:
            pass
        try:
            await self.pc.close()
        except Exception:
            pass
        log.info("[%s] session closed", self.session_id)
        if self._on_closed:
            try:
                r = self._on_closed(self)
                if asyncio.iscoroutine(r):
                    await r
            except Exception:
                log.exception("on_closed failed")

    async def _safe_signal(self, payload: dict):
        try:
            r = self._send_signal(payload)
            if asyncio.iscoroutine(r):
                await r
        except Exception as e:
            log.debug("signal send failed: %s", e)


_audio_mgr = None


def _audio_manager():
    global _audio_mgr
    if _audio_mgr is None:
        from audio import AudioManager
        _audio_mgr = AudioManager()
    return _audio_mgr
