# -*- coding: utf-8 -*-
"""连接模式：ID 寻址 vs IP 直连（参考 CrossDesk）。

两种模式复用**同一套**采集、编码、DataChannel 协议，只有三处不同：

| 维度 | ID 模式 | IP 直连模式 |
|---|---|---|
| 信令路径 | Cloudflare Tunnel → WSS | 直连被控端 WSS 端口 |
| ICE 策略 | ALL（STUN 打洞 + TURN 兜底） | HOST_ONLY（只用本地候选） |
| 密码验证 | 服务端比对 PIN | 被控端本地比对 PIN |
| 典型延迟 | 30~80ms | 3~15ms（同网段） |

IP 直连为什么必须限定 HOST_ONLY
-------------------------------
用户选 IP 直连的动机就是"我就在旁边，要最快"。如果还去 STUN 打洞、
等 TURN 分配，反而慢 —— 而且公网 IP 直连时 STUN 拿到的候选会绕出去，
延迟更差。HOST_ONLY 只保留本机网卡地址，直接在局域网二层通信，
这也正是 RustDesk 直连模式的做法。

代价：HOST_ONLY 无法穿越 NAT。所以 UI 上必须明确 —— 模式选错就是
"一直连不上"，需要用错误提示把用户引导回 ID 模式。
"""
from __future__ import annotations

import ipaddress
import logging
import typing as t

log = logging.getLogger("connect_mode")

# ---------------------------------------------------------------- 模式
MODE_ID = "id"           # 默认：信令服务器寻址
MODE_DIRECT = "direct"   # IP 直连
MODES = {MODE_ID, MODE_DIRECT}

# ICE 传输策略
ICE_ALL = "all"
ICE_HOST_ONLY = "host"   # WebRTC 的 iceTransportPolicy = "relay" 之外的另一极
ICE_RELAY = "relay"


class ConnectMode:
    """一个连接意图的完整描述。"""

    __slots__ = ("mode", "host", "port", "tls", "device_id", "pin",
                 "ice_policy", "direct_window_ms", "prefer_tcp")

    def __init__(
        self,
        mode: str = MODE_ID,
        host: str = "",
        port: int = 443,
        tls: bool = True,
        device_id: str = "",
        pin: str = "",
        ice_policy: str = "",
        direct_window_ms: int = 1500,
        prefer_tcp: bool = True,
    ):
        self.mode = mode if mode in MODES else MODE_ID
        self.host = (host or "").strip()
        self.port = int(port or 443)
        self.tls = bool(tls)
        self.device_id = (device_id or "").strip()
        self.pin = (pin or "").strip()
        self.direct_window_ms = max(0, int(direct_window_ms))
        self.prefer_tcp = bool(prefer_tcp)
        # 没显式指定就按模式推导
        if ice_policy:
            self.ice_policy = ice_policy
        else:
            self.ice_policy = (ICE_HOST_ONLY if self.mode == MODE_DIRECT
                               else ICE_ALL)

    # ------------------------------------------------------------ 派生
    @property
    def is_direct(self) -> bool:
        return self.mode == MODE_DIRECT

    @property
    def ws_url(self) -> str:
        scheme = "wss" if self.tls else "ws"
        if self.mode == MODE_DIRECT:
            return "%s://%s:%d/ws" % (scheme, self.host, self.port)
        # ID 模式也连同一个入口，只是 host 来自配置文件（隧道域名）
        return "%s://%s:%d/ws" % (scheme, self.host, self.port)

    @property
    def relay_policy(self) -> str:
        """给控制端的 relayPolicy 字段（与 config.relay_policy 同语义）。"""
        if self.ice_policy == ICE_RELAY:
            return "relay"
        if self.ice_policy == ICE_HOST_ONLY:
            return "host"
        return "all"

    def describe(self) -> dict:
        return {
            "mode": self.mode,
            "host": self.host,
            "port": self.port,
            "tls": self.tls,
            "icePolicy": self.ice_policy,
            "directWindowMs": self.direct_window_ms,
            "ws": self.ws_url,
        }

    def __repr__(self) -> str:
        return "<ConnectMode %s %s:%d ice=%s>" % (
            self.mode, self.host, self.port, self.ice_policy)


