# -*- coding: utf-8 -*-
"""layout.json 管理：控制端浮层遥控器的唯一数据源。

查找顺序
--------
1. `DATA_DIR/assets/layout.json`  —— 用户可改（打包后也存在这里）
2. `RESOURCE_DIR/assets/layout.json` —— 打包进 exe 的默认布局
3. 都没有 → 写一份默认的到 DATA_DIR

这样打补丁升级时不会覆盖用户定制的面板。
"""
from __future__ import annotations

import json
import logging
import shutil
import time
import typing as t

from config import ASSET_DIR, DATA_ASSET_DIR, LAYOUT_PATH

log = logging.getLogger("layout")


def _pick_layout_path():
    """返回实际使用的布局文件路径（必要时从资源目录拷一份到数据目录）。"""
    user = DATA_ASSET_DIR / "layout.json"
    if user.exists():
        return user
    packaged = ASSET_DIR / "layout.json"
    if packaged.exists() and packaged.resolve() != user.resolve():
        try:
            DATA_ASSET_DIR.mkdir(parents=True, exist_ok=True)
            shutil.copy2(packaged, user)
            log.info("layout seeded from packaged default -> %s", user)
            return user
        except Exception as e:
            log.warning("seed layout failed (%s), using packaged copy", e)
            return packaged
    return user


_DEFAULT: dict = {
    "version": 1,
    "name": "default",
    "screen": {"w": 1920, "h": 1080},
    # 坐标模式：ratio = 0~1 相对坐标（跨分辨率安全）；px = 物理像素
    "coord": "ratio",
    "panel": {
        "anchor": "bottom",         # bottom / top / left / right / float
        "widthPct": 100,
        "heightPct": 26,
        "opacity": 0.92,
        "radiusDp": 20,
        "collapsible": True,
        "dragHandle": True,
    },
    # 网格：3 列 × N 行，每格一个按钮
    "grid": {"columns": 3, "rowHeightPct": 25, "gapDp": 8},
    "buttons": [
        {"id": "win_d", "label": "显桌面", "icon": "desktop",
         "type": "combo", "keys": ["win", "d"], "color": "#2A3140"},
        {"id": "up", "label": "↑", "icon": "arrow_up",
         "type": "key", "key": "up", "color": "#2A3140"},
        {"id": "left", "label": "←", "icon": "arrow_left",
         "type": "key", "key": "left", "color": "#2A3140"},
        {"id": "right", "label": "→", "icon": "arrow_right",
         "type": "key", "key": "right", "color": "#2A3140"},
        {"id": "down", "label": "↓", "icon": "arrow_down",
         "type": "key", "key": "down", "color": "#2A3140"},
        {"id": "enter", "label": "回车", "icon": "enter",
         "type": "key", "key": "enter", "color": "#2A3140"},
        {"id": "esc", "label": "Esc", "icon": "esc",
         "type": "key", "key": "esc", "color": "#2A3140"},
        {"id": "alt_tab", "label": "切窗口", "icon": "switch",
         "type": "combo", "keys": ["alt", "tab"], "color": "#2A3140"},
        {"id": "kb", "label": "键盘", "icon": "keyboard",
         "type": "action", "action": "show_keyboard", "color": "#1F6FEB"},
    ],
}

_lock_rev = 0


def _normalize(data: dict) -> dict:
    """补全缺失字段，避免控制端因为少一个键就崩。"""
    out = json.loads(json.dumps(_DEFAULT))    # 深拷贝默认值
    if isinstance(data, dict):
        for k, v in data.items():
            if k == "buttons" and isinstance(v, list):
                out["buttons"] = _normalize_buttons(v)
            elif k in ("panel", "grid", "screen") and isinstance(v, dict):
                out[k].update(v)
            else:
                out[k] = v
    if not out.get("buttons"):
        out["buttons"] = _DEFAULT["buttons"]
    return out


def _normalize_buttons(items: list) -> list:
    ok = []
    for i, b in enumerate(items):
        if not isinstance(b, dict):
            continue
        nb = {
            "id": str(b.get("id") or "btn_%d" % i),
            "label": str(b.get("label") or ""),
            "icon": str(b.get("icon") or ""),
            "type": str(b.get("type") or "key"),   # key / combo / text / mouse / action
            "color": str(b.get("color") or "#2A3140"),
        }
        if b.get("key"):
            nb["key"] = str(b["key"])
        if b.get("keys"):
            nb["keys"] = [str(x) for x in b["keys"]]
        if b.get("text"):
            nb["text"] = str(b["text"])
        if b.get("action"):
            nb["action"] = str(b["action"])
        # 覆盖网格位置（-1 表示按数组顺序自动排）
        nb["row"] = int(b.get("row", -1))
        nb["col"] = int(b.get("col", -1))
        nb["spanX"] = int(b.get("spanX", 1))
        nb["spanY"] = int(b.get("spanY", 1))
        nb["wDp"] = int(b.get("wDp", 0))
        nb["hDp"] = int(b.get("hDp", 0))
        ok.append(nb)
    return ok


def load_layout(force: bool = False) -> t.Tuple[dict, int]:
    """返回 (layout, rev)。文件不存在时自动写一份默认的。"""
    global _lock_rev
    path = _pick_layout_path()
    if not path.exists():
        try:
            DATA_ASSET_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(_DEFAULT, ensure_ascii=False,
                                       indent=2), encoding="utf-8")
        except Exception as e:
            log.warning("write default layout failed: %s", e)
            return _normalize(_DEFAULT), int(time.time())
        _lock_rev = int(time.time())
        return _normalize(_DEFAULT), _lock_rev
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        log.warning("layout.json broken (%s), fallback to default", e)
        return _normalize({}), _lock_rev
    data = _normalize(raw)
    rev = int(path.stat().st_mtime)
    _lock_rev = rev
    return data, rev


def reload_layout() -> t.Tuple[dict, int]:
    log.info("layout reload requested")
    return load_layout(force=True)


async def broadcast_layout():
    """推给在线控制端。由 signaling.server 触发。"""
    from signaling.room import MGR
    from signaling import protocol as P
    data, rev = reload_layout()
    for room in MGR.rooms.values():
        if room.controller and not room.controller.closed:
            await room.controller.send({"type": P.T_LAYOUT, "data": data,
                                        "rev": rev})


def write_layout(data: dict) -> int:
    path = _pick_layout_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(_normalize(data), ensure_ascii=False,
                                    indent=2), encoding="utf-8")
    except Exception as e:
        log.warning("write layout failed: %s", e)
    return load_layout()[1]


def layout_path() -> str:
    """当前实际使用的路径（UI/调试显示用）。"""
    return str(_pick_layout_path())
