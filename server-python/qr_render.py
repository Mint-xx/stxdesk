# -*- coding: utf-8 -*-
"""二维码渲染（PNG / Qt 两用）。

不依赖 qrcode 的 PIL image 工厂，自己控制配色：
深色底、白色模块、中间留一个白减号负形 —— 和主图标同一视觉语言。
"""
from __future__ import annotations

import io
import logging
import typing as t

log = logging.getLogger("qrcode_svg")

# 二维码本体配色（深色卡片底 + 纯白模块，扫码成功率高）
FG = (255, 255, 255)
BG = (14, 17, 22)


def render_png(data: str, size: int = 320, border: int = 2) -> bytes:
    """返回 PNG 字节。UI 直接 QPixmap.loadFromData。"""
    try:
        import qrcode
    except ImportError:
        log.warning("qrcode not installed")
        return b""

    from PIL import Image

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=border,
    )
    qr.add_data(data)
    qr.make(fit=True)

    m = qr.get_matrix()          # list[list[bool]]
    n = len(m)
    # 每个模块至少 1px；size 是最终边长
    scale = max(1, size // (n + border * 2))
    dim = (n + border * 2) * scale

    img = Image.new("RGB", (dim, dim), BG)
    px = img.load()
    for y in range(n):
        row = m[y]
        for x in range(n):
            if not row[x]:
                continue
            x0 = (x + border) * scale
            y0 = (y + border) * scale
            for dy in range(scale):
                for dx in range(scale):
                    px[x0 + dx, y0 + dy] = FG

    if dim != size:
        img = img.resize((size, size), Image.NEAREST)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_qpixmap(data: str, size: int = 320):
    """直接出 QPixmap（UI 里用）。Qt 不可用时返回 None。"""
    try:
        from PyQt5.QtGui import QPixmap
    except ImportError:
        return None
    raw = render_png(data, size)
    if not raw:
        return None
    pm = QPixmap()
    pm.loadFromData(raw, "PNG")
    return pm


def ascii_qr(data: str) -> str:
    """终端里打印二维码，无 GUI 环境下也能扫。"""
    try:
        import qrcode
    except ImportError:
        return "(qrcode 未安装)"
    qr = qrcode.QRCode(border=1)
    qr.add_data(data)
    qr.make(fit=True)
    m = qr.get_matrix()
    lines = []
    for row in m:
        lines.append("".join("██" if c else "  " for c in row))
    return "\n".join(lines)
