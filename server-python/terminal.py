# -*- coding: utf-8 -*-
"""内置极客终端（WebSocket + 本地 PTY/cmd）。

设计取舍
========
① 为什么走 WebSocket 而不是复用 DataChannel
   DataChannel 是可靠有序的单通道，终端输出是**双向流式**的（stdin/stdout
   并发），混在 input 通道里会和鼠标事件互相阻塞。独立 WS 端口更干净，
   而且用户可以在浏览器/curl 里直接连，调试方便。

② 为什么绑定 127.0.0.1 + 一次性 token
   终端等于本机任意命令执行。绝不能像信令端口那样暴露到公网。
   这里强制：
     · 只 bind 127.0.0.1（不接受 LAN 连接）
     · 连接必须带 `?token=<会话内随机>`，token 在信令层生成并推给控制端
     · token 60 分钟后或会话结束即失效
   要用的话，控制端通过 **DataChannel 请求**拿到 token，再由 APK 用
   本地端口转发或直接走 P2P 隧道访问 —— 本项目里简化为：
   终端命令**走 DataChannel 中继**（见 TerminalRelay），WS 只是可选入口。

③ 进程模型
   每 个 WS 连接 → 一个 cmd.exe / powershell 子进程。
   用 `CREATE_NEW_PROCESS_GROUP` + `CREATE_NO_WINDOW`：
   不带窗口、但保留 stdin/stdout 管道。
   断开时**必须杀进程树**，否则用户关了 App，cmd.exe 还在后台跑。

安全边界（写进 UI）
-------------------
· 只能执行命令，不提供文件管理（那已经有了）
· 每次连接写审计日志（时间 + 来源 + 命令数）
· 会话结束强制 kill 所有子进程
"""
from __future__ import annotations

import asyncio
import logging
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
import typing as t

log = logging.getLogger("terminal")

# 单条命令输出上限，防止 `dir /s C:\` 把内存打爆
MAX_OUTPUT = 512 * 1024
# 无输出多久认为命令结束（cmd 交互式没有明确的结束标记）
IDLE_MS = 120

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200


class TerminalSession:
    """一条命令执行会话。

    为什么不用持久 shell
    -------------------
    持久 cmd.exe 需要处理提示符检测、回车换行差异、编码（GBK/UTF-8）
    混用，坑极多。而远控场景下用户其实是"敲一条命令看结果"，
    每条独立起进程反而更可靠（而且能设超时）。
    """

    def __init__(self, shell: str = "cmd"):
        self.shell = "powershell" if shell == "powershell" else "cmd"
        self.started = time.time()
        self.commands = 0
        self._proc: subprocess.Popen | None = None
        self._lock = asyncio.Lock()

    # ---------------------------------------------------------- 执行
    async def run(self, command: str, timeout: float = 30.0) -> dict:
        """执行一条命令，返回 {ok, stdout, stderr, exitCode, ms}。"""
        cmd = (command or "").strip()
        if not cmd:
            return {"ok": False, "stdout": "", "stderr": "空命令",
                    "exitCode": -1, "ms": 0}
        if len(cmd) > 4000:
            return {"ok": False, "stdout": "", "stderr": "命令过长",
                    "exitCode": -1, "ms": 0}

        async with self._lock:
            t0 = time.time()
            self.commands += 1
            args = self._argv(cmd)
            try:
                kw = {}
                if sys.platform == "win32":
                    kw["creationflags"] = CREATE_NO_WINDOW
                proc = await asyncio.create_subprocess_exec(
                    *args,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    stdin=asyncio.subprocess.DEVNULL,
                    **kw,
                )
                self._proc = proc
                try:
                    out, err = await asyncio.wait_for(
                        proc.communicate(), timeout=timeout)
                except asyncio.TimeoutError:
                    self._kill_tree(proc)
                    return {
                        "ok": False, "stdout": "",
                        "stderr": "命令超时（%ds），已终止" % int(timeout),
                        "exitCode": -1,
                        "ms": int((time.time() - t0) * 1000),
                    }

                text_out = _decode(out)[:MAX_OUTPUT]
                text_err = _decode(err)[:MAX_OUTPUT]
                ms = int((time.time() - t0) * 1000)
                ok = proc.returncode == 0
                log.info("[term] cmd=%r rc=%s %dms", cmd[:80],
                         proc.returncode, ms)
                return {
                    "ok": ok,
                    "stdout": text_out,
                    "stderr": text_err,
                    "exitCode": proc.returncode,
                    "ms": ms,
                    "shell": self.shell,
                }
            except FileNotFoundError:
                return {"ok": False, "stdout": "",
                        "stderr": "找不到 shell：%s" % args[0],
                        "exitCode": -1, "ms": 0}
            except Exception as e:
                log.warning("terminal run failed: %s", e)
                return {"ok": False, "stdout": "", "stderr": str(e),
                        "exitCode": -1,
                        "ms": int((time.time() - t0) * 1000)}
            finally:
                self._proc = None

    def _argv(self, command: str) -> t.List[str]:
        if self.shell == "powershell":
            exe = shutil.which("pwsh") or "powershell"
            return [exe, "-NoProfile", "-NonInteractive",
                    "-ExecutionPolicy", "Bypass",
                    "-Command", command]
        exe = os.environ.get("COMSPEC", "cmd.exe")
        # /c 执行完就退；chcp 65001 保证中文不乱码
        return [exe, "/c", "chcp 65001 >nul && " + command]

    # ---------------------------------------------------------- 收尾
    def _kill_tree(self, proc):
        try:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True, timeout=5,
                    creationflags=CREATE_NO_WINDOW)
            else:
                proc.kill()
        except Exception:
            pass

    async def cancel(self):
        if self._proc is not None:
            self._kill_tree(self._proc)
            self._proc = None

    def snapshot(self) -> dict:
        return {
            "shell": self.shell,
            "commands": self.commands,
            "uptime": round(time.time() - self.started, 1),
        }


