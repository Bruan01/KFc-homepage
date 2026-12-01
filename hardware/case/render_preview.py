#!/usr/bin/env python3
"""生成外壳预览图（需要 Pillow）。

STL 三角片直接光栅化对密集 CSG 网格的深度排序不可靠，
这里改为按 build_case.py 的同一组参数画工程示意图，结构更清楚。

用法：.venv/bin/python render_preview.py
输出：preview.png
"""

import os

from PIL import Image, ImageDraw, ImageFont

import build_case as bc

HERE = os.path.dirname(os.path.abspath(__file__))

FONT_SM = None
FONT_LG = None
FONT_TINY = None


def load_fonts():
    global FONT_SM, FONT_LG, FONT_TINY
    for path in ("/System/Library/Fonts/PingFang.ttc",
                 "/System/Library/Fonts/STHeiti Light.ttc"):
        if os.path.exists(path):
            FONT_TINY = ImageFont.truetype(path, 12)
            FONT_SM = ImageFont.truetype(path, 15)
            FONT_LG = ImageFont.truetype(path, 21)
            return
    FONT_TINY = FONT_SM = FONT_LG = ImageFont.load_default()


def draw_front(draw, ox, oy, s):
    """前面板正视。"""
    def box(x0, y0, x1, y1, fill, outline=None):
        draw.rectangle([ox + x0 * s, oy + (bc.CASE_H - y1) * s,
                        ox + x1 * s, oy + (bc.CASE_H - y0) * s],
                       fill=fill, outline=outline, width=2)

    box(0, 0, bc.CASE_W, bc.CASE_H, (196, 212, 232), (105, 125, 150))
    box(bc.WIN_X0, bc.WIN_Y0, bc.WIN_X1, bc.WIN_Y1, (250, 251, 253),
        (120, 140, 165))
    for cx, cy in bc.SCREEN_POSTS:
        r = bc.M3_HOLE_R * s
        draw.ellipse([ox + cx * s - r, oy + (bc.CASE_H - cy) * s - r,
                      ox + cx * s + r, oy + (bc.CASE_H - cy) * s + r],
                     fill=(250, 251, 253), outline=(110, 130, 155), width=2)
    # 品牌雕刻：徽章框 + K + 编号（凹雕，用深色示意）
    x, y, w, h = bc.LOGO_X, bc.LOGO_Y, bc.LOGO_W, bc.LOGO_H
    draw.rectangle([ox + x * s, oy + (bc.CASE_H - y - h) * s,
                    ox + (x + w) * s, oy + (bc.CASE_H - y) * s],
                   outline=(70, 85, 100), width=2)
    draw.text((ox + (x + w * 0.33) * s, oy + (bc.CASE_H - y - h * 0.8) * s),
              "K", fill=(55, 70, 85), font=FONT_SM)
    draw.text((ox + bc.TEXT_X * s, oy + (bc.CASE_H - bc.TEXT_TOP) * s),
              bc.SERIAL_TEXT, fill=(55, 70, 85), font=FONT_TINY)
    draw.text((ox, oy + bc.CASE_H * s + 14),
              f"前面板 {bc.CASE_W:.0f} x {bc.CASE_H:.0f} x {bc.FRONT_T:.0f} mm"
              f"（开窗 {bc.WIN_X1-bc.WIN_X0:.0f} x {bc.WIN_Y1-bc.WIN_Y0:.0f}）",
              fill=(45, 52, 60), font=FONT_SM)


