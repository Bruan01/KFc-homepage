#!/usr/bin/env python3
"""按固件源码重绘 KFlow Terminal 的真实 240x320 屏幕画面。

数据来源（全部来自项目，不臆造）：
  - 立绘：firmware/kflow_terminal/xiaok_splash.h 的 RGB565 数组
  - 配色/字号：firmware/kflow_terminal_v2/ui_lvgl.h
  - 坐标/文案：firmware/kflow_terminal_v2/ui_lvgl.cpp
  - 中文位图排版：apps/terminal/textboard.py 的 LAYOUT
"""
import os
import re
from PIL import Image, ImageDraw, ImageFont

OUT = "/Volumes/momo/Code/MYPERSONAL/kfc/KFLOW/output/promo"
ROOT = "/Volumes/momo/Code/MYPERSONAL/kfc/KFLOW"
FONT_PATH = os.path.join(OUT, "Montserrat-Regular.ttf")

SW, SH = 240, 320
# ui_lvgl.h
PAPER = "#FFFFFF"
INK = "#000000"
MUTED = "#848484"
ACCENT = "#006500"
ALERT = "#FF0000"
RULE = "#CDE6CD"
RULE_SOFT = "#E6E2E6"
FAINT = "#BCDEBC"

VARIATION = 4  # 可变字体 Regular 的 wght 轴序号，用 set_variation_by_axes 更稳


def font(size):
    f = ImageFont.truetype(FONT_PATH, size)
    try:
        f.set_variation_by_name("Regular")
    except Exception:
        pass
    return f


F_LABEL = font(12)
F_BODY = font(14)
F_TITLE = font(20)
F_BIG = font(40)
CJK = "/System/Library/Fonts/Hiragino Sans GB.ttc"  # textboard.py 的首选字体


def cjk_font(size):
    return ImageFont.truetype(CJK, size)


# ---------- 解码真实 RGB565 立绘 ----------
def decode_rgb565_header(path, array_name, w, h):
    src = open(path, encoding="utf-8").read()
    m = re.search(r"static\s+const\s+uint16_t\s+" + array_name + r"\s*\[[^\]]*\]\s*=\s*\{(.*?)\};", src, re.S)
    if not m:
        raise RuntimeError("array not found: " + array_name)
    vals = [int(x, 16) for x in re.findall(r"0x([0-9A-Fa-f]{4})", m.group(1))]
    assert len(vals) >= w * h, (array_name, len(vals), w * h)
    img = Image.new("RGB", (w, h), PAPER)
    px = img.load()
    for i, v in enumerate(vals[: w * h]):
        r = ((v >> 11) & 0x1F) * 255 // 31
        g = ((v >> 5) & 0x3F) * 255 // 63
        b = (v & 0x1F) * 255 // 31
        px[i % w, i // w] = (r, g, b)
    return img


def decode_eye(path, name, x, y, w, h):
    """眼睛局部帧：透明底，只有非白像素。"""
    rgb = decode_rgb565_header(path, name, w, h)
    src = rgb.load()
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dst = img.load()
    for j in range(h):
        for i in range(w):
            r, g, b = src[i, j]
            if (r, g, b) != (255, 255, 255):
                dst[i, j] = (r, g, b, 255)
    return img


SPLASH_H = "/Volumes/momo/Code/MYPERSONAL/kfc/KFLOW/firmware/kflow_terminal/xiaok_splash.h"
FACE_H = "/Volumes/momo/Code/MYPERSONAL/kfc/KFLOW/firmware/kflow_terminal/xiaok_face.h"
SPLASH_W, SPLASH_H_PX = 240, 262

SPLASH = decode_rgb565_header(SPLASH_H, "xiaok_splash", SPLASH_W, SPLASH_H_PX)


def text(d, xy, s, f, color, anchor=None):
    d.text(xy, s, font=f, fill=color, anchor=anchor)


def line(d, x0, y, x1, color):
    d.line([x0, y, x1, y], fill=color, width=1)


def base():
    return Image.new("RGB", (SW, SH), PAPER)


def draw_badge(d, right, y, count):
    if count <= 0:
        return
    s = "99+" if count > 99 else str(count)
    w = int(d.textlength(s, font=F_LABEL)) + 8
    d.rounded_rectangle([right - w, y, right, y + 15], radius=4, fill=ALERT)
    text(d, (right - w + 4, y + 1), s, F_LABEL, PAPER)


def draw_dots(d, page):
    for i in range(5):
        cx = 228 - (4 - i) * 9
        cy = 19
        r = 3
        if i == page:
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=ACCENT)
        else:
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=RULE, width=1)