def _decode(raw: bytes) -> str:
    """Windows 中文控制台输出是 GBK，优先按 UTF-8 试，失败退回 GBK。"""
    if not raw:
        return ""
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", "replace")


# ---------------------------------------------------------------- token
class TerminalGate:
    """访问门槛：一次性 token + 有效期。"""

    def __init__(self, ttl: float = 3600.0):
        self.ttl = ttl
        self._token = ""
        self._issued_at = 0.0
        self._lock = __import__("threading").RLock()

    def issue(self) -> str:
        with self._lock:
            self._token = secrets.token_urlsafe(24)
            self._issued_at = time.time()
        log.info("terminal token issued (ttl=%ds)", int(self.ttl))
        return self._token

    def verify(self, token: str) -> bool:
        import hmac
        with self._lock:
            if not self._token:
                return False
            if time.time() - self._issued_at > self.ttl:
                self._token = ""
                return False
            return hmac.compare_digest(str(token or ""), self._token)

    def revoke(self):
        with self._lock:
            self._token = ""
        log.info("terminal token revoked")

    @property
    def active(self) -> bool:
        with self._lock:
            if not self._token:
                return False
            return time.time() - self._issued_at <= self.ttl


# ---------------------------------------------------------------- HTTP/WS 服务
async def make_terminal_app(gate: TerminalGate, on_event=None):
    """构建 aiohttp 子应用，挂在被控端信令服务的 /terminal 路径下。

    协议（WebSocket 文本帧，JSON）：
        控制端 → 被控端
            {"type":"exec","id":"c1","cmd":"dir","timeout":30}
            {"type":"shell","value":"powershell"}      # 切换 shell
            {"type":"cancel","id":"c1"}
        被控端 → 控制端
            {"type":"result","id":"c1","ok":true,
             "stdout":"...","stderr":"","exitCode":0,"ms":120}
            {"type":"hello","shell":"cmd","cwd":"C:\\..."}
            {"type":"error","message":"..."}
    """
    from aiohttp import WSMsgType, web

    app = web.Application()
    sessions: dict = {}

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        # ---- 鉴权
        token = request.query.get("token", "")
        if not gate.verify(token):
            return web.json_response(
                {"ok": False, "error": "token 无效或已过期"}, status=403)

        # ---- 只接受本机来源（防 DNS rebinding / 误暴露）
        peer = request.remote or ""
        if peer not in ("127.0.0.1", "::1", "localhost"):
            log.warning("terminal rejected non-local peer: %s", peer)
            return web.json_response(
                {"ok": False, "error": "仅允许本机访问"}, status=403)

        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=4 * 1024 * 1024)
        await ws.prepare(request)

        sess = sessions.get(id(ws)) or TerminalSession("cmd")
        sessions[id(ws)] = sess

        await ws.send_json({
            "type": "hello",
            "shell": sess.shell,
            "cwd": os.getcwd(),
            "platform": sys.platform,
        })
        log.info("terminal connected from %s", peer)

        try:
            async for raw in ws:
                if raw.type is not WSMsgType.TEXT:
                    if raw.type in (WSMsgType.CLOSE, WSMsgType.CLOSING,
                                    WSMsgType.CLOSED, WSMsgType.ERROR):
                        break
                    continue
                try:
                    msg = _loads(raw.data)
                except Exception:
                    await ws.send_json({"type": "error",
                                        "message": "invalid json"})
                    continue

                t_ = msg.get("type")
                if t_ == "exec":
                    cid = str(msg.get("id") or "")
                    cmd = str(msg.get("cmd") or "")
                    timeout = float(msg.get("timeout") or 30)
                    if on_event:
                        on_event({"kind": "exec", "cmd": cmd[:200]})
                    result = await sess.run(cmd, timeout=min(timeout, 120))
                    result["type"] = "result"
                    result["id"] = cid
                    await ws.send_json(result)
                elif t_ == "shell":
                    sess.shell = ("powershell"
                                  if msg.get("value") == "powershell"
                                  else "cmd")
                    await ws.send_json({"type": "shell_ack",
                                        "shell": sess.shell})
                elif t_ == "cancel":
                    await sess.cancel()
                    await ws.send_json({"type": "cancelled",
                                        "id": str(msg.get("id") or "")})
                elif t_ == "ping":
                    await ws.send_json({"type": "pong",
                                        "ts": int(time.time() * 1000)})
        finally:
            await sess.cancel()
            sessions.pop(id(ws), None)
            log.info("terminal disconnected")
            try:
                await ws.close()
            except Exception:
                pass
        return ws

    app.router.add_get("/ws", ws_handler)
    app["sessions"] = sessions
    return app


