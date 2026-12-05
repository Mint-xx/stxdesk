# -*- coding: utf-8 -*-
"""WebRTC 会话管理：被控端全局唯一，一个控制端一个 PeerSession。

接线方式
--------
HostClient(WS) ←→ SessionManager ←→ PeerSession(aiortc)

* 控制端发 `signal{type:offer}` → SessionManager 建 PeerSession → 回 answer
* 控制端发 `signal{type:ice}`   → 转给 PeerSession.add_ice
* 控制端发 `quality`            → PeerSession.apply_quality
* PeerSession 收集到本地候选    → 通过信令发回控制端

注意：让**控制端发 offer**（而不是被控端）有三个好处
1. 被控端不需要在欢迎阶段就抢占 encode 资源，只有真有人连才开推流。
2. 控制端重连时只是重发 offer，被控端整体重建 session，状态干净。
3. Android 侧 WebRTC 的 offer 生成在 API 上更直观（不用等 ICE 完成
   之后再 setRemoteDescription）。
"""
from __future__ import annotations

import asyncio
import logging
import time
import typing as t

from config import rt_set, rt_snapshot
from signaling import protocol as P
from webrtc.peer import PeerSession

log = logging.getLogger("webrtc.manager")


class SessionManager:
    def __init__(self, host_client):
        self.client = host_client
        self.peer: PeerSession | None = None
        self._lock = asyncio.Lock()
        self._seq = 0
        self.activated_at = 0.0

    # ------------------------------------------------------------ 生命周期
    @property
    def active(self) -> bool:
        return self.peer is not None and not self.peer._closed

    async def close_peer(self, reason: str = ""):
        async with self._lock:
            peer, self.peer = self.peer, None
        if peer:
            log.info("closing peer: %s", reason)
            await peer.close()
            rt_set(connected=False)

    # ------------------------------------------------------------ 信令入口
    async def on_message(self, msg: dict):
        """HostClient 的回调。所有信令都在这里分流。"""
        mtype = msg.get("type")

        if mtype == P.T_PEER:
            state = msg.get("state")
            log.info("peer %s role=%s name=%s", state, msg.get("role"),
                     msg.get("name"))
            if state == "left":
                await self.close_peer("controller left")
            elif state == "joined" and msg.get("role") == P.ROLE_CONTROLLER:
                # 新控制端接入：清掉旧会话，等它的 offer
                await self.close_peer("new controller joined")
                self.activated_at = time.time()
            return

        if mtype == P.T_SIGNAL:
            await self._on_signal(msg.get("payload") or {})
            return

        if mtype == P.T_ICE:
            await self._on_ice(msg.get("payload") or {})
            return

        if mtype == P.T_QUALITY:
            await self._on_quality(msg)
            return

        if mtype == P.T_CMD:
            await self._on_cmd(msg)
            return

        if mtype == P.T_LAYOUT:
            log.debug("layout rev=%s", msg.get("rev"))
            return

    async def _on_signal(self, payload: dict):
        kind = (payload.get("type") or "").lower()
        sdp = payload.get("sdp") or ""

        if kind == "offer":
            await self._on_offer(sdp)
        elif kind == "answer":
            if self.active:
                await self.peer.accept_answer(sdp)
        elif kind == "candidate":
            await self._on_ice(payload)
        else:
            log.debug("unknown signal type: %s", kind)

    async def _on_offer(self, sdp: str):
        if not sdp:
            return
        async with self._lock:
            if self.peer:
                try:
                    await self.peer.close()
                except Exception:
                    pass
            self._seq += 1
            self.peer = PeerSession(
                send_signal=self._send_signal,
                on_closed=self._on_peer_closed,
                session_id="s%d-%d" % (int(time.time()), self._seq),
            )
            peer = self.peer
        log.info("new PeerSession %s (offer received)", peer.session_id)

        answer = await peer.accept_offer(sdp)
        # accept_offer 内部已经等过 ICE gathering，这里只发一次完整 answer。
        # 千万不要发两遍：控制端收到第二个 answer 时 signalingState 已是
        # stable，setRemoteDescription 会直接抛 InvalidStateError。
        await self._send_signal({"type": "answer",
                                 "sdp": answer.get("sdp", "")})
        log.info("answer sent (%d bytes)", len(answer.get("sdp", "")))

    async def _on_ice(self, payload: dict):
        if not self.active:
            log.debug("ice before offer, dropped")
            return
        await self.peer.add_ice(payload)

    async def _on_quality(self, msg: dict):
        if not self.active:
            return
        applied = self.peer.apply_quality(msg)
        await self._send_signal({"type": "quality-ack", "applied": applied})

    async def _on_cmd(self, msg: dict):
        name = msg.get("name") or ""
        if name == "stats.request":
            await self._push_stats()
        elif name == "quality":
            await self._on_quality(msg)
        elif name in ("power", "privacy", "clipboard", "file"):
            log.info("[stub] cmd %s <- %s", name,
                     {k: v for k, v in msg.items() if k != "type"})
        else:
            log.debug("cmd %s", name)

    # ------------------------------------------------------------ 出站
    async def _send_signal(self, payload: dict):
        """PeerSession 用它把 SDP/ICE/统计/状态回给控制端。

        ★ 只有真正的 SDP 才包成 `type=signal`。
          peer-state / quality-ack / stats 必须各自成帧。控制端拿到
          type=signal 的第一反应就是 setRemoteDescription，一条状态通知
          混在里面就会把协商流程整个带偏（实测：链路永远停在 connecting，
          而且日志里看不到任何报错）。
        """
        t_ = payload.get("type")
        if t_ == "ice":
            await self.client.send({"type": P.T_ICE,
                                    "payload": payload.get("payload") or {}})
        elif t_ == "stats":
            await self.client.send({"type": P.T_CMD, "name": "stats",
                                    "data": payload.get("data") or {}})
        elif t_ in ("peer-state", "quality-ack"):
            body = {"type": t_}
            body.update({k: v for k, v in payload.items() if k != "type"})
            await self.client.send(body)
        else:
            await self.client.send({"type": P.T_SIGNAL, "payload": payload})

    async def _push_stats(self):
        if not self.active:
            return
        data = dict(self.peer._last_stats)
        data.update(self._runtime_stats())
        await self.client.send({"type": P.T_CMD, "name": "stats", "data": data})

    def _runtime_stats(self) -> dict:
        snap = rt_snapshot()
        out = {
            "hostName": snap.get("device_name", ""),
            "uptime": round(time.time() - (self.activated_at or time.time()), 1),
        }
        if self.active:
            out.update(self.peer.screen.stats)
        return out

    async def _on_peer_closed(self, peer):
        rt_set(connected=False)

    # ------------------------------------------------------------ 状态
    def snapshot(self) -> dict:
        if not self.active:
            return {"active": False}
        p = self.peer
        return {
            "active": True,
            "sessionId": p.session_id,
            "state": p.state,
            "ice": p.pc.iceConnectionState,
            "channels": {k: v.readyState for k, v in p._datachannels.items()},
            "stats": p._last_stats,
            "screen": p.screen.stats,
        }