def draw_section(draw, ox, oy, s):
    """侧视剖面：X=Z 深度方向，Y=高度方向，展示排针隔离。"""
    H = bc.CASE_H
    D = bc.CASE_D

    def box_z(z0, y0, z1, y1, fill, outline=None, width=1):
        draw.rectangle([ox + z0 * s, oy + (H - y1) * s,
                        ox + z1 * s, oy + (H - y0) * s],
                       fill=fill, outline=outline, width=width)

    # 外壳轮廓（侧壁剖面）
    box_z(0, 0, D, H, (250, 251, 253), (100, 112, 125), 2)

    # 前面板
    box_z(0, 0, bc.FRONT_T, H, (196, 212, 232), (105, 125, 150), 2)

    # 屏幕模块（板 58x100，居中）
    box_z(bc.FRONT_T, bc.BY0, bc.SCREEN_BACK_Z, bc.BY1,
          (150, 180, 215), (70, 100, 140), 2)
    draw.text((ox + bc.FRONT_T * s + 6, oy + (H - 90) * s),
              "屏幕带板 58x100", fill=(35, 55, 80), font=FONT_TINY)

    # 屏幕排针（向后伸 25mm，含连接母线）
    box_z(bc.SCREEN_BACK_Z, bc.SY0, bc.SCREEN_PIN_TIP, bc.SY1,
          (215, 170, 120), (150, 95, 50), 1)
    draw.text((ox + bc.SCREEN_BACK_Z * s + 4, oy + (H - 84) * s),
              "屏排针 25mm", fill=(130, 75, 30), font=FONT_TINY)

    # 隔板
    box_z(bc.PARTITION_Z0, 2, bc.PARTITION_Z1, H - 2,
          (90, 150, 130), (40, 95, 75), 2)
    draw.text((ox + bc.PARTITION_Z0 * s + 3, oy + (H - 96) * s),
              "绝缘隔板", fill=(30, 80, 60), font=FONT_TINY)

    # 开发板排针（朝屏伸 25mm）
    box_z(bc.BOARD_PIN_FRONT_Z, bc.DY0, bc.BOARD_SURFACE_Z, bc.DY1,
          (215, 170, 120), (150, 95, 50), 1)

    # 开发板 75x35（顶边贴顶壁，USB-C 座正对开口）
    box_z(bc.BOARD_SURFACE_Z, bc.DY0, bc.BOARD_BACK_Z, bc.DY1,
          (170, 200, 160), (70, 110, 60), 2)
    draw.text((ox + bc.BOARD_SURFACE_Z * s + 4, oy + (H - 60) * s),
              "ESP32-S3\n75x35", fill=(35, 75, 35), font=FONT_TINY)
    draw.text((ox + bc.BOARD_PIN_FRONT_Z * s - 2, oy + (H - 50) * s),
              "板排针 25mm", fill=(130, 75, 30), font=FONT_TINY)

    # USB-C 座背托（剖面只看得到右侧那块）
    bs = bc.USB_BACKSTOPS[1]
    box_z(bs[2], bs[1], bs[5], bs[4], (245, 190, 105), (175, 110, 40), 2)

    # USB-C 座：板顶端往 +Y 顶出，正对顶壁开口（标注放座体下方，避免裁切）
    draw.rectangle([ox + bc.USB_C_Z0 * s, oy + (H - bc.DY1) * s - 3 * s,
                    ox + bc.USB_C_Z1 * s, oy + (H - bc.DY1) * s + 3],
                   fill=(230, 120, 80), outline=(160, 70, 40), width=2)
    draw.text((ox + bc.USB_C_Z0 * s - 46, oy + (H - bc.DY1) * s + 10),
              "USB-C座外露", fill=(170, 70, 40), font=FONT_TINY)

    # 后壁
    box_z(D - bc.WALL, 0, D, H, (196, 212, 232), (105, 125, 150), 2)

    # 净空标注
    y_arrow = oy + (H - 55) * s
    draw.line([(ox + bc.SCREEN_PIN_TIP * s, y_arrow),
               (ox + bc.PARTITION_Z0 * s, y_arrow)],
              fill=(200, 60, 50), width=2)
    draw.text((ox + bc.SCREEN_PIN_TIP * s - 34, y_arrow - 18),
              f"屏侧 {bc.SCREEN_TO_PARTITION:.1f}mm",
              fill=(200, 60, 50), font=FONT_TINY)

    draw.line([(ox + bc.PARTITION_Z1 * s, y_arrow),
               (ox + bc.BOARD_PIN_FRONT_Z * s, y_arrow)],
              fill=(200, 60, 50), width=2)
    draw.text((ox + bc.PARTITION_Z1 * s + 6, y_arrow + 4),
              f"板侧 {bc.PARTITION_TO_BOARD:.1f}mm",
              fill=(200, 60, 50), font=FONT_TINY)

    draw.text((ox - 20, oy + H * s + 14),
              f"侧视剖面（深 {D:.0f}mm）— 屏幕带板 58x100 / 屏排针 25mm / "
              f"隔板 1.5mm / 板排针 25mm / ESP32-S3 75x35",
              fill=(45, 52, 60), font=FONT_SM)
    draw.text((ox - 20, oy + H * s + 36),
              f"排针尖距 {bc.PIN_TO_PIN_GAP:.1f}mm；板顶边距开口 "
              f"{bc.CASE_H-bc.WALL-bc.DY1:.1f}mm，座子外露，左右背托顶住板背面",
              fill=(45, 52, 60), font=FONT_SM)


