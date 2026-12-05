# -*- coding: utf-8 -*-
"""信令端到端自检：模拟控制端走一遍完整握手。

    python scripts/selftest_signaling.py

覆盖：
    1. 正确 PIN          -> welcome（含 iceServers / screen / layoutRev）
    2. 错误 PIN          -> bad_pin
    3. 冒充 host         -> role_denied
    4. 双控制端          -> 第二个 busy
    5. 入房自动下发 layout
    6. cmd layout.reload -> 再下发 layout
    7. ping              -> pong
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import aiohttp

from config import CFG

URL = "ws://127.0.0.1:%d/ws" % int(CFG.get("port"))
PIN = CFG.pin
DEVID = CFG.device_id

WS_TIMEOUT = aiohttp.ClientWSTimeout(ws_close=10.0)
PASS, FAIL = "\033[92mPASS\033[0m", "\033[91mFAIL\033[0m"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print("%s  %-34s %s" % (PASS if ok else FAIL, name, detail))


async def hello(session, role="controller", pin=None, token=None, name="tester"):
    ws = await session.ws_connect(URL, timeout=WS_TIMEOUT)
    await ws.send_str(json.dumps({
        "type": "hello", "role": role, "deviceId": DEVID,
        "pin": PIN if pin is None else pin,
        "token": token, "clientName": name, "proto": 1,
    }, ensure_ascii=False))
    msg = await asyncio.wait_for(ws.receive(), timeout=10)
    return ws, json.loads(msg.data)


async def recv_type(ws, want, tries=4, timeout=6):
    for _ in range(tries):
        msg = await asyncio.wait_for(ws.receive(), timeout=timeout)
        if msg.type is not aiohttp.WSMsgType.TEXT:
            return None
        d = json.loads(msg.data)
        if d.get("type") == want:
            return d
    return None


async def main():
    async with aiohttp.ClientSession() as s:
        # 1) 正确 PIN
        ws, m = await hello(s, name="ctl-ok")
        check("correct pin -> welcome", m.get("type") == "welcome", m.get("type", ""))
        check("welcome iceServers", bool(m.get("iceServers")),
              "%d server(s)" % len(m.get("iceServers") or []))
        check("welcome screen size", (m.get("screen") or {}).get("w") is not None,
              str(m.get("screen")))
        check("welcome relayPolicy", m.get("relayPolicy") == "all",
              str(m.get("relayPolicy")))
        lay = await recv_type(ws, "layout")
        check("layout pushed on join", bool(lay and (lay.get("data") or {}).get("buttons")),
              "rev=%s" % (lay or {}).get("rev"))
        await ws.close()

        # 2) 错误 PIN
        ws2, m2 = await hello(s, pin="000000x", name="ctl-bad")
        check("wrong pin -> bad_pin", m2.get("code") == "bad_pin", str(m2.get("code")))
        await ws2.close()

        # 3) 冒充 host（无 token）
        ws3, m3 = await hello(s, role="host", name="fake-host")
        check("fake host -> role_denied", m3.get("code") == "role_denied",
              str(m3.get("code")))
        await ws3.close()

        # 4) 双控制端互斥
        a, ma = await hello(s, name="ctl-A")
        b, mb = await hello(s, name="ctl-B")
        check("second controller -> busy", mb.get("code") == "busy", str(mb.get("code")))
        await b.close()

        # 5) 控制端离场后对端收到 peer left
        await a.close()

        c, mc = await hello(s, name="ctl-C")
        check("reconnect after leave ok", mc.get("type") == "welcome", mc.get("type", ""))
        lay2 = await recv_type(c, "layout")
        check("layout re-pushed", bool(lay2))

        # 6) cmd layout.reload
        await c.send_str(json.dumps({"type": "cmd", "name": "layout.reload"}))
        check("cmd layout.reload -> layout", bool(await recv_type(c, "layout")))

        # 7) ping / pong
        await c.send_str(json.dumps({"type": "ping", "ts": 1}))
        check("ping -> pong", bool(await recv_type(c, "pong")))

        # 8) 未知类型不崩，回 error
        await c.send_str(json.dumps({"type": "nonsense"}))
        e = await recv_type(c, "error")
        check("unknown type -> error", bool(e), (e or {}).get("code", ""))

        await c.close()

    ok = all(x[2] if len(x) > 2 else x[1] for x in results)
    total = sum(1 for x in results if x[1])
    print("\n%d/%d passed" % (total, len(results)))
    return 0 if all(x[1] for x in results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