def _loads(raw: str) -> dict:
    import json
    return json.loads(raw)


# ---------------------------------------------------------------- DataChannel 中继
class TerminalRelay:
    """通过 DataChannel 执行终端命令（无需开端口，走 P2P 加密通道）。

    这是 APK 侧实际使用的方式：控制端发
        {"type":"terminal","action":"exec","id":"c1","cmd":"ipconfig"}
    被控端执行后回
        {"type":"terminal","action":"result","id":"c1","ok":true,...}

    为什么优先这条路
    ----------------
    1. 不用开任何监听端口（信令端口以外零暴露）
    2. 走 WebRTC DTLS 加密，比本机 WS + token 更安全
    3. 不受 Cloudflare 的 WS 长度限制
    """

    def __init__(self, send_json: t.Callable[[dict], t.Any],
                 on_event=None):
        self._send = send_json
        self._on_event = on_event
        self.session = TerminalSession("cmd")
        self.enabled = True

    # ---------------------------------------------------------- 入口
    async def handle(self, msg: dict):
        action = str(msg.get("action") or msg.get("op") or "")
        if not self.enabled:
            await self._reply({"type": "terminal", "action": "error",
                               "message": "终端已被本机禁用"})
            return

        if action == "exec":
            cid = str(msg.get("id") or "")
            cmd = str(msg.get("cmd") or "")
            timeout = float(msg.get("timeout") or 30)
            if self._on_event:
                try:
                    self._on_event({"kind": "exec", "cmd": cmd[:200]})
                except Exception:
                    pass
            res = await self.session.run(cmd, timeout=min(timeout, 120))
            res["type"] = "terminal"
            res["action"] = "result"
            res["id"] = cid
            await self._reply(res)

        elif action == "shell":
            value = msg.get("value")
            self.session.shell = ("powershell" if value == "powershell"
                                  else "cmd")
            await self._reply({"type": "terminal", "action": "shell_ack",
                               "shell": self.session.shell})

        elif action == "info":
            await self._reply({
                "type": "terminal", "action": "info",
                "session": self.session.snapshot(),
                "cwd": os.getcwd(),
                "platform": sys.platform,
                "hostname": os.environ.get("COMPUTERNAME", ""),
            })

        else:
            await self._reply({"type": "terminal", "action": "error",
                               "message": "unknown action: %s" % action})

    async def _reply(self, obj: dict):
        try:
            r = self._send(obj)
            if asyncio.iscoroutine(r):
                await r
        except Exception as e:
            log.debug("terminal reply failed: %s", e)

    async def close(self):
        await self.session.cancel()

    def snapshot(self) -> dict:
        return dict(self.session.snapshot(), enabled=self.enabled)