def draw_partition(draw, ox, oy, s):
    """隔板正视（过线孔）。"""
    W = bc.CASE_W - 2 * bc.WALL
    H = bc.CASE_H - 2 * bc.WALL

    def rect(x0, y0, x1, y1, fill, outline=None):
        draw.rectangle([ox + x0 * s, oy + (H - y1) * s,
                        ox + x1 * s, oy + (H - y0) * s],
                       fill=fill, outline=outline, width=2)

    rect(0, 0, W, H, (90, 150, 130), (40, 95, 75))
    # 四角支柱让位孔（Ø7，套过 Ø6 支柱）—— 用橙色区分
    for cx, cy in bc.SCREEN_POSTS:
        x = cx - bc.WALL
        y = cy - bc.WALL
        rr = bc.PARTITION_POST_HOLE_R * s
        draw.ellipse([ox + x * s - rr, oy + (H - y) * s - rr,
                      ox + x * s + rr, oy + (H - y) * s + rr],
                     fill=(250, 251, 253), outline=(200, 100, 60), width=2)
    for cx, cy, r in bc.PARTITION_HOLES:
        x = cx - bc.WALL
        y = cy - bc.WALL
        rr = r * s
        draw.ellipse([ox + x * s - rr, oy + (H - y) * s - rr,
                      ox + x * s + rr, oy + (H - y) * s + rr],
                     fill=(250, 251, 253), outline=(40, 95, 75), width=2)
    draw.text((ox, oy + H * s + 14),
              f"绝缘隔板 {W:.0f} x {H:.0f} x {bc.PARTITION_Z1-bc.PARTITION_Z0:.1f} mm",
              fill=(45, 52, 60), font=FONT_SM)
    draw.text((ox, oy + H * s + 32),
              "橙圈=Ø7 支柱让位孔 · 绿圈=过线孔",
              fill=(95, 105, 115), font=FONT_TINY)


def draw_top(draw, ox, oy, s):
    """顶壁俯视：主 Type-C 口、按键口，说明线从顶部出（立得稳）。"""
    W, D = bc.CASE_W, bc.CASE_D

    def rect(x0, z0, x1, z1, fill, outline=None, width=2):
        draw.rectangle([ox + x0 * s, oy + z0 * s,
                        ox + x1 * s, oy + z1 * s],
                       fill=fill, outline=outline, width=width)

    rect(0, 0, W, D, (196, 212, 232), (105, 125, 150))
    # 顶部 Type-C 口（主走线口，对准板中心）
    ux0, _, uz0, ux1, _, uz1 = bc.USB_C_SLOT_TOP
    rect(ux0, uz0, ux1, uz1, (230, 120, 80), (160, 70, 40), 2)
    draw.text((ox + ux0 * s - 30, oy + uz0 * s - 18),
              f"Type-C主口 {ux1-ux0:.0f}mm", fill=(170, 70, 40), font=FONT_TINY)
    # 板侧按键口（翻转后上端）
    bx0, _, bz0, bx1, _, bz1 = bc.BOARD_BUTTON_TOP
    rect(bx0, bz0, bx1, bz1, (250, 251, 253), (120, 140, 165))
    draw.text((ox + bx0 * s - 62, oy + bz0 * s - 16),
              "BOOT/EN(上)", fill=(80, 95, 110), font=FONT_TINY)
    # 板中心参考线
    draw.line([(ox + bc.USB_C_X * s, oy + 30 * s),
               (ox + bc.USB_C_X * s, oy + (D - 4) * s)],
              fill=(200, 90, 60), width=1)
    draw.text((ox + bc.USB_C_X * s + 5, oy + 34 * s),
              "板中心 X=31.5", fill=(200, 90, 60), font=FONT_TINY)
    draw.text((ox, oy + D * s + 14),
              f"顶壁俯视（{W:.0f} x {D:.0f}）— Type-C 主口，线从上方出，立得稳",
              fill=(45, 52, 60), font=FONT_SM)
    draw.text((ox, oy + D * s + 34),
              "底壁有兼容口；上下两处 BOOT/EN 口对应板翻转",
              fill=(95, 105, 115), font=FONT_TINY)


def main():
    load_fonts()
    W, H = 1900, 700
    img = Image.new("RGB", (W, H), (247, 248, 250))
    draw = ImageDraw.Draw(img)

    draw.text((40, 22), "KFlow Terminal 外壳预览", fill=(28, 35, 43), font=FONT_LG)
    draw.text((40, 55),
              "左：前面板正视（logo+编号）  中：侧视剖面（排针隔离）  "
              "右：隔板正视  最右：顶壁（Type-C 主口，线从上方出）",
              fill=(95, 105, 115), font=FONT_SM)

    s = 3.9
    draw_front(draw, 235 - bc.CASE_W * s / 2, 120, s)
    draw_section(draw, 700, 110, 4.0)
    draw_partition(draw, 1310 - (bc.CASE_W - 2 * bc.WALL) * s / 2, 120, s)
    draw_top(draw, 1660 - bc.CASE_W * s / 2, 120, s)

    draw.text((40, H - 42),
              "实测尺寸：屏幕带板 58x100 / 屏长 80 / 排针 25 / ESP32-S3 75x35；"
              "屏幕宽度与板孔位为估算，打印前请核对。详见 README.md",
              fill=(170, 70, 60), font=FONT_SM)

    out = os.path.join(HERE, "preview.png")
    img.save(out)
    print(f"已生成 {out}")


if __name__ == "__main__":
    main()
