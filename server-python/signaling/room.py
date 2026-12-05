# -*- coding: utf-8 -*-
"""会话管理：一个 device_id 一房，一房一主一控，服务端只做搬运。

设计取舍
--------
* 不排队、不转码、不缓存媒体 —— 媒体全部走 WebRTC P2P，服务端只是
  「交换 SDP / ICE 的电线」。
* 被控端（host）自己也是 WS 客户端，连本机 127.0.0.1，带进程内随机
  HOST_TOKEN 证明身份。好处：Python 端的 PeerConnection 逻辑和公网控制
  端走完全相同的代码路径，Cloudflare 隧道有没有出问题一眼能看出来。
* 控制端互斥：已有控制端在线时，新来的直接 busy（ToDesk 的「对方正在
  被控制」）。同一时刻只允许一个操作者，避免并发输入打架。
"""
from __future__ import annotations

import logging
import time
import typing as t

from config import CFG, rt_set
from signaling import protocol as P

log = logging.getLogger("signaling.room")


class Peer:
    """一条 WebSocket 连接的身份包装。"""

    __slots__ = ("ws", "role", "peer_id", "name", "ip", "device_id",
                 "joined_at")

    def __init__(self, ws, role: str, peer_id: str, name: str, ip: str,
                 device_id: str):
        self.ws = ws
        self.role = role
        self.peer_id = peer_id
        self.name = name
        self.ip = ip
        self.device_id = device_id
        self.joined_at = time.time()

    @property
    def closed(self) -> bool:
        return self.ws is None or getattr(self.ws, "closed", True)

    async def send(self, obj: dict) -> bool:
        if self.closed:
            return False
        try:
            await self.ws.send_str(P.dumps(obj))
            return True
        except Exception as e:
            log.warning("send to %s failed: %s", self.name, e)
            return False

    def __repr__(self) -> str:
        return "<Peer %s %s %s>" % (self.role, self.name, self.ip)


class Room:
    def __init__(self, device_id: str):
        self.device_id = device_id
        self.host: t.Optional[Peer] = None
        self.controller: t.Optional[Peer] = None
        self.created_at = time.time()
        self.layout_rev = 0
        # 最近一次协商的会话：状态 / 码率 / 分辨率
        self.stats: dict = {}

    # ---------------------------------------------------------- 成员
    def bind(self, peer: Peer) -> t.Optional[Peer]:
        """绑定 peer，返回被顶掉的旧 peer（若有）。"""
        if peer.role == P.ROLE_HOST:
            old = self.host
            self.host = peer
        else:
            old = self.controller
            self.controller = peer
        return old

    def other(self, peer: Peer) -> t.Optional[Peer]:
        if peer.role == P.ROLE_HOST:
            return self.controller
        return self.host

    @property
    def online(self) -> bool:
        return self.host is not None and not self.host.closed

    @property
    def busy(self) -> bool:
        return self.controller is not None and not self.controller.closed

    def describe(self) -> dict:
        return {
            "deviceId": self.device_id,
            "online": self.online,
            "busy": self.busy,
            "hostName": self.host.name if self.host else "",
            "controllerName": self.controller.name if self.controller else "",
            "uptime": round(time.time() - self.created_at, 1),
        }


class RoomManager:
    """device_id → Room。单进程内存态，进程退出即清空。"""

    def __init__(self):
        self.rooms: dict[str, Room] = {}
        self._pin_fails: dict[str, t.List[float]] = {}

    # ---------------------------------------------------------- 房
    def room(self, device_id: str) -> Room:
        room = self.rooms.get(device_id)
        if room is None:
            room = Room(device_id)
            self.rooms[device_id] = room
            log.info("room created: %s", device_id)
        return room

    def drop_room_if_empty(self, device_id: str):
        room = self.rooms.get(device_id)
        if room and room.host is None and room.controller is None:
            self.rooms.pop(device_id, None)
            log.info("room removed: %s", device_id)

    # ---------------------------------------------------------- PIN
    def check_pin(self, ip: str, pin: str) -> None:
        """校验不通过抛 ProtocolError。带失败锁定。"""
        if not CFG.get("pin_required"):
            return
        fails = [x for x in self._pin_fails.get(ip, [])
                 if time.time() - x < CFG.get("pin_lock_seconds")]
        if len(fails) >= CFG.get("pin_max_fails"):
            left = int(CFG.get("pin_lock_seconds") -
                       (time.time() - fails[0]))
            raise P.ProtocolError("locked", "too many attempts, wait %ds" % max(0, left))
        import hmac
        if not hmac.compare_digest(str(pin), CFG.pin):
            fails.append(time.time())
            self._pin_fails[ip] = fails
            log.warning("bad pin from %s (%d/%d)", ip, len(fails),
                        CFG.get("pin_max_fails"))
            raise P.ProtocolError("bad_pin", "wrong pin")
        self._pin_fails.pop(ip, None)

    # ---------------------------------------------------------- 广播
    async def broadcast_stats(self, device_id: str, data: dict):
        room = self.rooms.get(device_id)
        if not room:
            return
        room.stats = data
        if room.controller:
            await room.controller.send({"type": P.T_STATS, "data": data})


MGR = RoomManager()


def publish_screen_size(w: int, h: int):
    rt_set(screen_w=w, screen_h=h)
