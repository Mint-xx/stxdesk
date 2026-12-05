# -*- coding: utf-8 -*-
"""端到端自检：真·WebRTC 握手 + 真·收流 + 真·DataChannel 全功能。

和 `webrtc_server.py --selftest` 的区别
---------------------------------------
后者只验证被控端能生成 answer、能编码；没有真对端做 DTLS/ICE，
所以 framesSent 一定是 0。
本脚本在进程内起一个**真实 aiortc 控制端**，走真实信令、真实 ICE 打洞、
真实收 RTP 包，然后用 DataChannel 跑完整套协议：

    mouse / key / setting / action / clipboard / file(list) / 多屏

这是"全链路通了"唯一可信的证明方式。

    python scripts/selftest_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import aiohttp
from aiortc import (RTCConfiguration, RTCIceServer, RTCPeerConnection,
                    RTCSessionDescription)

import dcproto as D
from config import CFG
from webrtc_server import WebRtcHost, setup_logging

PASS, FAIL = "\033[92mPASS\033[0m", "\033[91mFAIL\033[0m"
ok_all = True


def chk(name, ok, detail=""):
    global ok_all
    ok_all = ok_all and ok
    print("%s  %-38s %s" % (PASS if ok else FAIL, name, detail))


async def recv_until(ws, pred, timeout=8.0):
    """在信令流里等满足条件的帧。返回 dict 或 None。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            raw = await asyncio.wait_for(ws.receive(), timeout=1.0)
        except asyncio.TimeoutError:
            continue
        if raw.type is not aiohttp.WSMsgType.TEXT:
            return None
        d = json.loads(raw.data)
        sub = (d.get("payload") or {}).get("type", "")
        print("    [e2e] frame type=%s %s" % (d.get("type"), sub))
        if pred(d):
            return d
    return None


