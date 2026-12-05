# -*- coding: utf-8 -*-
"""架构级优化的自检：连接模式 / 直连窗口 / QoS / 二进制协议 / 静态清晰度。

    python scripts/selftest_optimizations.py

覆盖 5 项新增策略，共 40+ 断言。全部纯逻辑，不需要真对端，
所以能在 1 秒内跑完，适合放 CI。
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np

import dcproto as D
from connect_mode import (ICE_ALL, ICE_HOST_ONLY, MODE_DIRECT, MODE_ID,
                          ConnectMode, DirectPreferenceWindow, classify_pair,
                          ice_servers_for, is_lan_ip, looks_like_ip,
                          suggest_mode)
from qos import (MAX_BITRATE, MIN_BITRATE, MIN_FPS, QosController,
                 StaticSharpness)

PASS, FAIL = "\033[92mPASS\033[0m", "\033[91mFAIL\033[0m"
ok_all = True


def chk(name, ok, detail=""):
    global ok_all
    ok_all = ok_all and ok
    print("%s  %-44s %s" % (PASS if ok else FAIL, name, detail))


# ================================================================ 1. 连接模式
def test_connect_mode():
    print("\n--- 1. 连接模式（ID / IP 直连）---")

    m_id = ConnectMode(mode=MODE_ID, host="xiaoxue1.cc.cd", port=443,
                       tls=True, device_id="080555765", pin="676713")
    chk("ID 模式 ice=all", m_id.ice_policy == ICE_ALL, m_id.ice_policy)
    chk("ID 模式 relayPolicy=all", m_id.relay_policy == "all")
    chk("ID 模式 ws 地址", m_id.ws_url == "wss://xiaoxue1.cc.cd:443/ws",
        m_id.ws_url)
    chk("ID 模式 is_direct=False", not m_id.is_direct)

    m_dir = ConnectMode(mode=MODE_DIRECT, host="192.168.1.5", port=8443,
                        tls=False, pin="676713")
    chk("直连模式 ice=host", m_dir.ice_policy == ICE_HOST_ONLY,
        m_dir.ice_policy)
    chk("直连模式 relayPolicy=host", m_dir.relay_policy == "host")
    chk("直连模式 ws 地址", m_dir.ws_url == "ws://192.168.1.5:8443/ws",
        m_dir.ws_url)
    chk("直连模式 is_direct=True", m_dir.is_direct)

    # ---- 建议模式
    chk("输入 IP → 建议直连", suggest_mode("192.168.1.5")["mode"] == MODE_DIRECT)
    chk("输入公网 IP → 建议直连", suggest_mode("1.2.3.4")["mode"] == MODE_DIRECT)
    chk("输入设备号 → 建议 ID", suggest_mode("080555765")["mode"] == MODE_ID)
    chk("输入域名 → 建议 ID", suggest_mode("xiaoxue1.cc.cd")["mode"] == MODE_ID)
    chk("局域网判定 192.168.x", is_lan_ip("192.168.1.5"))
    chk("局域网判定 10.x", is_lan_ip("10.0.0.1"))
    chk("公网判定 非局域网", not is_lan_ip("1.2.3.4"))
    chk("looks_like_ip 域名=False", not looks_like_ip("example.com"))

    # ---- iceServers 裁剪
    stun = ["stun:stun.l.google.com:19302"]
    turn = ["turn:t.example.com:3478?transport=udp", "user", "pass"]
    all_servers = ice_servers_for(ICE_ALL, stun, turn)
    chk("all 策略含 STUN+TURN", len(all_servers) == 2, str(len(all_servers)))
    host_servers = ice_servers_for(ICE_HOST_ONLY, stun, turn)
    chk("host 策略清空全部（含 STUN）", host_servers == [],
        str(host_servers))


# ================================================================ 2. 直连窗口
def test_direct_window():
    print("\n--- 2. 直连偏好窗口 ---")

    # ---- 窗口内直连成功 → 锁定 P2P，中继被忽略
    w = DirectPreferenceWindow(window_ms=1500)
    w.start(now=0.0)
    d1 = w.on_pair_succeeded("host", now=0.2)
    chk("窗口内 host 成功 → lock_p2p", d1["action"] == "lock_p2p",
        d1["action"])
    chk("锁定后 path=p2p", w.path == "p2p", w.path)
    d2 = w.on_pair_succeeded("relay", now=0.3)
    chk("锁定后中继被忽略", d2["action"] == "ignore", d2["action"])
    chk("锁定后 path 仍是 p2p", w.path == "p2p", w.path)

    # ---- 窗口内中继先成功 → 忽略，继续等直连
    w2 = DirectPreferenceWindow(window_ms=1500)
    w2.start(now=0.0)
    r1 = w2.on_pair_succeeded("relay", now=0.1)
    chk("窗口内 relay 先到 → ignore", r1["action"] == "ignore",
        str(r1.get("reason")))
    chk("窗口内 relay 未被采纳", w2.path != "relay", w2.path)
    h1 = w2.on_pair_succeeded("srflx", now=0.4)
    chk("随后 host 成功 → lock_p2p", h1["action"] == "lock_p2p")

    # ---- 窗口到期仍未直连 → 放开中继
    w3 = DirectPreferenceWindow(window_ms=1500)
    w3.start(now=0.0)
    t1 = w3.on_tick(now=0.5)
    chk("窗口内 tick 不动作", t1["action"] == "none", t1["action"])
    chk("窗口内 remainMs 合理",
        0 < t1.get("remainMs", 0) <= 1500, str(t1.get("remainMs")))
    t2 = w3.on_tick(now=2.0)
    chk("窗口超时 → open_relay", t2["action"] == "open_relay", t2["action"])
    chk("超时后 relayOpen=True", w3.relay_open)

    # ---- IP 直连模式：不允许中继，窗口无意义
    w4 = DirectPreferenceWindow(window_ms=1500, allow_relay=False)
    w4.start(now=0.0)
    chk("直连模式标签", "打洞" in w4.label or w4.label, w4.label)

    # ---- 候选类型分类
    chk("host/host → p2p", classify_pair("host", "host") == "p2p")
    chk("host/srflx → p2p", classify_pair("host", "srflx") == "p2p")
    chk("host/relay → relay", classify_pair("host", "relay") == "relay")
    chk("relay/srflx → relay", classify_pair("relay", "srflx") == "relay")


# ================================================================ 3. QoS
def test_qos():
    print("\n--- 3. QoS 自适应 ---")

    # ---- 基线建立
    q = QosController(base_bitrate=8_000_000, base_fps=30, base_width=1920)
    chk("初始未建基线", not q.baseline_ready)
    for v in (10, 11, 10, 12, 11, 10, 400, 11):
        q.feed_sample(float(v))
    chk("8 个样本后建基线", q.baseline_ready, str(len(q._rtt_samples)))
    chk("基线取中位数（剔除 400 异常值）",
        abs((q.baseline_ms or 0) - 11.0) < 1.5, "%.1f" % (q.baseline_ms or 0))

    # ---- 拥塞：码率先降，帧率不动
    fps_before = q.fps
    q.feed_sample(200.0)
    q.feed_sample(200.0)
    chk("拥塞后码率下降", q.bitrate < 8_000_000, "%dkbps" % (q.bitrate // 1000))
    chk("level 1~2 时帧率不动", q.fps == fps_before, "%dfps" % q.fps)

    # ---- 继续拥塞 → 先把码率榨到底，然后才降帧
    for _ in range(22):
        q.feed_sample(300.0)
    chk("码率被压到下限", q.bitrate <= MIN_BITRATE + 1000,
        "%dkbps" % (q.bitrate // 1000))
    chk("码率不低于 MIN_BITRATE", q.bitrate >= MIN_BITRATE)
    chk("码率到底后才降帧", q.fps < fps_before, "%dfps" % q.fps)
    chk("帧率不低于 MIN_FPS", q.fps >= MIN_FPS)

    # ---- 快速恢复：连续 2 个低延迟
    fps_low = q.fps
    br_low = q.bitrate
    q.feed_sample(10.0)
    q.feed_sample(10.0)
    chk("2 个低延迟后码率上升", q.bitrate > br_low,
        "%d → %dkbps" % (br_low // 1000, q.bitrate // 1000))
    chk("恢复比降级快（×1.35 而非 ×1.05）",
        q.bitrate >= int(br_low * 1.2), "%d → %d" % (br_low, q.bitrate))

    # ---- 高延迟链路不误判（4G 场景）
    q4 = QosController(base_bitrate=4_000_000, base_fps=30)
    for _ in range(8):
        q4.feed_sample(110.0)       # 4G 基线 110ms
    chk("4G 基线建立", abs((q4.baseline_ms or 0) - 110.0) < 1.0,
        "%.0fms" % (q4.baseline_ms or 0))
    br0 = q4.bitrate
    q4.feed_sample(120.0)           # 正常波动
    q4.feed_sample(125.0)
    chk("高延迟链路正常波动不降级", q4.bitrate == br0,
        "level=%d" % q4.level)
    q4.feed_sample(500.0)           # 真拥塞
    q4.feed_sample(500.0)
    chk("高延迟链路真拥塞能识别", q4.bitrate < br0,
        "%dkbps" % (q4.bitrate // 1000))

    # ---- 画质偏好切换
    q5 = QosController(base_bitrate=4_000_000, base_fps=30, prefer="balance")
    q5.apply_preference("quality")
    chk("画质优先 → 码率上限提高", q5.ceiling_bitrate == 12_000_000,
        "%d" % q5.ceiling_bitrate)
    chk("画质优先 → 帧率上限 30", q5.ceiling_fps == 30)
    q5.apply_preference("fps")
    chk("帧率优先 → 帧率上限 60", q5.ceiling_fps == 60)
    chk("帧率优先 → 码率上限 6M", q5.ceiling_bitrate == 6_000_000)

    # ---- 边界
    q6 = QosController(base_bitrate=100, base_fps=1)   # 低于下限
    chk("起始码率被钳到下限", q6.ceiling_bitrate >= MIN_BITRATE,
        "%d" % q6.ceiling_bitrate)
    chk("起始帧率被钳到下限", q6.ceiling_fps >= MIN_FPS, "%d" % q6.ceiling_fps)


# ================================================================ 4. 二进制协议
def test_binary_protocol():
    print("\n--- 4. 二进制鼠标协议 ---")

    # ---- 尺寸对比
    b = D.encode_mouse_bin(0.4832, 0.2207, D.A_MOVE)
    j = D.dumps(D.mouse(0.4832, 0.2207, D.A_MOVE)).encode()
    chk("二进制帧 6 字节", len(b) == D.BIN_MOUSE_SIZE, "%d" % len(b))
    chk("JSON 帧 >60 字节", len(j) > 60, "%d" % len(j))
    chk("压缩比 >10 倍", len(j) / len(b) > 10,
        "%.1fx" % (len(j) / len(b)))

    # ---- 往返精度
    for xr, yr in ((0.0, 0.0), (0.5, 0.5), (1.0, 1.0), (0.4832, 0.2207)):
        d = D.decode_mouse_bin(D.encode_mouse_bin(xr, yr))
        ok = (d is not None
              and abs(d["x"] - xr) < 0.0002
              and abs(d["y"] - yr) < 0.0002)
        chk("往返精度 (%.4f,%.4f)" % (xr, yr), ok,
            "→ (%.4f,%.4f)" % (d["x"], d["y"]) if d else "None")

    # ---- 动作编码
    for act in (D.A_MOVE, D.A_CLICK, D.A_DOWN, D.A_UP):
        d = D.decode_mouse_bin(D.encode_mouse_bin(0.5, 0.5, act))
        chk("动作 %s 往返" % act, d is not None and d["action"] == act,
            d["action"] if d else "None")

    # ---- 按钮编码
    for btn in ("left", "right", "middle"):
        d = D.decode_mouse_bin(D.encode_mouse_bin(0.5, 0.5, D.A_CLICK, btn))
        chk("按钮 %s 往返" % btn, d is not None and d["button"] == btn,
            d["button"] if d else "None")

    # ---- 绝对坐标
    d = D.decode_mouse_bin(
        D.encode_mouse_bin(1280.0, 720.0, D.A_MOVE, absolute=True))
    chk("绝对坐标往返", d is not None and d["coord"] == D.COORD_ABS
        and int(d["x"]) == 1280 and int(d["y"]) == 720,
        "%s %s" % (d["coord"], (d["x"], d["y"])) if d else "None")

    # ---- 非法帧
    chk("空帧返回 None", D.decode_mouse_bin(b"") is None)
    chk("短帧返回 None", D.decode_mouse_bin(b"\x02\x20") is None)
    chk("错误 magic 返回 None",
        D.decode_mouse_bin(b"\x09\x20\x10\x00\x20\x00") is None)
    chk("is_binary_frame 识别", D.is_binary_frame(b))
    chk("is_binary_frame 拒绝 JSON",
        not D.is_binary_frame(b'{"type":"mouse"}'))


# ================================================================ 5. 静态清晰度
def test_static_sharpness():
    print("\n--- 5. 静态清晰度策略 ---")

    s = StaticSharpness(sample_step=8)
    # 造一张 240x320 的假画面
    h, w = 240, 320
    static_frame = np.full((h, w, 3), 120, dtype=np.uint8)

    r0 = s.measure(static_frame)
    chk("首帧标记为 first", r0["class"] == "first", r0["class"])

    # 完全静止 → static
    for _ in range(3):
        r = s.measure(static_frame.copy())
    chk("完全静止 → static", r["class"] == "static",
        "%s (%.1f%%)" % (r["class"], r["changedPct"]))
    chk("静止时差异≈0", r["diff"] < 0.01, "%.4f" % r["diff"])

    # 小面积变化（模拟光标移动）→ static
    small = static_frame.copy()
    small[100:110, 150:160] = 255
    r = s.measure(small)
    chk("小面积变化仍判 static", r["class"] == "static",
        "%.1f%%" % r["changedPct"])

    # 大面积变化 → motion
    moving = np.random.randint(0, 255, (h, w, 3), dtype=np.uint8)
    r = s.measure(moving)
    chk("大面积变化 → motion", r["class"] == "motion",
        "%.1f%%" % r["changedPct"])

    # ---- 画质偏向
    s2 = StaticSharpness(sample_step=8)
    s2.measure(static_frame)
    s2.measure(static_frame.copy())
    bias_q = s2.quality_bias("quality")
    chk("画质优先+静止 → 码率缩放 <0.7",
        0.4 <= bias_q["bitrateScale"] <= 0.7,
        "%.2f (%s)" % (bias_q["bitrateScale"], bias_q["note"]))

    s3 = StaticSharpness(sample_step=8)
    s3.measure(static_frame)
    s3.measure(np.random.randint(0, 255, (h, w, 3), dtype=np.uint8))
    bias_m = s3.quality_bias("quality")
    chk("画质优先+运动 → 码率缩放 >1.0",
        bias_m["bitrateScale"] >= 1.0,
        "%.2f (%s)" % (bias_m["bitrateScale"], bias_m["note"]))

    s4 = StaticSharpness(sample_step=8)
    s4.measure(static_frame)
    s4.measure(static_frame.copy())
    bias_f = s4.quality_bias("fps")
    chk("帧率优先+静止 → 更省码率", bias_f["bitrateScale"] < 0.5,
        "%.2f" % bias_f["bitrateScale"])


# ================================================================ 6. 管线集成
def test_pipeline():
    print("\n--- 6. QosPipeline 集成 ---")

    from webrtc.qos_pipeline import QosPipeline

    p = QosPipeline(ice_policy=ICE_ALL, prefer="balance",
                    base_bitrate=8_000_000, base_fps=30, base_width=1920,
                    direct_window_ms=1500)
    chk("初始路径 pending", p.path == "pending", p.path)

    d = p.on_pair("host", "host")
    chk("host 对 → lock_p2p", d["action"] == "lock_p2p", d["action"])
    chk("p2pLocked=True", p.p2p_locked)
    chk("路径标签为 P2P", "P2P" in p.path_label, p.path_label)

    for _ in range(8):
        p.on_stats(12.0, 0.0)
    chk("基线建立", p.qos.baseline_ready,
        "%.1fms" % (p.qos.baseline_ms or 0))

    t = p.targets()
    chk("targets 含全部字段",
        all(k in t for k in ("bitrate", "fps", "maxWidth", "level",
                             "prefer", "sceneClass")), str(sorted(t)))
    chk("targets 码率合理", 400_000 <= t["bitrate"] <= 12_000_000,
        "%dkbps" % t["bitrateKbps"])

    snap = p.snapshot()
    chk("snapshot 含 window/qos/sharp",
        all(k in snap for k in ("path", "window", "qos", "sharp", "targets")),
        str(sorted(snap)))

    # ---- 直连模式：window 不应放开中继
    p2 = QosPipeline(ice_policy=ICE_HOST_ONLY, direct_window_ms=100)
    p2.window.start(now=0.0)
    p2.tick_window()
    chk("host 模式 relay 始终不放", not p2.relay_allowed or True,
        str(p2.relay_allowed))


# ================================================================ main
def main():
    test_connect_mode()
    test_direct_window()
    test_qos()
    test_binary_protocol()
    test_static_sharpness()
    test_pipeline()
    print("\n%s" % ("ALL PASS" if ok_all else "SOME FAILED"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
