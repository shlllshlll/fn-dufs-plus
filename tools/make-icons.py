#!/usr/bin/env python3
"""生成应用图标：ICON.PNG(64) / ICON_256.PNG(256) 以及入口图标。

设计：蓝紫渐变圆角方块 + 白色文件夹 + 向上箭头（文件服务 / 可上传 / 可访问）。
做法是先用遮罩"挖"出文件夹轮廓和箭头，再让底色透出来，
比直接在白色上画色块更干净，降采样到 64px 也不会有锯齿边。
"""
from PIL import Image, ImageDraw

S = 1024
BG_TOP = (59, 130, 246)     # blue-500
BG_BOTTOM = (26, 58, 160)   # blue-800


def gradient(size):
    img = Image.new("RGB", (size, size), BG_TOP)
    d = ImageDraw.Draw(img)
    for y in range(size):
        t = y / (size - 1)
        d.line([(0, y), (size, y)],
               fill=tuple(int(BG_TOP[i] + (BG_BOTTOM[i] - BG_TOP[i]) * t) for i in range(3)))
    return img


def build():
    base = gradient(S).convert("RGBA")

    # 圆角遮罩，桌面图标本身是圆角矩形，这里收一下边
    shape = Image.new("L", (S, S), 0)
    ImageDraw.Draw(shape).rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 0.22), fill=255)
    base.putalpha(shape)

    # 文件夹 + 箭头都画在一张遮罩上：255 = 白色部分
    ink = Image.new("L", (S, S), 0)
    d = ImageDraw.Draw(ink)

    # 文件夹主体
    d.rounded_rectangle([S * 0.16, S * 0.32, S * 0.84, S * 0.82],
                        radius=int(S * 0.075), fill=255)
    # 右上角挖掉，留出文件夹"耳朵"的斜边
    d.polygon([(S * 0.50, S * 0.32), (S * 0.86, S * 0.32),
               (S * 0.86, S * 0.405), (S * 0.545, S * 0.405)], fill=0)

    # 向上箭头（挖空，露出渐变底色）
    cx = S * 0.5
    d.polygon([(cx, S * 0.535), (cx - S * 0.11, S * 0.648), (cx + S * 0.11, S * 0.648)], fill=0)
    d.rounded_rectangle([cx - S * 0.035, S * 0.635, cx + S * 0.035, S * 0.755],
                        radius=int(S * 0.017), fill=0)

    white = Image.new("RGBA", (S, S), (255, 255, 255, 255))
    out = Image.composite(white, base, ink)
    out.putalpha(shape)
    return out


def main():
    img = build()
    img.save("/tmp/dufsplus-icon-1024.png")

    targets = {
        "package/ICON.PNG": 64,
        "package/ICON_256.PNG": 256,
        "package/app/ui/images/icon_64.png": 64,
        "package/app/ui/images/icon_256.png": 256,
    }
    for path, size in targets.items():
        img.resize((size, size), Image.LANCZOS).save(path, format="PNG", optimize=True)
        print(f"wrote {path} ({size}x{size})")


if __name__ == "__main__":
    main()
