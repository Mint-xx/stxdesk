# -*- coding: utf-8 -*-
"""信令服务器（aiohttp WebSocket），挂在被控端进程里。

路由
----
GET  /ws           WebSocket 信令主通道
GET  /health       探活 + 房间状态（隧道自检 / Cloudflare 健康检查用）
GET  /api/layout   当前 layout.json（控制端首次拉面板时兜底用）

对外只暴露一张门：PIN。公网经 Cloudflare Tunnel 打进来时，没有 PIN 的人
连 welcome 都拿不到。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import typing as t
import uuid

from aiohttp import WSMsgType, web

from config import CFG, HOST_TOKEN, rt_get, rt_set, rt_snapshot
from signaling import protocol as P
from signaling.room import MGR, Peer

log = logging.getLogger("signaling.server")

# 允许跨域（APK 不走浏览器 CORS，留着头给 H5 调试用）
CORS = {"Access-Control-Allow-Origin": "*"}


# ------------------------------------------------------------------ 工具
def client_ip(request: web.Request) -> str:
    """Cloudflare Tunnel 后面拿真实 IP。"""
    for h in ("CF-Connecting-IP", "X-Forwarded-For", "X-Real-IP"):
        v = request.headers.get(h)
        if v:
            return v.split(",")[0].strip()
    return request.remote or "0.0.0.0"


async def forward(peer: Peer, msg: dict) -> bool:
    """把消息原样转给同房对端。"""
    room = MGR.rooms.get(peer.device_id)
    if not room:
        return False
    target = room.other(peer)
    if not target or target.closed:
        await peer.send(P.err("bad_request", "peer offline"))
        return False
    return await target.send(msg)


# ------------------------------------------------------------------ WS 主流程
async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=None, max_msg_size=4 * 1024 * 1024,
                               compress=False)
    await ws.prepare(request)
    ip = client_ip(request)
    peer: t.Optional[Peer] = None
    log.info("ws open from %s", ip)

    try:
        # ---- 1) 先要 hello，5 秒内没来就断
        try:
            first = await asyncio.wait_for(ws.receive(), timeout=8.0)
        except asyncio.TimeoutError:
            await ws.send_str(P.dumps(P.err("bad_request", "hello timeout")))
            await ws.close()
            return ws

        if first.type is not WSMsgType.TEXT:
            await ws.send_str(P.dumps(P.err("bad_request", "text frame required")))
            await ws.close()
            return ws

        try:
            msg = P.loads(first.data)
            role, device_id, pin, name = P.require_hello(msg)
        except P.ProtocolError as e:
            await ws.send_str(P.dumps(P.err(e.code, e.message)))
            await ws.close()
            return ws

        # ---- 2) 身份校验
        if role == P.ROLE_HOST:
            # 被控端必须自证：进程内随机 token，永远不会经隧道外泄
            if not _token_ok(msg.get("token")):
                await ws.send_str(P.dumps(P.err("role_denied", "host token invalid")))
                await ws.close()
                return ws
        else:
            try:
                MGR.check_pin(ip, pin)
            except P.ProtocolError as e:
                await ws.send_str(P.dumps(P.err(e.code, e.message)))
                await ws.close()
                return ws

        # ---- 3) 入房
        room = MGR.room(device_id)
        if role == P.ROLE_CONTROLLER and room.busy:
            await ws.send_str(P.dumps(P.err("busy", "someone is already controlling")))
            await ws.close()
            return ws

        peer = Peer(ws, role, uuid.uuid4().hex[:10], name, ip, device_id)
        kicked = room.bind(peer)
        if kicked and not kicked.closed:
            log.info("kick old %s of %s", kicked.name, device_id)
            await kicked.send(P.err("busy", "replaced by a newer connection"))
            await kicked.ws.close()

        # ---- 4) welcome
        if role == P.ROLE_CONTROLLER:
            rt_set(controller_name=name, connected=True, started_at=time.time())
        await peer.send({
            "type": P.T_WELCOME,
            "sessionId": uuid.uuid4().hex[:12],
            "deviceId": device_id,
            "deviceName": str(CFG.get("device_name")),
            "role": role,
            "screen": {"w": rt_get("screen_w", 1920),
                       "h": rt_get("screen_h", 1080)},
            "iceServers": CFG.ice_servers(),
            "relayPolicy": CFG.relay_policy(),
            "layoutRev": room.layout_rev,
            "proto": P.PROTO_VERSION,
        })

        # ---- 5) 通知对端上线，并顺手把 layout 推给控制端
        other = room.other(peer)
        if other and not other.closed:
            await other.send({"type": P.T_PEER, "state": "joined",
                              "role": role, "name": name})
        if role == P.ROLE_CONTROLLER:
            await _push_layout(peer)

        log.info("joined room=%s role=%s name=%s ip=%s",
                 device_id, role, name, ip)

        # ---- 6) 收消息循环
        async for raw in ws:
            if raw.type is WSMsgType.TEXT:
                await _on_message(peer, raw.data)
            elif raw.type in (WSMsgType.CLOSE, WSMsgType.CLOSING,
                              WSMsgType.CLOSED):
                break
            elif raw.type is WSMsgType.ERROR:
                log.warning("ws error: %s", ws.exception())
                break

    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("ws handler crashed: %s", e)
    finally:
        if peer is not None:
            room = MGR.rooms.get(peer.device_id)
            if room:
                # 只有槽位里还是自己才清空，避免把新连接顶掉
                if room.host is peer:
                    room.host = None
                if room.controller is peer:
                    room.controller = None
                    rt_set(connected=False, controller_name="")
                other = room.other(peer)
                if other and not other.closed:
                    try:
                        await other.send({"type": P.T_PEER, "state": "left",
                                          "role": peer.role,
                                          "name": peer.name})
                    except Exception:
                        pass
                MGR.drop_room_if_empty(peer.device_id)
        try:
            await ws.close()
        except Exception:
            pass
        log.info("ws closed %s", ip)
    return ws


def _token_ok(token) -> bool:
    import hmac
    if not token:
        return False
    return hmac.compare_digest(str(token), HOST_TOKEN)


async def _push_layout(peer: Peer):
    from layout import load_layout
    try:
        data, rev = load_layout()
    except Exception as e:
        log.warning("layout load failed: %s", e)
        return
    await peer.send({"type": P.T_LAYOUT, "data": data, "rev": rev})


# ------------------------------------------------------------------ 消息分发
async def _on_message(peer: Peer, raw: str):
    try:
        msg = P.loads(raw)
    except P.ProtocolError as e:
        await peer.send(P.err(e.code, e.message))
        return

    t_ = msg.get("type")

    if t_ == P.T_PING:
        await peer.send({"type": P.T_PONG, "ts": P.now_ms()})
        return

    if t_ == P.T_PONG:
        peer_tag = getattr(peer, "ws", None)
        if peer_tag is not None:
            setattr(peer.ws, "_last_pong", time.time())
        return

    if t_ == P.T_BYE:
        await peer.ws.close()
        return

    if t_ == P.T_CMD:
        name = str(msg.get("name") or "")
        if name == "layout.request":
            await _push_layout(peer)
            return
        if name == "layout.reload":
            from layout import reload_layout, broadcast_layout
            reload_layout()
            await broadcast_layout()
            return
        if name == "stats":
            await MGR.broadcast_stats(peer.device_id, msg.get("data") or {})
            return
        if name == "ping":
            await peer.send({"type": P.T_PONG, "ts": P.now_ms()})
            return
        await forward(peer, msg)
        return

    if t_ in P.FORWARD_TYPES:
        ok = await forward(peer, msg)
        if not ok:
            log.debug("forward failed type=%s from=%s", t_, peer.name)
        return

    await peer.send(P.err("bad_request", "unknown type: %s" % t_))


# ------------------------------------------------------------------ HTTP
async def health(request: web.Request) -> web.Response:
    snap = rt_snapshot()
    rooms = [r.describe() for r in MGR.rooms.values()]
    return web.json_response({
        "ok": True,
        "app": "stxdesk",
        "version": __import__("config").VERSION,
        "deviceId": CFG.device_id,
        "deviceName": CFG.get("device_name"),
        "online": any(r["online"] for r in rooms),
        "controller": snap.get("controller_name", ""),
        "screen": {"w": snap.get("screen_w"), "h": snap.get("screen_h")},
        "rooms": rooms,
        "ts": P.now_ms(),
    }, headers=CORS)


async def api_layout(request: web.Request) -> web.Response:
    from layout import load_layout
    data, rev = load_layout()
    return web.json_response({"ok": True, "rev": rev, "data": data},
                             headers=CORS)


async def api_screen(request: web.Request) -> web.Response:
    """给控制端做坐标换算基准的极简探针。"""
    snap = rt_snapshot()
    return web.json_response({
        "ok": True,
        "w": snap.get("screen_w", 1920),
        "h": snap.get("screen_h", 1080),
    }, headers=CORS)


# ------------------------------------------------------------------ 组装
def make_app() -> web.Application:
    app = web.Application(client_max_size=8 * 1024 * 1024)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/health", health)
    app.router.add_get("/api/layout", api_layout)
    app.router.add_get("/api/screen", api_screen)

    async def _index(request):
        return web.Response(text="stxdesk signaling ok\n"
                                 "ws://<host>/ws  pin required\n",
                            content_type="text/plain", headers=CORS)

    app.router.add_get("/", _index)
    return app


def _port_bind_error(port: int, err: Exception):
    """端口绑定失败时弹窗。

    windowed exe（console=False）下 sys.stderr 是 None，
    print 被丢弃，用户只看到「双击没反应」。
    必须弹窗说明是端口冲突，否则完全无法排查。
    """
    msg = (
        "stxdesk 无法监听端口 %d\n\n"
        "错误：%s\n\n"
        "可能原因：\n"
        "  · 该端口已被另一个 stxdesk 实例占用\n"
        "    （请到任务管理器结束所有 stxdesk-host.exe）\n"
        "  · 安全软件拦截了监听\n"
        "  · 需要管理员权限（右键以管理员运行）\n\n"
        "可在设置里换端口，或重启电脑后重试。"
    ) % (port, err)
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, msg, "stxdesk 端口被占用", 0x30)
    except Exception:
        pass


async def start(host: str = None, port: int = None) -> web.AppRunner:
    host = host or CFG.get("host")
    port = int(port or CFG.get("port"))
    app = make_app()
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()

    # ★ 绑定失败必须捕获并弹窗（用户要求）
    #
    # 常见原因：
    #   · 8443 已被另一个 stxdesk 实例占用（旧进程没退干净）
    #   · 安全软件拦截监听
    #   · requireAdministrator 下某些 EDR 会查
    #
    # 之前直接抛异常，windowed exe 下 stderr 是 None，
    # 用户只看到「双击没反应」—— 完全不知道是端口冲突。
    try:
        site = web.TCPSite(runner, host, port)
        await site.start()
    except OSError as e:
        log.error("[SIGNAL] 端口 %d 绑定失败: %s", port, e)
        print("[SIGNAL] 端口 %d 绑定失败: %s" % (port, e))
        _port_bind_error(port, e)
        raise

    log.info("signaling listening on http://%s:%d/ws", host, port)
    print("[SIGNAL] listening on http://%s:%d/ws" % (host, port))
    return runner
