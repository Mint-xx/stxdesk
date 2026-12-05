# -*- coding: utf-8 -*-
"""图标生成：纯黑底 + 居中白色加粗减号 + 淡白发光。

同时产出三套：
    assets/icon.ico          多尺寸 ICO（PyInstaller / Windows 托盘）
    assets/icon.png          256×256 PNG（下载页、托盘备用）
    assets/tray_16.png 等    托盘用的小尺寸，避免缩放糊掉

APK 侧不直接吃 PNG：`client-android/app/src/main/res/drawable/ic_logo.xml`
是等价的 VectorDrawable（矢量，任意密度都清晰）。本脚本另外会生成
`mipmap-*/ic_launcher.png`，给不支持矢量自适应的老系统兜底。

用法：
    python scripts/make_icons.py
"""
from __future__ import annotations

import math
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
ASSETS = BASE / "assets"
ASSETS.mkdir(parents=True, exist_ok=True)

# ---- 视觉常量（改这里就能调风格）
BG = (0, 0, 0, 255)             # 纯黑，完全不透明
BAR = (255, 255, 255, 255)      # 纯白
BAR_W_RATIO = 0.50              # 减号宽度占画布比例
BAR_H_RATIO = 0.095             # 减号厚度
GLOW_RATIO = 0.055              # 发光扩散半径（相对画布）
GLOW_ALPHA_NEAR = 150           # 近场光晕不透明度
GLOW_ALPHA_FAR = 60             # 远场光晕不透明度


def _draw(size: int, glow: bool = True, radius_corner: int = 0):
    """画一张 RGBA 图标。radius_corner > 0 时裁圆角（Windows/Android 都用）。"""
    from PIL import Image, ImageDraw, ImageFilter

    # 4× 超采样再缩，边缘才不锯齿
    ss = 4
    s = size * ss
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # ---- 底：纯黑（圆角矩形或正方）
    if radius_corner > 0:
        r = int(radius_corner * ss)
        d.rounded_rectangle([0, 0, s - 1, s - 1], radius=r, fill=BG)
    else:
        d.rectangle([0, 0, s - 1, s - 1], fill=BG)

    bw = int(s * BAR_W_RATIO)
    bh = max(2 * ss, int(s * BAR_H_RATIO))
    x0 = (s - bw) // 2
    y0 = (s - bh) // 2
    box = [x0, y0, x0 + bw, y0 + bh]

    # ---- 发光：把减号画在单独图层，高斯模糊后叠加两次
    if glow:
        # 近场光晕（紧贴边缘，亮）
        near_layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        ImageDraw.Draw(near_layer).rectangle(
            box, fill=(255, 255, 255, GLOW_ALPHA_NEAR))
        near = near_layer.filter(
            ImageFilter.GaussianBlur(max(1.0, s * GLOW_RATIO * 0.5)))

        # 远场光晕（大范围扩散，很淡）
        far_layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        ImageDraw.Draw(far_layer).rectangle(
            box, fill=(255, 255, 255, GLOW_ALPHA_FAR))
        far = far_layer.filter(
            ImageFilter.GaussianBlur(max(2.0, s * GLOW_RATIO * 2.2)))

        img = Image.alpha_composite(img, far)
        img = Image.alpha_composite(img, near)

    # ---- 减号本体：先一层柔边过渡，再压实心
    soft = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(soft).rectangle(box, fill=BAR)
    soft = soft.filter(ImageFilter.GaussianBlur(max(1, int(ss * 0.8))))
    img = Image.alpha_composite(img, soft)

    d2 = ImageDraw.Draw(img)
    inset = max(0, ss // 2)
    d2.rounded_rectangle(
        [box[0] + inset, box[1] + inset, box[2] - inset, box[3] - inset],
        radius=max(1, bh // 4), fill=BAR,
    )

    return img.resize((size, size), Image.LANCZOS)


def build_ico():
    from PIL import Image
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    frames = []
    for s in sizes:
        # 小于 32px 时不加发光：那么小的尺寸光晕只会糊成一团灰
        frames.append(_draw(s, glow=s >= 32, radius_corner=0))

    ico_path = ASSETS / "icon.ico"
    # 保存时把 256 放最后（Windows 资源管理器按最大尺寸取预览）
    frames[-1].save(
        ico_path,
        format="ICO",
        sizes=[(s, s) for s in sizes],
        append_images=frames[:-1],
    )
    print("ico  ->", ico_path, os.path.getsize(ico_path), "bytes")

    # 主 PNG（512，下载页/关于窗口用）
    big = _draw(512, glow=True, radius_corner=0)
    png_path = ASSETS / "icon.png"
    big.save(png_path)
    print("png  ->", png_path, os.path.getsize(png_path), "bytes")

    # 应用图标（圆角，给安装器 / 桌面快捷方式）
    app = _draw(256, glow=True, radius_corner=48)
    app_path = ASSETS / "app.png"
    app.save(app_path)
    print("app  ->", app_path, os.path.getsize(app_path), "bytes")

    return ico_path, png_path


def build_tray():
    """托盘用小尺寸。Windows 托盘实际是 16/20/24px，用 32 画再缩最清晰。"""
    for px in (16, 20, 24, 32, 48, 64):
        # 托盘图标不能有圆角也不能太小留白，减号要更粗一点才认得出
        img = _draw(px, glow=px >= 24, radius_corner=0)
        p = ASSETS / ("tray_%d.png" % px)
        img.save(p)
    print("tray -> 6 sizes")


def build_android_mipmaps():
    """给 Android 生成传统 mipmap PNG（矢量自适应图标之外的兜底）。"""
    root = (BASE.parent / "client-android" / "app" / "src" / "main" / "res")
    if not root.exists():
        print("android res dir not found, skip mipmaps")
        return
    # mdpi 48 / hdpi 72 / xhdpi 96 / xxhdpi 144 / xxxhdpi 192
    buckets = {
        "mipmap-mdpi": 48, "mipmap-hdpi": 72, "mipmap-xhdpi": 96,
        "mipmap-xxhdpi": 144, "mipmap-xxxhdpi": 192,
    }
    for folder, px in buckets.items():
        d = root / folder
        d.mkdir(parents=True, exist_ok=True)
        # 圆角比例按 Android 自适应图标的 1/4 视觉
        _draw(px, glow=px >= 72, radius_corner=int(px * 0.18)).save(
            d / "ic_launcher.png")
        # 圆形图标：给 launcher 圆的设备
        circ = _draw(px, glow=px >= 72, radius_corner=px // 2)
        circ.save(d / "ic_launcher_round.png")
    print("android mipmaps -> %d buckets" % len(buckets))

    # 前景层（自适应图标用，108dp 画布，中间 72dp 是安全区）
    drawable = root / "drawable"
    drawable.mkdir(parents=True, exist_ok=True)
    fg = _draw(432, glow=True, radius_corner=0)
    fg.save(drawable / "ic_launcher_foreground.png")
    print("android foreground -> drawable/")


def main():
    try:
        import PIL  # noqa: F401
    except ImportError:
        print("需要 Pillow：pip install Pillow")
        return 1
    build_ico()
    build_tray()
    build_android_mipmaps()
    print("\nicon generation done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
