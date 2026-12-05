# -*- coding: utf-8 -*-
"""DataChannel 统一 JSON 协议（Python 权威定义，Kotlin 端逐字镜像）。

== 为什么单独一个文件 ==
控制端和被控端各自有一份常量表，一旦漂移就是"点了没反应、日志无报错"。
所以这里的字符串是唯一真相，`client-android/.../DcProtocol.kt` 必须与此
逐字一致，改动时两边同时改。

== 报文形态 ==
    {"type":"mouse","action":"move","x":0.5,"y":0.25}

* `type`   消息大类（mouse / key / setting / action / clipboard / file ...）
* `action` 具体动作（move / click / press / switch_monitor ...）
* 其余字段随 type 变化

历史兼容
--------
第一阶段早期版本用的是 `{"t":"mouse","act":"move"}` 这种短键。
`normalize()` 会把短键折叠成规范键，所以老控制端仍然能用 —— 但新代码
一律只发规范键。
"""
from __future__ import annotations

import json
import typing as t

# ---------------------------------------------------------------- type
T_MOUSE = "mouse"
T_KEY = "key"
T_SCROLL = "scroll"
T_TEXT = "text"
T_SETTING = "setting"
T_ACTION = "action"
T_CLIPBOARD = "clipboard"
T_FILE = "file"
T_AUDIO = "audio"
T_PERF = "perf"
T_PING = "ping"
T_PONG = "pong"
T_TERMINAL = "terminal"
T_TALK = "talk"

# ---------------------------------------------------------------- mouse.action
A_MOVE = "move"
A_CLICK = "click"
A_DBLCLICK = "dblclick"
A_DOWN = "down"
A_UP = "up"
A_SCROLL = "scroll"

# ---------------------------------------------------------------- key.action
A_PRESS = "press"
A_KEY_DOWN = "down"
A_KEY_UP = "up"
A_COMBO = "combo"
A_TYPE = "type"          # 整段文字

# ---------------------------------------------------------------- action.value
ACT_SWITCH_MONITOR = "switch_monitor"
ACT_BLACK_SCREEN = "black_screen"
ACT_BLACK_SCREEN_OFF = "black_screen_off"
ACT_LOCK_INPUT = "lock_input"
ACT_UNLOCK_INPUT = "unlock_input"
ACT_SHUTDOWN = "shutdown"
ACT_REBOOT = "reboot"
ACT_SLEEP = "sleep"
ACT_HIBERNATE = "hibernate"
ACT_LOGOFF = "logoff"
ACT_LOCK = "lock"
ACT_WOL = "wol"
ACT_LIST_MONITORS = "list_monitors"
ACT_LIST_DIR = "list_dir"
ACT_STATS = "stats"
ACT_FULLSCREEN_TOGGLE = "fullscreen"
ACT_CTRL_ALT_DEL = "ctrl_alt_del"
ACT_TASKMGR = "taskmgr"
ACT_SHOW_DESKTOP = "show_desktop"

# ---------------------------------------------------------------- setting.key
S_MOUSE_MODE = "mouse_mode"        # absolute / relative
S_VIDEO_PREF = "video_pref"        # fps / quality / balance
S_FPS = "fps"
S_MAX_WIDTH = "max_width"
S_BITRATE = "bitrate"
S_AUDIO = "audio"                  # on / off
S_MIC = "mic"                      # on / off
S_CLIPBOARD = "clipboard_sync"     # on / off
S_ORIENTATION = "orientation"      # lock_landscape / auto
# 局域网无损模式：P2P 直连时拉高码率到 30Mbps+，追求画质而非带宽节省
S_LAN_LOSSLESS = "lan_lossless"    # on / off
# 鼠标灵敏度（相对模式下，1.0 = 1:1）
S_MOUSE_SENSITIVITY = "mouse_sensitivity"   # 0.3 ~ 3.0

# ---------------------------------------------------------------- 坐标模式
COORD_RATIO = "ratio"              # 0~1 相对坐标（默认，跨分辨率安全）
COORD_ABS = "absolute"             # 物理像素
COORD_REL = "relative"             # 相对位移（delta），游戏/精细操作用

# ---------------------------------------------------------------- 文件
F_LIST = "list"                    # 请求目录列表
F_LIST_RESULT = "list_result"
F_GET = "get"                      # 下载请求
F_PUT_BEGIN = "put_begin"
F_PUT_CHUNK = "put_chunk"
F_PUT_END = "put_end"
F_PROGRESS = "progress"
F_ERROR = "error"