# ---------------------------------------------------------------- 判定
def is_lan_ip(raw: str) -> bool:
    try:
        ip = ipaddress.ip_address((raw or "").strip())
    except Exception:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def looks_like_ip(raw: str) -> bool:
    try:
        ipaddress.ip_address((raw or "").strip())
        return True
    except Exception:
        return False


def suggest_mode(target: str) -> dict:
    """给 UI 的建议：输入框里是 IP 就推荐直连，是域名/设备号就推荐 ID。

    why：用户输入 `192.168.1.5` 时几乎一定是要直连，还要他再去点一次
    "切换模式"就是设计失败。自动推荐 + 可手动覆盖是最好的做法。
    """
    s = (target or "").strip()
    if looks_like_ip(s):
        return {
            "mode": MODE_DIRECT,
            "reason": "检测到 IP 地址，建议直连（同一局域网延迟最低）",
            "lan": is_lan_ip(s),
        }
    digits = "".join(ch for ch in s if ch.isdigit())
    if s.isdigit() and len(digits) >= 6:
        return {"mode": MODE_ID, "reason": "检测到设备号，使用 ID 寻址"}
    return {"mode": MODE_ID, "reason": "默认使用 ID 寻址"}


# ---------------------------------------------------------------- 并行竞争
class DirectPreferenceWindow:
    """直连偏好窗口（参考 RustDesk）。

    问题
    ----
    WebRTC 默认会**并行**检查所有候选对（host / srflx / relay），
    理论上中继和直连同时竞争。但实际上：
      * 中继候选往往先握手成功（服务器就近，RTT 稳定）
      * 一旦 candidate-pair 被 nominate，ICE 就锁定这条路径
      * 结果是"明明能直连，却一直走中继"，延迟白白多 30~60ms

    解法
    ----
    给一个 1500ms 的窗口：
      · 窗口内：只允许 host / srflx 候选参与竞争（禁止 relay）
      · 窗口内直连成功 → 立刻锁定 P2P，中继永不启用
      · 窗口超时仍无直连 → 放开 relay，正式启用中继兜底

    为什么是 1500ms
    ---------------
    局域网打洞通常 50~200ms 出结果；公网 NAT 打洞 300~800ms。
    1500ms 覆盖 99% 的成功场景，同时用户可感知的等待还在"可接受"范围。
    再长就等于让用户干等；再短会误伤慢速 NAT。

    实现
    ----
    本类是纯粹的**状态机**，不依赖 aiortc；PeerSession 拿它的决策去
    调用 `setConfiguration()` 动态放开 relay。这样逻辑可单测。
    """

    def __init__(self, window_ms: int = 1500, allow_relay: bool = True):
        self.window_ms = max(0, int(window_ms))
        self.allow_relay = bool(allow_relay)
        self.started_at: float | None = None
        self.direct_ok = False
        self.relay_open = False
        self.path = "unknown"       # pending / p2p / relay
        self._lock = __import__("threading").RLock()

    # ---------------------------------------------------------- 生命周期
    def start(self, now: float | None = None):
        import time
        with self._lock:
            self.started_at = now if now is not None else time.time()
            self.direct_ok = False
            self.relay_open = False
            self.path = "pending"
        log.info("direct window start: %dms (relay %s)", self.window_ms,
                 "allowed" if self.allow_relay else "disabled")

    def elapsed_ms(self, now: float | None = None) -> float:
        import time
        # ★ 必须用 `is None` 判断，不能用 `if not self.started_at`：
        #   started_at 可能是 0.0（单测里用相对时间），0.0 是 falsy，
        #   会被误判成"未启动"，导致窗口永不衰减 —— 直连偏好窗口
        #   就会永久卡在"正在打洞"，中继永远不放出来。
        if self.started_at is None:
            return 0.0
        cur = now if now is not None else time.time()
        return (cur - self.started_at) * 1000.0

    def window_expired(self, now: float | None = None) -> bool:
        return self.elapsed_ms(now) >= self.window_ms

    # ---------------------------------------------------------- 事件
    def on_pair_succeeded(self, pair_type: str,
                          now: float | None = None) -> dict:
        """收到一个候选对成功事件。返回需要执行的动作。

        动作集合：
            {"action": "lock_p2p"}      锁定直连，禁止中继
            {"action": "open_relay"}    放开中继
            {"action": "ignore"}        忽略（中继在窗口内不该出现）
        """
        pair = (pair_type or "").lower()
        with self._lock:
            is_relay = pair in ("relay", "prflx-relay")
            if is_relay:
                if not self.relay_open:
                    # 窗口内的中继：忽略，继续等直连
                    if not self.window_expired(now):
                        log.debug("relay pair nominated inside window, ignored")
                        return {"action": "ignore",
                                "reason": "window_active"}
                    self.relay_open = True
                self.path = "relay"
                return {"action": "open_relay", "path": "relay"}

            # host / srflx / prflx —— 都是直连
            if not self.direct_ok:
                self.direct_ok = True
                self.path = "p2p"
                elapsed = self.elapsed_ms(now)
                log.info("P2P established in %.0fms via %s", elapsed, pair)
                return {"action": "lock_p2p", "path": "p2p",
                        "elapsedMs": round(elapsed, 1), "type": pair}
            return {"action": "ignore", "reason": "already_p2p"}

    def on_tick(self, now: float | None = None) -> dict:
        """定时调用：窗口到期且仍未直连 → 放开中继。"""
        with self._lock:
            if self.direct_ok or self.relay_open:
                return {"action": "none"}
            if not self.window_expired(now):
                return {"action": "none", "remainMs": round(
                    self.window_ms - self.elapsed_ms(now), 0)}
            self.relay_open = True
            self.path = "relay" if self.path == "pending" else self.path
            log.info("direct window expired, relay enabled")
            return {"action": "open_relay", "reason": "window_expired"}

    # ---------------------------------------------------------- 查询
    def snapshot(self) -> dict:
        with self._lock:
            return {
                "path": self.path,
                "directOk": self.direct_ok,
                "relayOpen": self.relay_open,
                "windowMs": self.window_ms,
                "elapsedMs": round(self.elapsed_ms(), 0),
            }

    @property
    def label(self) -> str:
        """给 UI 显示的一句话。"""
        if self.path == "p2p":
            return "P2P 直连"
        if self.path == "relay":
            return "TURN 中继"
        if self.window_expired():
            return "正在启用中继…"
        return "正在打洞…"


