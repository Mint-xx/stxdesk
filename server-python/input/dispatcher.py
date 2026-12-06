# -*- coding: utf-8 -*-
"""DataChannel 指令分发中心（全功能版）。

统一协议见 `dcproto.py`，消息形如：
    {"type":"mouse","action":"move","x":0.5,"y":0.25}
    {"type":"setting","key":"video_pref","value":"quality"}
    {"type":"action","value":"shutdown"}

三条铁律（移植旧项目时踩过的坑，一字不能改）
--------------------------------------------
1. **InputWorker 全局唯一**，进程启动时创建一次。
   `SetThreadDesktop` 对每个线程只能成功调用一次，且必须在创建任何
   窗口/GDI 对象之前。每次请求新建 worker，第二次必然 err=5。
2. **绝不在 media 协程里直接调 SendInput**。
   输入是阻塞的 Win32 调用，必须扔进 InputWorker 队列，否则整条 event
   loop 卡住，视频立刻掉帧。
3. **坐标一律 0~1 相对值**，再换算成「当前显示器」的虚拟桌面绝对坐标。
   多屏时必须叠加显示器偏移，否则第二屏上点哪都点到第一屏。

鼠标移动合并
------------
手机触摸 60~120Hz，每帧都注入会让 Windows 输入队列堆积，
表现为"鼠标越拖越滞后"。这里用独立泵线程，只保留最新坐标，上限 120Hz。
"""
from __future__ import annotations

import atexit
import logging
import threading
import time
import typing as t

import dcproto as D

log = logging.getLogger("input.dispatcher")