def draw_header(d, unread, page):
    text(d, (12, 12 - 2), "KFLOW", F_BODY, INK)
    draw_badge(d, 104, 12, unread)
    draw_dots(d, page)
    line(d, 0, 38, SW, RULE)


def draw_footer(d, clock="17:44:09", sync="sync 17:44", cal=True):
    line(d, 0, 252, SW, RULE)
    text(d, (12, 258 - 2), clock, F_BODY, INK)
    text(d, (228, 264 - 2), sync, F_LABEL, MUTED, anchor="ra")
    if cal:
        text(d, (12, 274 - 2), "tap: check-in / next / sync", F_LABEL, FAINT)
        text(d, (12, 290 - 2), "BOOT: back  hold: rebind", F_LABEL, FAINT)
    else:
        text(d, (12, 274 - 2), "tap: next", F_LABEL, FAINT)
    line(d, 0, 306, SW, ACCENT)


# ---------- 首屏 ----------
def screen_splash(breath=0, blink=False, unread=2, clock="17:44", version="v0.15.0"):
    img = base()
    # 呼吸：立绘整体上移 breath，底部用最后一行重复 4px 补条（固件做法）
    img.paste(SPLASH, (0, -breath))
    if breath:
        last = SPLASH.crop((0, SPLASH_H_PX - 1, SW, SPLASH_H_PX))
        for k in range(breath):
            img.paste(last, (0, SPLASH_H_PX - breath + k))
    if blink:
        # 眼睛局部帧覆盖（真机上眨眼帧替换同位置像素）
        for name, (ex, ey, ew, eh) in [
            ("xiaok_eye_l_closed", (99, 58, 21, 23)),
            ("xiaok_eye_r_closed", (128, 58, 21, 23)),
        ]:
            eye = decode_eye(FACE_H, name, ex, ey, ew, eh)
            img.paste(eye, (ex, ey - breath), eye)
    d = ImageDraw.Draw(img)
    text(d, (12, 262 - 2), "HI, I'M K", F_TITLE, INK)
    text(d, (228, 268 - 2), clock, F_BODY, INK, anchor="ra")
    text(d, (14, 294 - 2), "tap: pair", F_BODY, MUTED)
    draw_badge(d, 228, 286, unread)
    text(d, (228, 306 - 2), version, F_LABEL, MUTED, anchor="ra")
    text(d, (12, 310 - 2), "hold BOOT: calibrate", F_LABEL, MUTED)
    return img


# ---------- 数据页 ----------
def board_top_bg(img):
    """BOARD_TOP=40 到 252 是 canvas 区，纸色。"""
    return img


def screen_home(unread=2, badges=5, topics=12, balance=128, streak=6, delta=8):
    img = base()
    d = ImageDraw.Draw(img)
    draw_header(d, unread, 0)
    text(d, (12, 50 - 2), "K POINTS", F_LABEL, MUTED)
    text(d, (14, 62 - 2), str(balance), F_BIG, INK)
    text(d, (228, 76 - 2), f"streak {streak}d", F_BODY, MUTED, anchor="ra")
    if delta > 0:
        text(d, (228, 96 - 2), f"+{delta} K", F_LABEL, ACCENT, anchor="ra")
    text(d, (228, 52 - 2), "CHECK IN +2", F_LABEL, MUTED, anchor="ra")
    line(d, 0, 112, SW, RULE)
    for lbl, x, val in [("UNREAD", 14, unread), ("BADGES", 96, badges), ("TOPICS", 178, topics)]:
        text(d, (x, 116 - 2), lbl, F_LABEL, MUTED)
        text(d, (x, 128 - 2), str(val), F_TITLE, INK)
    line(d, 0, 166, SW, RULE)
    text(d, (12, 178 - 2), "LATEST", F_LABEL, MUTED)
    text(d, (12, 194 - 2), "@kieran", F_BODY, INK)
    text(d, (12, 216 - 2), "All clear", F_BODY, MUTED)
    draw_footer(d)
    return img