# ---------------------------------------------------------------- 候选类型判定
def classify_pair(local_type: str, remote_type: str) -> str:
    """把 ICE 候选对归类成 p2p / relay。

    · 任一端是 relay → 走中继
    · 都是 host/srflx/prflx → 直连
    """
    lt = (local_type or "").lower()
    rt = (remote_type or "").lower()
    if lt == "relay" or rt == "relay":
        return "relay"
    return "p2p"


def ice_servers_for(policy: str, stun: t.List[str],
                    turn: t.List[str]) -> t.List[dict]:
    """按策略裁剪 iceServers。

    ★ HOST_ONLY 时**必须**把 STUN 也去掉，不只是去掉 TURN。
      STUN 的作用是探测公网映射地址（srflx 候选），一旦有了 srflx，
      浏览器/aiortc 就会尝试打洞走公网，局域网内反而绕远。
      IP 直连模式要的是"只用本机网卡地址"，所以 STUN 也要清掉。
    """
    if policy == ICE_HOST_ONLY:
        return []
    out = []
    if stun:
        out.append({"urls": list(stun)})
    if turn and len(turn) >= 3:
        urls = [turn[0]] + list(turn[3:])
        out.append({"urls": urls, "username": turn[1],
                    "credential": turn[2]})
    return out
