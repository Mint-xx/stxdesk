# -*- coding: utf-8 -*-
"""多显示器枚举与切换。

为什么单独一个文件
------------------
mss 的 `monitors[0]` 是所有屏幕拼起来的大画布，`monitors[1..n]` 才是
各台单独显示器。远控需要的是"选一台推流"，不是推整块桌面 —— 后者在
双屏 4K 下会变成 7680×2160，编码器直接跪。

坐标换算陷阱
------------
每台显示器有自己的 `left/top` 偏移（第二台可能是 left=1920）。
mss 抓单屏返回的画面坐标是**从 0 开始的**，而 `input_engine` 用
`SetCursorPos` 走的是**虚拟桌面绝对坐标**。所以注入前必须加上偏移，
否则在第二屏上点哪都点到第一屏去。

枚举方式
--------
用 `EnumDisplayMonitors`（Win32）拿真实物理布局，带主屏标记和
每屏 DPI 缩放。比 `mss.monitors` 更准：mss 在缩放 125% 时给的尺寸
是逻辑像素，而 EnumDisplayMonitors 给的是物理像素。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import typing as t

log = logging.getLogger("capture.displays")

_user32 = ctypes.windll.user32
_shcore = None
try:
    _shcore = ctypes.windll.shcore
except Exception:
    pass


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG),
                ("right", wt.LONG), ("bottom", wt.LONG)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wt.DWORD),
        ("szDevice", wt.WCHAR * 32),
    ]


MONITORINFOF_PRIMARY = 0x00000001
MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(RECT), wt.LPARAM)


def _per_monitor_dpi(hmonitor) -> float:
    """读取该显示器的缩放比例（1.0 = 96dpi）。"""
    if _shcore is None:
        return 1.0
    try:
        dpi_x = ctypes.c_uint(96)
        dpi_y = ctypes.c_uint(96)
        # MDT_EFFECTIVE_DPI = 0
        hr = _shcore.GetDpiForMonitor(hmonitor, 0,
                                      ctypes.byref(dpi_x),
                                      ctypes.byref(dpi_y))
        if hr == 0 and dpi_x.value:
            return round(dpi_x.value / 96.0, 3)
    except Exception:
        pass
    return 1.0


def list_monitors() -> t.List[dict]:
    """返回所有显示器，按「主屏在前、其余按 x 坐标」排序。"""
    found: t.List[dict] = []

    def _cb(hmon, hdc, lprect, lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if not _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return True
        r = info.rcMonitor
        w = int(r.right - r.left)
        h = int(r.bottom - r.top)
        if w <= 0 or h <= 0:
            return True
        found.append({
            "index": 0,                                  # 排完序再赋值
            "handle": int(hmon),
            "device": info.szDevice.strip("\x00"),
            "left": int(r.left),
            "top": int(r.top),
            "width": w,
            "height": h,
            "primary": bool(info.dwFlags & MONITORINFOF_PRIMARY),
            "scale": _per_monitor_dpi(hmon),
        })
        return True

    try:
        _user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), 0)
    except Exception as e:
        log.warning("EnumDisplayMonitors failed: %s", e)

    if not found:
        # 兜底：用 mss
        try:
            import mss
            with mss.mss() as s:
                for i, m in enumerate(s.monitors[1:], start=1):
                    found.append({
                        "index": i, "handle": 0, "device": "\\\\.\\DISPLAY%d" % i,
                        "left": m["left"], "top": m["top"],
                        "width": m["width"], "height": m["height"],
                        "primary": i == 1, "scale": 1.0,
                    })
        except Exception:
            pass

    # 主屏优先，其余按 left 排序（和 Windows 显示设置里的顺序一致）
    found.sort(key=lambda d: (not d["primary"], d["left"], d["top"]))
    for i, d in enumerate(found):
        d["index"] = i
    return found


def virtual_desktop_size() -> t.Tuple[int, int]:
    """整个虚拟桌面的宽高（含所有屏幕）。"""
    try:
        return (int(_user32.GetSystemMetrics(78)),   # SM_CXVIRTUALSCREEN
                int(_user32.GetSystemMetrics(79)))   # SM_CYVIRTUALSCREEN
    except Exception:
        return (1920, 1080)


def virtual_origin() -> t.Tuple[int, int]:
    """虚拟桌面左上角坐标（可能是负数，副屏在主屏左边时）。"""
    try:
        return (int(_user32.GetSystemMetrics(76)),   # SM_XVIRTUALSCREEN
                int(_user32.GetSystemMetrics(77)))   # SM_YVIRTUALSCREEN
    except Exception:
        return (0, 0)


def find(index: int = 0) -> dict:
    """按 index 取一台显示器，越界则回退主屏。"""
    mons = list_monitors()
    if not mons:
        return {"index": 0, "handle": 0, "device": "", "left": 0, "top": 0,
                "width": 1920, "height": 1080, "primary": True, "scale": 1.0}
    for m in mons:
        if m["index"] == int(index):
            return m
    return mons[0]


def to_virtual_abs(m: dict, x_ratio: float, y_ratio: float) -> t.Tuple[int, int]:
    """把「某台显示器内的 0~1 相对坐标」换算成「虚拟桌面绝对像素」。

    这一步是双屏远控不跑偏的关键：
        注入点 = 显示器偏移 + 相对坐标 × 显示器尺寸
    """
    x = x_ratio * max(1, m["width"] - 1)
    y = y_ratio * max(1, m["height"] - 1)
    return int(m["left"] + x), int(m["top"] + y)


def monitor_for_point(px: int, py: int) -> dict:
    """给定虚拟桌面绝对坐标，返回它落在哪台显示器上。"""
    for m in list_monitors():
        if (m["left"] <= px < m["left"] + m["width"] and
                m["top"] <= py < m["top"] + m["height"]):
            return m
    return find(0)


def summary() -> dict:
    mons = list_monitors()
    vw, vh = virtual_desktop_size()
    return {
        "count": len(mons),
        "monitors": mons,
        "virtual": {"w": vw, "h": vh},
    }