def screen_stats(unread=2):
    img = base()
    d = ImageDraw.Draw(img)
    draw_header(d, unread, 1)
    text(d, (12, 46 - 2), "COMMUNITY", F_TITLE, INK)
    text(d, (228, 54 - 2), "RANK 12/88", F_BODY, ACCENT, anchor="ra")
    rows = [("TOPICS", 12), ("REPLIES", 48), ("LIKES IN", 96), ("ACTIVE DAYS", 6), ("BADGES", 5)]
    for i, (lbl, val) in enumerate(rows):
        y = 76 + i * 34
        text(d, (12, y - 2), lbl, F_LABEL, MUTED)
        text(d, (228, y - 6 - 2), str(val), F_TITLE, INK, anchor="ra")
    draw_footer(d)
    return img


def screen_notice(unread=2):
    img = base()
    d = ImageDraw.Draw(img)
    draw_header(d, unread, 4)
    text(d, (12, 46 - 2), "NOTICE", F_TITLE, INK)
    draw_badge(d, 228, 52 - 40, unread)
    items = [("reply", "kiran replied to your topic"), ("mention", "you were mentioned in forum"), ("system", "check-in reward +2 K")]
    for i, (tag, title) in enumerate(items):
        y = 80 + i * 56
        text(d, (12, y - 2), tag, F_LABEL, ACCENT)
        d.ellipse([230 - 3, y + 5 - 3, 230 + 3, y + 5 + 3], fill=ALERT)
        text(d, (12, y + 12 - 2), title, F_BODY, INK)
        if i < 2:
            line(d, 0, y + 44, SW, RULE_SOFT)
    draw_footer(d)
    return img


def screen_murmur(unread=2):
    """碎碎念页：中文由 textboard.py 的 1bpp 位图铺在 canvas 上（这里按同坐标绘制）。"""
    img = base()
    d = ImageDraw.Draw(img)
    draw_header(d, unread, 2)
    text(d, (12, 44 - 2), "碎碎念", cjk_font(13), ACCENT)
    text(d, (12, 70 - 2), "@kieran · 12 分钟前", cjk_font(12), MUTED)
    text(d, (12, 92 + 2), "早上把终端的时钟校准了一下，", cjk_font(15), INK)
    text(d, (12, 113 + 2), "现在抬头就能看到积分和未读。", cjk_font(15), INK)
    text(d, (12, 134 + 2), "这块小屏放在桌上三个月没管，", cjk_font(15), INK)
    text(d, (12, 155 + 2), "今天开机还是那句话：HI, I'M K。", cjk_font(15), INK)
    draw_footer(d)
    return img


def screen_topic(unread=2):
    img = base()
    d = ImageDraw.Draw(img)
    draw_header(d, unread, 3)
    text(d, (12, 44 - 2), "最新帖子", cjk_font(13), ACCENT)
    text(d, (12, 72 + 2), "KFlow Terminal 使用小结", cjk_font(18), INK)
    text(d, (12, 126 - 2), "@kieran · 1 小时前", cjk_font(12), MUTED)
    text(d, (12, 148 + 2), "竖屏只做显示，每个数字都能追到接口。", cjk_font(14), INK)
    text(d, (12, 166 + 2), "LVGL 脏区重绘，翻页不闪。", cjk_font(14), INK)
    draw_footer(d)
    return img


def screen_update(unread=2):
    """OTA 更新页：uiOtaScreen/uiOtaProgress。"""
    img = base()
    d = ImageDraw.Draw(img)
    text(d, (12, 12 - 2), "KFLOW", F_BODY, INK)
    line(d, 0, 38, SW, RULE)
    text(d, (12, 70 - 2), "UPDATING", F_TITLE, INK)
    text(d, (12, 118 - 2), "v0.16.0", F_BODY, INK)
    text(d, (12, 142 - 2), "don't power off", F_BODY, MUTED)
    d.rounded_rectangle([12, 190, 228, 198], radius=4, fill=RULE)
    d.rounded_rectangle([12, 190, 12 + int(216 * 0.64), 198], radius=4, fill=ACCENT)
    return img


if __name__ == "__main__":
    screens = {
        "screen-splash.png": screen_splash(),
        "screen-splash-blink.png": screen_splash(breath=2, blink=True),
        "screen-home.png": screen_home(),
        "screen-stats.png": screen_stats(),
        "screen-notice.png": screen_notice(),
        "screen-murmur.png": screen_murmur(),
        "screen-topic.png": screen_topic(),
        "screen-update.png": screen_update(),
    }
    for name, im in screens.items():
        p = os.path.join(OUT, name)
        im.save(p)
        print("saved", p, im.size)