# ---------------------------------------------------------------- 二进制帧
# 高频鼠标移动走二进制而不是 JSON（参考 rdp-local）。
#
# JSON 版单条：
#   {"type":"mouse","action":"move","x":0.4832,"y":0.2207,
#    "button":"left","coord":"ratio"}
#   ≈ 96 字节
#
# 二进制版：
#   <BBhh> = 1 + 1 + 2 + 2 = 6 字节（ratio 时用 int16 表示 0~10000）
#
# 16 倍差距。60Hz 触摸下，每秒省 ~5.4KB —— 单看不多，但
# DataChannel 的 SCTP 帧头 + DTLS 开销是固定成本，包越小相对开销越大。
# 更重要的是：小包不会把 SCTP 发送队列撑满，鼠标跟手感明显更好。
#
# 帧格式
# ------
#   byte 0      : MAGIC_MOUSE = 0x02
#   byte 1      : flags  bit0-2 = button(left/right/middle)
#                        bit3   = down
#                        bit4   = up
#                        bit5   = move
#                        bit6   = absolute(0=ratio 0~10000, 1=px)
#   int16 LE    : x
#   int16 LE    : y
#
# 为什么用 int16 而不是 float64
#   10000 分辨率的相对坐标已经是万分位精度，1080p 下等价 0.19px，
#   远超人类触摸精度。int16 省一半字节。
MAGIC_MOUSE = 0x02
BF_MOVE = 0x20
BF_DOWN = 0x08
BF_UP = 0x10
BF_ABSOLUTE = 0x40
BF_BUTTON_MASK = 0x07

BTN_LEFT = 0
BTN_RIGHT = 1
BTN_MIDDLE = 2

BIN_MOUSE_FMT = "<BBhh"      # magic, flags, x, y
BIN_MOUSE_SIZE = 6
RATIO_SCALE = 10000


def encode_mouse_bin(x_ratio: float, y_ratio: float,
                     action: str = A_MOVE, button: str = "left",
                     absolute: bool = False) -> bytes:
    """把鼠标事件编码成 6 字节二进制帧。

    ratio 模式下 x/y 是 0~1，内部乘 10000 取整（int16 上限 32767，
    10000 留足余量）；absolute 模式下直接是像素值。
    """
    import struct

    btn = {"left": BTN_LEFT, "right": BTN_RIGHT,
           "middle": BTN_MIDDLE}.get(button, BTN_LEFT)

    flags = btn & BF_BUTTON_MASK
    a = (action or A_MOVE).lower()
    if a in (A_MOVE, "move"):
        flags |= BF_MOVE
    elif a in (A_DOWN, "down"):
        flags |= BF_DOWN
    elif a in (A_UP, "up"):
        flags |= BF_UP
    elif a in (A_CLICK, "click", A_DBLCLICK, "dblclick"):
        # 二进制帧表达不了 click（需要 down+up 两帧），
        # 由接收端展开成一次完整点击
        flags |= BF_DOWN | BF_UP
    if absolute:
        flags |= BF_ABSOLUTE

    if absolute:
        xi = int(round(max(-32768, min(32767, float(x_ratio)))))
        yi = int(round(max(-32768, min(32767, float(y_ratio)))))
    else:
        xi = int(round(max(0.0, min(1.0, float(x_ratio))) * RATIO_SCALE))
        yi = int(round(max(0.0, min(1.0, float(y_ratio))) * RATIO_SCALE))

    return struct.pack(BIN_MOUSE_FMT, MAGIC_MOUSE, flags, xi, yi)


def decode_mouse_bin(data: bytes) -> t.Optional[dict]:
    """解二进制鼠标帧 → 规范化 dict（与 JSON 版的字段一致）。

    返回 None 表示不是合法鼠标帧。
    """
    import struct

    if not data or len(data) < BIN_MOUSE_SIZE:
        return None
    if data[0] != MAGIC_MOUSE:
        return None
    try:
        _, flags, xi, yi = struct.unpack(BIN_MOUSE_FMT, data[:BIN_MOUSE_SIZE])
    except Exception:
        return None

    absolute = bool(flags & BF_ABSOLUTE)
    if absolute:
        x, y = float(xi), float(yi)
    else:
        x = xi / float(RATIO_SCALE)
        y = yi / float(RATIO_SCALE)

    btn = {BTN_LEFT: "left", BTN_RIGHT: "right",
           BTN_MIDDLE: "middle"}.get(flags & BF_BUTTON_MASK, "left")

    has_down = bool(flags & BF_DOWN)
    has_up = bool(flags & BF_UP)
    if has_down and has_up:
        action = A_CLICK
    elif has_down:
        action = A_DOWN
    elif has_up:
        action = A_UP
    else:
        action = A_MOVE

    return {
        "type": T_MOUSE,
        "action": action,
        "x": x,
        "y": y,
        "button": btn,
        "coord": COORD_ABS if absolute else COORD_RATIO,
    }


def is_binary_frame(data: bytes) -> bool:
    """判断一个 DataChannel 二进制帧属于哪条协议。"""
    if not data:
        return False
    return data[0] in (MAGIC_MOUSE,)

# ---------------------------------------------------------------- 剪贴板
C_SET = "set"                      # 控制端 → 被控端
C_SYNC = "sync"                    # 被控端 → 控制端（本机复制触发）


class BadMessage(Exception):
    """结构不合法。调用方记一次 dropped 即可，不要抛到 DataChannel 外。"""