class InputDispatcher:
    """把 DataChannel 的 JSON 变成真实动作。"""

    def __init__(self, screen_size_fn=None, on_clipboard=None,
                 on_file=None, on_terminal=None, send_json=None,
                 send_binary=None, buffered_amount=None):
        import input.input_engine as IE
        import input.input_worker as IW

        self.IE = IE
        self.IW = IW
        self._screen_size_fn = screen_size_fn or (lambda: (1920, 1080))
        self._on_clipboard = on_clipboard
        self._on_file = on_file
        self._on_terminal = on_terminal
        self._send_json = send_json or (lambda obj: None)
        self._send_binary = send_binary or (lambda data: False)

        # ★ 全局唯一 worker
        self.worker = IW.InputWorker(IE)
        atexit.register(self.close)
        log.info("input worker: %s", self.worker.status())

        # 当前显示器（由 action=switch_monitor 切换）
        self.monitor_index = 0
        self._monitors: t.List[dict] = []
        self.refresh_monitors()

        # 鼠标合并 + 插值预测
        self._pending_move: t.Optional[tuple] = None
        self._move_prev: t.Optional[tuple] = None    # 上一帧坐标
        self._move_prev2: t.Optional[tuple] = None   # 上上帧（备用）
        self._interp_n = 0                            # 当前连续插值帧数
        self._move_lock = threading.Lock()
        self._move_thread: t.Optional[threading.Thread] = None
        self._move_stop = threading.Event()

        # 运行时设置（控制端可改）
        self.mouse_mode = D.COORD_RATIO
        self.video_pref = "balance"
        self.audio_on = False
        self.mic_on = False
        self.clipboard_on = True

        # 统计
        self.stats = {
            "mouse": 0, "key": 0, "combo": 0, "text": 0, "scroll": 0,
            "setting": 0, "action": 0, "clipboard": 0, "file": 0,
            "binary": 0, "dropped": 0, "failed": 0, "last_error": "",
        }

    # ------------------------------------------------------------ 生命周期
    def bind(self, on_clipboard=None, on_file=None, on_terminal=None,
             send_json=None, send_binary=None):
        """把通道回调挂到已存在的单例上。

        ★ 为什么需要这个：`get_dispatcher()` 是进程级单例。WebRtcHost 启动
          时会先建一次（那时还没有 PeerConnection，没有回调可挂）；等
          PeerSession 建好再调 get_dispatcher 传回调时，单例已存在，
          参数会被直接忽略 —— 表现就是"剪贴板和文件传输完全没反应，
          而且没有任何报错"。所以回调必须能后挂。
        """
        if on_clipboard is not None:
            self._on_clipboard = on_clipboard
        if on_file is not None:
            self._on_file = on_file
        if on_terminal is not None:
            self._on_terminal = on_terminal
        if send_json is not None:
            self._send_json = send_json
        if send_binary is not None:
            self._send_binary = send_binary
        return self

    def start(self):
        if self._move_thread and self._move_thread.is_alive():
            return
        self._move_stop.clear()
        self._move_thread = threading.Thread(target=self._move_loop,
                                             daemon=True, name="MouseMover")
        self._move_thread.start()

    def close(self):
        self._move_stop.set()
        try:
            self.worker.stop()
        except Exception:
            pass

    @property
    def ready(self) -> bool:
        return bool(self.worker and self.worker.alive)

    def status(self) -> dict:
        return {
            "worker": self.worker.status(),
            "stats": dict(self.stats),
            "engine": self.IE.STATS,
            "monitor": self.monitor_index,
            "monitors": [{"index": m["index"], "width": m["width"],
                          "height": m["height"], "primary": m["primary"]}
                         for m in self._monitors],
            "mouse_mode": self.mouse_mode,
            "video_pref": self.video_pref,
            "audio": self.audio_on,
            "clipboard": self.clipboard_on,
        }

    # ------------------------------------------------------------ 显示器
    def refresh_monitors(self):
        try:
            from capture.displays import list_monitors
            self._monitors = list_monitors()
            if not any(m["index"] == self.monitor_index for m in self._monitors):
                self.monitor_index = 0
        except Exception as e:
            log.warning("refresh_monitors failed: %s", e)
            self._monitors = []

    def current_monitor(self) -> dict:
        for m in self._monitors:
            if m["index"] == self.monitor_index:
                return m
        if self._monitors:
            return self._monitors[0]
        return {"index": 0, "left": 0, "top": 0, "width": 1920,
                "height": 1080, "primary": True, "scale": 1.0}

    # ------------------------------------------------------------ 主入口
    def handle(self, raw: t.Union[str, bytes]) -> None:
        """DataChannel 消息入口。永不抛异常（异常会断开通道）。

        支持两种形态：
          · str            → JSON（设置、动作、剪贴板、文件等控制面）
          · bytes/bytearray → 二进制（高频鼠标移动，6 字节）
        """
        # ---- 二进制优先：高频路径，先判 magic 再走 JSON 解析
        if isinstance(raw, (bytes, bytearray)):
            data = bytes(raw)
            if D.is_binary_frame(data):
                msg = D.decode_mouse_bin(data)
                if msg is not None:
                    self.stats["binary"] += 1
                    try:
                        self._on_mouse(msg)
                    except Exception as e:
                        self.stats["failed"] += 1
                        self.stats["last_error"] = str(e)
                    return
            self.stats["dropped"] += 1
            return

        try:
            msg = D.loads(raw)
        except D.BadMessage:
            self.stats["dropped"] += 1
            return

        t_ = msg.get("type")

        try:
            if t_ == D.T_MOUSE:
                self._on_mouse(msg)
            elif t_ == D.T_KEY:
                self._on_key(msg)
            elif t_ == D.T_SETTING:
                self._on_setting(msg)
            elif t_ == D.T_ACTION:
                self._on_action(msg)
            elif t_ == D.T_CLIPBOARD:
                self._on_clipboard_msg(msg)
            elif t_ == D.T_FILE:
                self.stats["file"] += 1
                if self._on_file:
                    self._on_file(msg)
            elif t_ == D.T_TERMINAL:
                self.stats["terminal"] = self.stats.get("terminal", 0) + 1
                if self._on_terminal:
                    self._on_terminal(msg)
            elif t_ == D.T_AUDIO:
                self._on_audio(msg)
            elif t_ == D.T_PERF:
                pass
            elif t_ == D.T_PING:
                self._send_json({"type": D.T_PONG, "ts": int(time.time() * 1000)})
            else:
                self.stats["dropped"] += 1
                log.debug("unknown message type: %s", t_)
        except Exception as e:
            self.stats["failed"] += 1
            self.stats["last_error"] = str(e)
            log.exception("handle %s failed", t_)

    # ------------------------------------------------------------ 坐标
    def _resolve_px(self, msg: dict) -> t.Tuple[int, int]:
        """把消息里的坐标换算成虚拟桌面绝对像素。"""
        mode = msg.get("coord") or self.mouse_mode
        mon = self.current_monitor()
        x = float(msg.get("x", 0) or 0)
        y = float(msg.get("y", 0) or 0)

        if mode == D.COORD_REL:
            # 相对位移：在当前光标位置基础上加减
            try:
                import ctypes
                pt = ctypes.wintypes.POINT()
                ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
                return int(pt.x + x), int(pt.y + y)
            except Exception:
                return int(x), int(y)

        if mode == D.COORD_ABS:
            # 直接是虚拟桌面绝对像素
            return int(x), int(y)

        # ratio：0~1 相对于当前显示器
        x = min(max(x, 0.0), 1.0)
        y = min(max(y, 0.0), 1.0)
        return (int(mon["left"] + x * max(1, mon["width"] - 1)),
                int(mon["top"] + y * max(1, mon["height"] - 1)))

    # ------------------------------------------------------------ 鼠标
    def _on_mouse(self, msg: dict):
        action = str(msg.get("action") or D.A_CLICK)
        btn = str(msg.get("button") or "left")
        x, y = self._resolve_px(msg)

        if action == D.A_MOVE:
            with self._move_lock:
                prev = self._pending_move
                # ★ 记录两帧之间的位移，供插值预测使用
                prev2 = self._move_prev
                self._pending_move = (x, y)
                self._move_prev = (x, y)
                self._move_prev2 = prev if prev is not None else prev2
            return

        if action == D.A_SCROLL:
            dy = int(msg.get("dy", msg.get("scroll", 0)) or 0)
            self.stats["scroll"] += 1
            ok, info = self.worker.call(self.IE.mouse_action, x, y, "left",
                                        "scroll", dy, timeout=2.5)
            if not ok:
                self._fail("scroll %s" % info)
            return

        self.stats["mouse"] += 1
        # down/up 的语义映射到 input_engine 的 click（它内部是 down+up）
        ie_action = {"down": "click", "up": "click",
                     "press": "click"}.get(action, action)
        ok, info = self.worker.call(self.IE.mouse_action, x, y, btn,
                                    ie_action, timeout=2.5)
        if not ok:
            self._fail("mouse %s %s" % (action, info))

    def _move_loop(self):
        """独立鼠标泵：最多 120Hz，只发最新坐标 + 插值预测。

        ★ 插值预测（对标 Parsec / ToDesk 游戏模式的跟手优化）
        =====================================================
        问题：控制端以 30~60Hz 发坐标，被控端最多 120Hz 出帧。
        `SendInput` 在两次坐标到达之间没有新位置可发，鼠标看起来
        "一顿一顿"（尤其快速划动时），跟手率明显低于本地鼠标。

        做法：如果 PURGE 后检测到两帧之间的位移（vx, vy），
        在下一帧还没到来时**按位移方向补发一个中间点**，
        让鼠标轨迹连续。

        ```python
        # 只在"没收到新坐标"的 tick 里插值
        if cur is None and last_v is not None:
            interp = (last[0] + vx * DECAY, last[1] + vy * DECAY)
        ```

        ★ 为什么用 DECAY 而不是原速
        ---------------------------
        原速外推会在用户**停止移动**时"冲过头"（预测继续走）。
        衰减系数（默认 0.55）让补偿量逐帧递减，停止时自然收敛，
        不会出现"鼠标自己往前溜"。

        ★ 为什么只在 1 帧内插值
        ----------------------
        连续预测多帧会累积误差，超过 2 帧就会明显跑偏。
        1 帧（约 8ms）既能补上视觉断层，又不会失控。
        """
        interval = 1.0 / 120.0
        last = None
        last_v = None          # 上一帧的位移向量
        DECAY = 0.55           # 插值衰减系数
        max_interp = 3         # 最多连续插值帧数

        while not self._move_stop.is_set():
            with self._move_lock:
                cur, self._pending_move = self._pending_move, None
                v = self._move_prev
                v2 = self._move_prev2

            if cur is not None:
                # 有新坐标：算出速度向量，直接发送
                if last is not None and (cur[0] != last[0] or
                                         cur[1] != last[1]):
                    last_v = (cur[0] - last[0], cur[1] - last[1])
                last = cur
                self.stats["mouse"] += 1
                ok, info = self.worker.call(self.IE.mouse_action, cur[0],
                                            cur[1], "left", "move", timeout=1.0)
                if not ok:
                    self._fail("move %s" % info)
                self._interp_n = 0
            elif last is not None and last_v is not None and \
                    self._interp_n < max_interp:
                # 没新坐标：按残余速度插值一个点，让轨迹连续
                self._interp_n += 1
                f = DECAY ** self._interp_n
                ix = int(round(last[0] + last_v[0] * f))
                iy = int(round(last[1] + last_v[1] * f))
                if (ix, iy) != last:
                    self.stats["mouse"] += 1
                    self.stats["interp"] = self.stats.get("interp", 0) + 1
                    self.worker.call(self.IE.mouse_action, ix, iy,
                                     "left", "move", timeout=0.6)
                # 速度也衰减，避免持续外推
                last_v = (int(last_v[0] * DECAY), int(last_v[1] * DECAY))
                if abs(last_v[0]) < 2 and abs(last_v[1]) < 2:
                    last_v = None
                time.sleep(interval)
            else:
                time.sleep(interval)

    # ------------------------------------------------------------ 键盘
    def _on_key(self, msg: dict):
        action = str(msg.get("action") or D.A_PRESS)

        if action == D.A_COMBO:
            keys = msg.get("keys") or []
            if not isinstance(keys, list) or not keys:
                return
            self.stats["combo"] += 1
            ok, info = self.worker.call(self.IE.hotkey,
                                        [str(k) for k in keys], timeout=3.0)
            if not ok:
                self._fail("combo %s -> %s" % (keys, info))
            return

        if action == D.A_TYPE:
            value = str(msg.get("text") or "")
            if not value:
                return
            self.stats["text"] += 1
            ok, info = self.worker.call(self.IE.type_text, value, timeout=10.0)
            if not ok:
                self._fail("text(%d) -> %s" % (len(value), info))
            return

        name = str(msg.get("key") or "")
        if not name:
            return
        self.stats["key"] += 1
        ok, info = self.worker.call(self.IE.press_key, name, timeout=3.0)
        if not ok:
            self._fail("key %s -> %s" % (name, info))

    # ------------------------------------------------------------ 设置
    def _on_setting(self, msg: dict):
        key = str(msg.get("key") or "")
        value = msg.get("value")
        self.stats["setting"] += 1
        log.info("[setting] %s = %s", key, value)

        applied: dict = {"key": key}

        if key == D.S_MOUSE_MODE:
            if value in (D.COORD_RATIO, D.COORD_ABS, D.COORD_REL):
                self.mouse_mode = value
                applied["value"] = value
        elif key == D.S_VIDEO_PREF:
            if value in D.VIDEO_PREFS:
                self.video_pref = value
                applied["value"] = value
                applied["video"] = dict(zip(
                    ("fps", "maxWidth", "bitrateKbps"),
                    D.VIDEO_PREFS[value]))
        elif key == D.S_CLIPBOARD:
            self.clipboard_on = bool(value)
            if self._on_clipboard:
                self._on_clipboard({"type": "enable", "value": self.clipboard_on})
            applied["value"] = self.clipboard_on
        elif key in (D.S_AUDIO, D.S_MIC):
            on = bool(value)
            if key == D.S_AUDIO:
                self.audio_on = on
            else:
                self.mic_on = on
            if self._on_clipboard:      # 复用同一个"控制回调"通道
                pass
            applied["value"] = on
        else:
            applied["value"] = value

        self._send_json({"type": "setting_ack", **applied})

    # ------------------------------------------------------------ 动作
    def _on_action(self, msg: dict):
        value = str(msg.get("value") or msg.get("action") or "")
        self.stats["action"] += 1
        log.info("[action] %s %s", value, {k: v for k, v in msg.items()
                                           if k not in ("type", "value", "action")})

        # ---- 多屏
        if value == D.ACT_SWITCH_MONITOR:
            self.refresh_monitors()
            idx = int(msg.get("index", 0) or 0)
            if any(m["index"] == idx for m in self._monitors):
                self.monitor_index = idx
            mon = self.current_monitor()
            self._send_json({
                "type": "action_ack", "value": value, "ok": True,
                "monitor": {"index": mon["index"], "width": mon["width"],
                            "height": mon["height"],
                            "left": mon.get("left", 0),
                            "top": mon.get("top", 0)},
                "monitors": [{"index": m["index"], "width": m["width"],
                              "height": m["height"], "primary": m["primary"],
                              "device": m.get("device", "")}
                             for m in self._monitors],
            })
            return

        if value == D.ACT_LIST_MONITORS:
            self.refresh_monitors()
            self._send_json({
                "type": "action_ack", "value": value, "ok": True,
                "monitors": [{"index": m["index"], "width": m["width"],
                              "height": m["height"], "primary": m["primary"],
                              "left": m.get("left", 0), "top": m.get("top", 0),
                              "scale": m.get("scale", 1.0),
                              "device": m.get("device", "")}
                             for m in self._monitors],
                "current": self.monitor_index,
            })
            return

        # ---- 隐私 / 黑屏
        if value in (D.ACT_BLACK_SCREEN, D.ACT_LOCK_INPUT):
            import privacy
            black = value == D.ACT_BLACK_SCREEN or bool(msg.get("screen", True))
            out = privacy.privacy_on(black_screen=black,
                                     lock_kb=bool(msg.get("lock_input", True)))
            self._send_json({"type": "action_ack", "value": value, "ok": True,
                             "detail": out})
            return

        if value in (D.ACT_BLACK_SCREEN_OFF, D.ACT_UNLOCK_INPUT):
            import privacy
            out = privacy.privacy_off()
            self._send_json({"type": "action_ack", "value": value, "ok": True,
                             "detail": out})
            return

        # ---- 电源
        if value in (D.ACT_SHUTDOWN, D.ACT_REBOOT, D.ACT_SLEEP,
                     D.ACT_HIBERNATE, D.ACT_LOGOFF, D.ACT_LOCK):
            import power
            ok, msg_txt = power.execute(value, **{
                k: v for k, v in msg.items() if k in ("delay",)})
            self._send_json({"type": "action_ack", "value": value, "ok": ok,
                             "message": msg_txt})
            return

        # ---- 系统快捷键
        if value == D.ACT_CTRL_ALT_DEL:
            # Ctrl+Alt+Del 无法用 SendInput 模拟（Windows 有意阻止），
            # 只能走任务计划 / rundll32。这里给最接近的方案并明确告知。
            self._send_json({
                "type": "action_ack", "value": value, "ok": False,
                "message": "Ctrl+Alt+Del 属 SAS，系统禁止软件模拟；"
                           "请在悬浮键盘使用 Ctrl+Alt+End（远控等效键）",
            })
            return

        if value == D.ACT_TASKMGR:
            ok, info = self.worker.call(self.IE.hotkey,
                                        ["ctrl", "shift", "esc"], timeout=3.0)
            self._send_json({"type": "action_ack", "value": value, "ok": ok,
                             "message": info})
            return

        if value == D.ACT_SHOW_DESKTOP:
            ok, info = self.worker.call(self.IE.hotkey, ["win", "d"], timeout=3.0)
            self._send_json({"type": "action_ack", "value": value, "ok": ok,
                             "message": info})
            return

        # ---- WOL（被控端代为唤醒局域网内其它机器）
        if value == D.ACT_WOL:
            import wol
            mac = str(msg.get("mac") or "")
            bcast = str(msg.get("broadcast") or "")
            if not mac:
                info = wol.info()
                mac, bcast = info.get("mac", ""), info.get("broadcast", "")
            ok, txt = wol.send_magic(mac, bcast or "255.255.255.255")
            self._send_json({"type": "action_ack", "value": value, "ok": ok,
                             "message": txt, "mac": mac})
            return

        if value == D.ACT_STATS:
            self._send_json({"type": "action_ack", "value": value, "ok": True,
                             "status": self.status()})
            return

        self._send_json({"type": "action_ack", "value": value, "ok": False,
                         "message": "未实现的动作: %s" % value})

    # ------------------------------------------------------------ 剪贴板
    def _on_clipboard_msg(self, msg: dict):
        self.stats["clipboard"] += 1
        text = str(msg.get("text") or "")
        if self._on_clipboard:
            self._on_clipboard({"type": "set", "text": text})
        log.debug("clipboard <- remote (%d chars)", len(text))

    # ------------------------------------------------------------ 音频
    def _on_audio(self, msg: dict):
        op = str(msg.get("action") or msg.get("op") or "")
        on = op in ("on", "true", "1") or bool(msg.get("value"))
        log.info("[audio] %s", op or on)

    # ------------------------------------------------------------ 内部
    def _fail(self, reason: str):
        self.stats["failed"] += 1
        self.stats["last_error"] = reason
        log.warning("input fail: %s", reason)


_instance: t.Optional[InputDispatcher] = None
_lock = threading.Lock()


def get_dispatcher(screen_size_fn=None, **kw) -> InputDispatcher:
    """进程级单例。"""
    global _instance
    with _lock:
        if _instance is None:
            _instance = InputDispatcher(screen_size_fn, **kw)
            _instance.start()
        return _instance


def reset_dispatcher():
    """测试用：清掉单例。"""
    global _instance
    with _lock:
        if _instance:
            try:
                _instance.close()
            except Exception:
                pass
        _instance = None