async def run_controller(port: int, host) -> dict:
    r = {
        "frames": 0, "dc_open": {}, "answer_ok": False, "video_res": None,
        "dtls": None, "peer_stats": None,
        "acks": {}, "dc_msgs": [],
    }

    async with aiohttp.ClientSession() as s:
        ws = await s.ws_connect("ws://127.0.0.1:%d/ws" % port,
                                timeout=aiohttp.ClientWSTimeout(ws_close=40))
        await ws.send_str(json.dumps({
            "type": "hello", "role": "controller",
            "deviceId": CFG.device_id, "pin": CFG.pin,
            "clientName": "e2e-controller", "proto": 1,
        }))
        welcome = json.loads((await asyncio.wait_for(ws.receive(), 8)).data)
        if welcome.get("type") != "welcome":
            return r

        servers = []
        for srv in welcome.get("iceServers") or []:
            servers.append(RTCIceServer(
                urls=srv["urls"], username=srv.get("username"),
                credential=srv.get("credential")))
        pc = RTCPeerConnection(RTCConfiguration(iceServers=servers))

        # 三条通道都要建：input / bulk / ctrl
        dcs = {}
        for label in ("input", "bulk", "ctrl"):
            dcs[label] = pc.createDataChannel(label, ordered=True)

        got_frames = asyncio.Event()

        for label, dc in dcs.items():
            def make_open(lbl):
                def _o():
                    r["dc_open"][lbl] = True

                return _o

            def make_msg(lbl):
                def _m(m):
                    try:
                        d = json.loads(m)
                    except Exception:
                        return
                    r["dc_msgs"].append((lbl, d))
                    # setting_ack 按 key 索引，action_ack 按 value 索引
                    if d.get("type") == "setting_ack":
                        r["acks"][d.get("key")] = d
                    elif d.get("type") == "action_ack":
                        r["acks"][d.get("value")] = d
                return _m

            dc.on("open", make_open(label))
            dc.on("message", make_msg(label))

        @pc.on("datachannel")
        def _on_dc(ch):
            lbl = ch.label()
            r["dc_open"][lbl] = True

            @ch.on("message")
            def _m(m):
                try:
                    d = json.loads(m)
                except Exception:
                    return
                r["dc_msgs"].append((lbl, d))
                if d.get("type") == "setting_ack":
                    r["acks"][d.get("key")] = d
                elif d.get("type") == "action_ack":
                    r["acks"][d.get("value")] = d

        @pc.on("track")
        def _on_track(track):
            if track.kind != "video":
                return

            async def _pump():
                try:
                    while r["frames"] < 12:
                        frame = await asyncio.wait_for(track.recv(), timeout=10)
                        r["frames"] += 1
                        r["video_res"] = (frame.width, frame.height)
                        got_frames.set()
                except Exception:
                    pass

            asyncio.ensure_future(_pump())

        pc.addTransceiver("video", direction="recvonly")

        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        await asyncio.wait_for(pc.wait_for_complete(), 6)
        await ws.send_str(json.dumps({
            "type": "signal",
            "payload": {"type": "offer", "sdp": pc.localDescription.sdp},
        }))

        ans = await recv_until(
            ws, lambda d: d.get("type") == "signal"
            and (d.get("payload") or {}).get("type") == "answer",
            timeout=15)
        if ans:
            sdp = ans["payload"]
            await pc.setRemoteDescription(
                RTCSessionDescription(sdp=sdp["sdp"], type="answer"))
            r["answer_ok"] = True

        # 等首帧
        try:
            await asyncio.wait_for(got_frames.wait(), 30)
        except asyncio.TimeoutError:
            pass
        r["dtls"] = pc.connectionState

        # ---- 等 input 通道开门
        for _ in range(60):
            if r["dc_open"].get("input"):
                break
            await asyncio.sleep(0.1)

        ch_in = dcs["input"]
        ch_bulk = dcs["bulk"]

        def send_in(obj):
            ch_in.send(json.dumps(obj, ensure_ascii=False))

        # ---- 1) 鼠标（新协议 type/action）
        send_in(D.mouse(0.5, 0.5, D.A_MOVE))
        await asyncio.sleep(0.25)
        send_in(D.mouse(0.25, 0.75, D.A_CLICK, "left"))
        await asyncio.sleep(0.25)
        send_in(D.scroll(0.5, 0.5, 2))
        await asyncio.sleep(0.25)

        # ---- 2) 键盘（新协议）
        send_in(D.key("esc", D.A_PRESS))
        await asyncio.sleep(0.2)
        send_in(D.combo(["win", "d"]))
        await asyncio.sleep(0.2)

        # ---- 3) 设置：鼠标模式 / 画质偏好
        send_in(D.setting(D.S_MOUSE_MODE, D.COORD_REL))
        await asyncio.sleep(0.5)
        send_in(D.setting(D.S_VIDEO_PREF, "quality"))
        await asyncio.sleep(0.5)

        # ---- 4) 动作：列显示器
        send_in(D.action(D.ACT_LIST_MONITORS))
        await asyncio.sleep(0.8)

        # ---- 5) 动作：切显示器
        send_in(D.action(D.ACT_SWITCH_MONITOR, index=0))
        await asyncio.sleep(0.8)

        # ---- 6) 动作：统计
        send_in(D.action(D.ACT_STATS))
        await asyncio.sleep(0.8)

        # ---- 7) 剪贴板（双向）
        send_in(D.clipboard("hello-from-phone", D.C_SET))
        await asyncio.sleep(0.6)

        # ---- 8) 文件：列目录（走 bulk 通道）
        ch_bulk.send(json.dumps(
            {"type": "file", "op": "list",
             "path": str(BASE)}, ensure_ascii=False))
        await asyncio.sleep(1.5)

        # ---- 9) 画质走 ctrl 通道
        if r["dc_open"].get("ctrl"):
            dcs["ctrl"].send(json.dumps(
                {"type": "quality", "fps": 45, "maxWidth": 1600,
                 "bitrateKbps": 5000}))
            await asyncio.sleep(1.2)

        # ---- 收尾：等统计
        await asyncio.sleep(3.5)
        if host.manager.active:
            r["peer_stats"] = dict(host.manager.peer._last_stats)

        await pc.close()
        await ws.close()
    return r