# ---------------------------------------------------------------- 解析
_SHORT = {
    "t": "type",
    "act": "action",
    "a": "action",
    "k": "key",
    "v": "value",
    "txt": "text",
    "btn": "button",
    "coord": "coord",
}


def normalize(msg: dict) -> dict:
    """把短键折叠成规范键，同时补默认值。"""
    if not isinstance(msg, dict):
        raise BadMessage("not an object")
    out: dict = {}
    for k, v in msg.items():
        out[_SHORT.get(k, k)] = v

    # 老的 scroll 类型折叠成 mouse + scroll
    if out.get("type") == T_SCROLL:
        out["type"] = T_MOUSE
        out.setdefault("action", A_SCROLL)

    # mouse 的 act 缺省是 click（老控制端只发坐标）
    if out.get("type") == T_MOUSE and not out.get("action"):
        out["action"] = A_CLICK

    if out.get("type") == T_KEY and not out.get("action"):
        out["action"] = A_PRESS

    # 老版本 text 是独立 type，新版本归到 key.action=type
    if out.get("type") == T_TEXT:
        out["type"] = T_KEY
        out["action"] = A_TYPE

    return out


def loads(raw: t.Union[str, bytes]) -> dict:
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        obj = json.loads(text)
    except Exception as e:
        raise BadMessage("invalid json: %s" % e)
    return normalize(obj)


def dumps(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- 构造助手
def mouse(x: float, y: float, action: str = A_MOVE,
          button: str = "left", coord: str = COORD_RATIO) -> dict:
    return {"type": T_MOUSE, "action": action, "x": x, "y": y,
            "button": button, "coord": coord}


def scroll(x: float, y: float, dy: int) -> dict:
    return {"type": T_MOUSE, "action": A_SCROLL, "x": x, "y": y, "dy": dy}


def key(name: str, action: str = A_PRESS) -> dict:
    return {"type": T_KEY, "action": action, "key": name}


def combo(keys: t.Sequence[str]) -> dict:
    return {"type": T_KEY, "action": A_COMBO, "keys": list(keys)}


def text(value: str) -> dict:
    return {"type": T_KEY, "action": A_TYPE, "text": value}


def setting(key_name: str, value) -> dict:
    return {"type": T_SETTING, "key": key_name, "value": value}


def action(value: str, **kw) -> dict:
    out = {"type": T_ACTION, "value": value}
    out.update(kw)
    return out


def clipboard(value: str, action_: str = C_SET) -> dict:
    return {"type": T_CLIPBOARD, "action": action_, "text": value}


def file_op(op: str, **kw) -> dict:
    out = {"type": T_FILE, "op": op}
    out.update(kw)
    return out


# ---------------------------------------------------------------- 按住说话
# 对讲：APK 按住麦克风按钮 → 实时把 PCM 通过音频轨发到 EXE。
#
# 控制帧（走 input 通道，告诉被控端开始/停止播放）
T_TALK = "talk"
A_TALK_START = "start"
A_TALK_STOP = "stop"


def talk(action: str) -> dict:
    """按住说话的控制帧。

    音频本身走 WebRTC 音频轨（不是 DataChannel —— 那会抢视频带宽）。
    这里只传"开始/停止"两个瞬间事件，让被控端知道该不该开扬声器。
    """
    return {"type": T_TALK, "action": action}


# ---------------------------------------------------------------- 局域网无损
# 局域网无损模式的参数（P2P 直连时用）
LAN_LOSSLESS_PROFILE = {
    "fps": 60,
    "maxWidth": 0,          # 0 = 原始分辨率，不降采样
    "bitrateKbps": 32000,   # 32 Mbps
}


# ---------------------------------------------------------------- 摄像机/画质映射
# 画质偏好 → (fps, maxWidth, bitrateKbps)
VIDEO_PREFS = {
    "fps": (60, 1600, 6000),        # 帧率优先：降分辨率保帧率
    "quality": (30, 2560, 12000),   # 画质优先：保清晰
    "balance": (40, 1920, 8000),    # 平衡
}

SETTING_KEYS = {S_MOUSE_MODE, S_VIDEO_PREF, S_FPS, S_MAX_WIDTH, S_BITRATE,
                S_AUDIO, S_MIC, S_CLIPBOARD, S_ORIENTATION}

ACTION_VALUES = {
    ACT_SWITCH_MONITOR, ACT_BLACK_SCREEN, ACT_BLACK_SCREEN_OFF,
    ACT_LOCK_INPUT, ACT_UNLOCK_INPUT, ACT_SHUTDOWN, ACT_REBOOT, ACT_SLEEP,
    ACT_HIBERNATE, ACT_LOGOFF, ACT_LOCK, ACT_WOL, ACT_LIST_MONITORS,
    ACT_LIST_DIR, ACT_STATS, ACT_FULLSCREEN_TOGGLE, ACT_CTRL_ALT_DEL,
    ACT_TASKMGR, ACT_SHOW_DESKTOP,
}
