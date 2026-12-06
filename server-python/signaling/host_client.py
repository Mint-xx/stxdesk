# -*- coding: utf-8 -*-
"""被控端自己的 WebSocket 客户端（连本机信令）。

为什么绕回 127.0.0.1 而不是服务端内部直接拿对象？
--------------------------------------------------
1. 一条代码路径：本机连和公网连走完全相同的 SDP/ICE 时序，隧道通不通
   一测就知道。
2. 断线重连、心跳、错误处理只写一份。
3. 后面加「双机互为被控」时，不需要改服务端。

它带着 config.HOST_TOKEN，所以 role=host 无法被公网冒充。
"""
from __future__ import annotations

import asyncio
import logging
import typing as t

import aiohttp

from config import CFG, HOST_TOKEN
from signaling import protocol as P

log = logging.getLogger("signaling.host_client")

MAX_MSG = 8 * 1024 * 1024


class HostClient:
    """被控端的信令客户端。on_message 回调里做 WebRTC 协商。"""

    def __init__(self, url: str = None):
        self.url = url or "ws://127.0.0.1:%d/ws" % int(CFG.get("port"))
        self.session: t.Optional[aiohttp.ClientSession] = None
        self.ws: t.Optional[aiohttp.ClientWebSocketResponse] = None
        self.on_message: t.Optional[t.Callable[[dict], t.Any]] = None
        self._task: t.Optional[asyncio.Task] = None
        self._running = False
        self._connected = asyncio.Event()
        self.backoff = 1.0

    # ---------------------------------------------------------- 生命周期
    async def start(self):
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="host-signaling")

    async def wait_connected(self, timeout: float = 10.0) -> bool:
        try:
            await asyncio.wait_for(self._connected.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def stop(self):
        self._running = False
        if self.ws and not self.ws.closed:
            try:
                await self.ws.send_str(P.dumps({"type": P.T_BYE}))
                await self.ws.close()
            except Exception:
                pass
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        if self.session and not self.session.closed:
            await self.session.close()

    # ---------------------------------------------------------- 主循环
    async def _loop(self):
        while self._running:
            try:
                await self._connect_once()
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.warning("[HOST] DISCONNECTED: %s", e)
                print("[HOST] DISCONNECTED: %s" % e)
            self._connected.clear()
            if not self._running:
                break
            await asyncio.sleep(self.backoff)
            self.backoff = min(self.backoff * 1.6, 15.0)

    async def _connect_once(self):
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=6))
        if not self._running:
            return
        ws = await self.session.ws_connect(self.url, heartbeat=None,
                                           max_msg_size=MAX_MSG,
                                           compress=0)
        self.ws = ws
        try:
            await ws.send_str(P.dumps({
                "type": P.T_HELLO,
                "role": P.ROLE_HOST,
                "deviceId": CFG.device_id,
                "pin": CFG.pin,
                "token": HOST_TOKEN,
                "clientName": str(CFG.get("device_name")),
                "proto": P.PROTO_VERSION,
            }))
            # ★ 醒目日志（用户要求必须在日志里一眼看到）
            log.info("[HOST] Connected to WS: %s", self.url)
            print("[HOST] Connected to WS: %s" % self.url)
            self.backoff = 1.0

            async for raw in ws:
                if raw.type is not aiohttp.WSMsgType.TEXT:
                    if raw.type in (aiohttp.WSMsgType.CLOSE,
                                    aiohttp.WSMsgType.CLOSED,
                                    aiohttp.WSMsgType.ERROR):
                        break
                    continue
                try:
                    msg = P.loads(raw.data)
                except P.ProtocolError:
                    continue
                mtype = msg.get("type")
                if mtype == P.T_WELCOME:
                    self._connected.set()
                    # ★ 注册确认（这是判断"EXE 有没有注册上"的唯一证据）
                    try:
                        _did = msg.get("deviceId") or CFG.device_id
                        log.info("[HOST] Registered as deviceId=%s session=%s",
                                 _did, msg.get("sessionId"))
                        print("[HOST] Registered as deviceId=%s session=%s"
                              % (_did, msg.get("sessionId")))
                    except Exception:
                        pass
                    continue
                if mtype == P.T_ERROR:
                    log.warning("server error: %s %s", msg.get("code"),
                                msg.get("message"))
                    continue
                if self.on_message:
                    try:
                        res = self.on_message(msg)
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception:
                        log.exception("on_message failed")
        finally:
            self.ws = None
            try:
                await ws.close()
            except Exception:
                pass

    # ---------------------------------------------------------- 发送
    async def send(self, obj: dict) -> bool:
        if not self.ws or self.ws.closed:
            return False
        try:
            await self.ws.send_str(P.dumps(obj))
            return True
        except Exception:
            return False

    async def send_signal(self, payload: dict) -> bool:
        return await self.send({"type": P.T_SIGNAL, "payload": payload})

    async def send_ice(self, candidate: dict) -> bool:
        return await self.send({"type": P.T_ICE, "payload": candidate})

    async def send_cmd(self, name: str, **kw) -> bool:
        body = {"type": P.T_CMD, "name": name}
        body.update(kw)
        return await self.send(body)

    async def send_stats(self, data: dict) -> bool:
        return await self.send({"type": P.T_CMD, "name": "stats", "data": data})

    @property
    def connected(self) -> bool:
        return self.ws is not None and not self.ws.closed