async def main():
    setup_logging("INFO")
    port = 18500
    host = WebRtcHost(port)
    await host.start()

    # 钩住 dispatcher 统计真实动作
    seen = {"mouse": 0, "key": 0, "combo": 0, "setting": 0, "action": 0,
            "clipboard": 0, "file": 0}

    try:
        disp = host.dispatcher
        orig = disp.handle

        def _wrap(raw):
            try:
                d = D.loads(raw)
                t = d.get("type")
                if t == D.T_MOUSE and d.get("action") == D.A_MOVE:
                    seen["mouse"] += 1
                elif t == D.T_KEY and d.get("action") == D.A_PRESS:
                    seen["key"] += 1
                elif t == D.T_KEY and d.get("action") == D.A_COMBO:
                    seen["combo"] += 1
                elif t == D.T_SETTING:
                    seen["setting"] += 1
                elif t == D.T_ACTION:
                    seen["action"] += 1
                elif t == D.T_CLIPBOARD:
                    seen["clipboard"] += 1
                elif t == D.T_FILE:
                    seen["file"] += 1
            except Exception:
                pass
            return orig(raw)

        disp.handle = _wrap
    except Exception as e:
        print("dispatcher hook failed:", e)

    try:
        r = await run_controller(port, host)

        chk("controller got answer", r["answer_ok"])
        chk("DTLS connected", r["dtls"] == "connected", str(r["dtls"]))
        chk("video frames received", r["frames"] > 0,
            "%d frames, res=%s" % (r["frames"], r["video_res"]))
        chk("3 datachannels open",
            all(r["dc_open"].get(k) for k in ("input", "bulk", "ctrl")),
            str(r["dc_open"]))
        chk("mouse events dispatched", seen["mouse"] > 0, "%d" % seen["mouse"])
        chk("key press dispatched", seen["key"] > 0, "%d" % seen["key"])
        chk("combo dispatched", seen["combo"] > 0, "%d" % seen["combo"])
        chk("setting dispatched", seen["setting"] >= 2, "%d" % seen["setting"])
        chk("action dispatched", seen["action"] >= 3, "%d" % seen["action"])
        chk("clipboard dispatched", seen["clipboard"] > 0,
            "%d" % seen["clipboard"])

        # ---- 回执
        acks = r["acks"]
        chk("setting_ack: mouse_mode", D.S_MOUSE_MODE in acks,
            str((acks.get(D.S_MOUSE_MODE) or {}).get("value")))
        chk("setting_ack: video_pref", D.S_VIDEO_PREF in acks,
            str((acks.get(D.S_VIDEO_PREF) or {}).get("value")))
        chk("action_ack: list_monitors",
            D.ACT_LIST_MONITORS in acks,
            "monitors=%d" % len((acks.get(D.ACT_LIST_MONITORS) or {})
                                .get("monitors") or []))
        chk("action_ack: switch_monitor",
            D.ACT_SWITCH_MONITOR in acks,
            str((acks.get(D.ACT_SWITCH_MONITOR) or {}).get("monitor")))
        chk("action_ack: stats", D.ACT_STATS in acks)

        # ---- 文件列表回执
        list_res = None
        for lbl, d in r["dc_msgs"]:
            if d.get("type") == "file" and d.get("op") == "list_result":
                list_res = d
                break
        chk("file list_result", list_res is not None,
            "entries=%d" % len((list_res or {}).get("entries") or []))
        chk("file list has roots", bool((list_res or {}).get("roots")),
            str((list_res or {}).get("roots"))[:40])

        # ---- 剪贴板回声：本机应已写入
        try:
            import pyperclip
            pasted = pyperclip.paste()
            chk("clipboard written to host", "hello-from-phone" in (pasted or ""),
                repr((pasted or "")[:30]))
        except Exception as e:
            chk("clipboard written to host", False, str(e))

        # ---- 统计
        stats = r["peer_stats"] or {}
        chk("stats: codec is H264", "H264" in (stats.get("codec") or ""),
            str(stats.get("codec")))
        chk("stats: bitrate > 0", (stats.get("bitrateKbps") or 0) > 0,
            "%s kbps" % stats.get("bitrateKbps"))
        chk("stats: framesSent > 0", (stats.get("framesSent") or 0) > 0,
            "%s" % stats.get("framesSent"))
        chk("stats: resolution", stats.get("resolution") == [1920, 1080],
            str(stats.get("resolution")))
        chk("stats: rtt sampled", stats.get("rttMs") is not None,
            "%s ms" % stats.get("rttMs"))
        chk("stats: monitor index", stats.get("monitor") == 0,
            str(stats.get("monitor")))
    finally:
        await host.stop()

    print("\n%s" % ("ALL PASS" if ok_all else "SOME FAILED"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
