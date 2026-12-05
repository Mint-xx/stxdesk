# -*- coding: utf-8 -*-
"""信令协议常量与校验（Python / Kotlin 两端必须逐字对齐）。

消息一律是 UTF-8 JSON 文本帧，形如：
    {"type": "...", ...}

== 控制端 → 服务端 ==
hello        {"type":"hello","role":"controller","deviceId":"123456789",
              "pin":"012345","clientName":"Pixel 8","proto":1}
signal       {"type":"signal","payload":{"type":"offer","sdp":"v=0..."}}
ice          {"type":"ice","payload":{"candidate":"...","sdpMid":"0",
              "sdpMLineIndex":0}}
cmd          {"type":"cmd","name":"layout.request"}          # 请求布局
quality      {"type":"quality","fps":60,"maxWidth":1920,"bitrateKbps":6000}
bye          {"type":"bye"}
pong         {"type":"pong","ts":1712345678901}

== 服务端 → 控制端 ==
welcome      {"type":"welcome","sessionId":"...","deviceName":"DESKTOP-XX",
              "screen":{"w":2560,"h":1440},"iceServers":[...],
              "relayPolicy":"all","proto":1}
peer         {"type":"peer","state":"joined"|"left"}
signal       {"type":"signal","payload":{...}}
ice          {"type":"ice","payload":{...}}
layout       {"type":"layout","data":{...}}
stats        {"type":"stats","data":{...}}
error        {"type":"error","code":"bad_pin","message":"..."}
ping         {"type":"ping","ts":1712345678901}

错误码：bad_request / bad_pin / busy / role_denied / locked / proto
"""
from __future__ import annotations

import json
import time
import typing as t

PROTO_VERSION = 1

# ---- 客户端 → 服务端
T_HELLO = "hello"
T_SIGNAL = "signal"
T_ICE = "ice"
T_CMD = "cmd"
T_QUALITY = "quality"
T_BYE = "bye"
T_PONG = "pong"

# ---- 服务端 → 客户端
T_WELCOME = "welcome"
T_PEER = "peer"
T_LAYOUT = "layout"
T_STATS = "stats"
T_ERROR = "error"
T_PING = "ping"

INBOUND = {T_HELLO, T_SIGNAL, T_ICE, T_CMD, T_QUALITY, T_BYE, T_PONG}
OUTBOUND = {T_WELCOME, T_PEER, T_SIGNAL, T_ICE, T_LAYOUT, T_STATS, T_ERROR,
            T_PING, "peer-state"}

ROLE_HOST = "host"
ROLE_CONTROLLER = "controller"
ROLES = {ROLE_HOST, ROLE_CONTROLLER}

# 心跳：Cloudflare Tunnel 对空闲 WS 有 100s 级回收，20s 一次最稳
HEARTBEAT_INTERVAL = 20.0

# 会被原样透传给对端的消息（服务端不解析 payload）
#
# ★ "peer-state" / "quality-ack" 必须单独成帧，绝不能塞进 signal：
#   控制端看到 type=signal 就当成 SDP 去 setRemoteDescription，一条状态
#   通知就能把整个协商流程带偏（实测：链路永远停在 connecting，
#   而且日志里一句报错都没有）。
FORWARD_TYPES = {T_SIGNAL, T_ICE, T_QUALITY, T_CMD, "peer-state", "quality-ack"}


class ProtocolError(Exception):
    """带错误码的协议异常，服务端捕获后回 error 帧。"""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


def dumps(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def loads(raw: str) -> dict:
    try:
        obj = json.loads(raw)
    except Exception:
        raise ProtocolError("bad_request", "invalid json")
    if not isinstance(obj, dict):
        raise ProtocolError("bad_request", "not an object")
    return obj


def err(code: str, message: str = "") -> dict:
    return {"type": T_ERROR, "code": code, "message": message}


def now_ms() -> int:
    return int(time.time() * 1000)


def require_hello(msg: dict) -> t.Tuple[str, str, str, str]:
    """校验 hello 帧，返回 (role, device_id, pin, client_name)。"""
    if msg.get("type") != T_HELLO:
        raise ProtocolError("bad_request", "hello first")
    role = str(msg.get("role") or "")
    if role not in ROLES:
        raise ProtocolError("bad_request", "bad role")
    device_id = str(msg.get("deviceId") or "").strip()
    if not device_id:
        raise ProtocolError("bad_request", "missing deviceId")
    pin = str(msg.get("pin") or "")
    client_name = str(msg.get("clientName") or "unknown")[:48]
    proto = int(msg.get("proto") or PROTO_VERSION)
    if proto != PROTO_VERSION:
        raise ProtocolError("proto", "protocol mismatch: %d" % proto)
    return role, device_id, pin, client_name
