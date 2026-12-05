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
        # ---- 防爆破审计（供 UI 展示与排障）
        #   [{ip, count, firstAt, lastAt, lockedUntil, banned}]
        self.ban_log: t.List[dict] = []
        self._lock = __import__("threading").RLock()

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
        """校验不通过抛 ProtocolError。带失败锁定（防爆破）。

        策略
        ----
          · 同一 IP 连续失败 `pin_max_fails` 次（默认 5）→ 封禁
            `pin_lock_seconds`（默认 600 秒 = 10 分钟）
          · 封禁期间即使 PIN 正确也拒绝（防止暴力扫描在锁定窗口内
            碰运气命中）
          · 成功一次即清空该 IP 的失败记录
          · 所有封禁事件写审计日志 + 进 ban_log，UI 可查

        为什么不能只按"次数"不按"时间窗"
        ---------------------------------
        如果只数次数不清零，正常用户偶尔打错几次（换设备、记错）
        也会被永久锁死。必须用滑动时间窗：只统计 `pin_lock_seconds`
        内的失败，窗口外的自动过期。
        """
        if not CFG.get("pin_required"):
            return

        now = time.time()
        window = float(CFG.get("pin_lock_seconds") or 600)
        max_fails = int(CFG.get("pin_max_fails") or 5)

        with self._lock:
            fails = [x for x in self._pin_fails.get(ip, [])
                     if now - x < window]

            # ---- 已封禁：直接拒绝（不给碰运气的机会）
            if len(fails) >= max_fails:
                left = int(window - (now - fails[0]))
                self._audit_ban(ip, len(fails), left)
                raise P.ProtocolError(
                    "locked",
                    "尝试次数过多，请 %d 分 %d 秒后再试"
                    % (max(0, left) // 60, max(0, left) % 60),
                )

            import hmac
            ok = hmac.compare_digest(str(pin), CFG.pin)
            if not ok:
                fails.append(now)
                self._pin_fails[ip] = fails
                remaining = max_fails - len(fails)
                log.warning("bad pin from %s (%d/%d, 剩余 %d 次)",
                            ip, len(fails), max_fails, remaining)
                if remaining <= 0:
                    self._audit_ban(ip, len(fails), int(window))
                    raise P.ProtocolError(
                        "locked",
                        "连续错误 %d 次，已封禁 %d 分钟"
                        % (max_fails, int(window) // 60),
                    )
                raise P.ProtocolError(
                    "bad_pin", "密码错误（还可尝试 %d 次）" % remaining)

            # ---- 成功：清空记录
            self._pin_fails.pop(ip, None)
            return

    def _audit_ban(self, ip: str, count: int, seconds_left: int):
        """记录一次封禁事件（内存 + 日志）。"""
        now = time.time()
        entry = {
            "ip": ip,
            "count": count,
            "lockedUntil": now + seconds_left,
            "secondsLeft": seconds_left,
            "ts": now,
        }
        # 同一 IP 只保留最新一条
        self.ban_log = [e for e in self.ban_log if e.get("ip") != ip]
        self.ban_log.append(entry)
        if len(self.ban_log) > 100:
            self.ban_log.pop(0)
        log.error("[SECURITY] IP %s 已封禁（连续错误 %d 次，%d 秒）",
                  ip, count, seconds_left)

    def ban_status(self) -> dict:
        """给 UI / API 用的封禁状态。"""
        now = time.time()
        active = []
        for e in self.ban_log:
            left = int(e["lockedUntil"] - now)
            if left > 0:
                active.append({
                    "ip": e["ip"],
                    "count": e["count"],
                    "secondsLeft": left,
                })
        return {
            "active": active,
            "total": len(self.ban_log),
            "policy": {
                "maxFails": int(CFG.get("pin_max_fails") or 5),
                "lockSeconds": int(CFG.get("pin_lock_seconds") or 600),
            },
        }

    def reset_bans(self) -> int:
        """清空所有封禁（管理员手动解锁用）。"""
        with self._lock:
            n = len(self._pin_fails)
            self._pin_fails.clear()
            self.ban_log.clear()
        log.info("[SECURITY] 手动清空 %d 个 IP 的封禁记录", n)
        return n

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
