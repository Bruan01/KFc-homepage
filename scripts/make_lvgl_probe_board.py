#!/usr/bin/env python3
"""离线生成一块真实的 textboard 位图，内嵌进 LVGL 探针固件。

探针要回答的问题是「LVGL 能不能承载服务端位图这套协议」，而不是「服务端今天有没有
内容」。所以这里直接调用生产编码器 apps/terminal/textboard.py 的 render_block/HEADER，
产出的字节流与设备从 /api/terminal/textboard 拿到的在格式上完全同构：
u16 count，之后每块 12 字节头（x,y,w,h,stride,color）+ stride*h 字节的 1bpp 点阵。

好处是探针不依赖网络、不依赖数据库，烧上去就能看到中文；坏处是它证明不了取数链路，
那一段仍然要在真机上连服务端验。

用法：
    .venv/bin/python scripts/make_lvgl_probe_board.py
"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "kflow.settings")

import django  # noqa: E402

django.setup()

from apps.terminal.textboard import HEADER, LAYOUT, render_block  # noqa: E402

# 一句刻意混合了中英数字标点的文本：全中文字体证明不了换行和避头尾在设备端的行为，
# 而设备端的解码循环只关心字节偏移，所以这里要让宽高比接近真实碎碎念。
SAMPLE = (
    "今天把桌面上的小屏幕接上了后端。ESP32-S3 只有 2.4G，"
    "所以只能挂在访客网络里，同步周期 300s。屏幕上这行字不是设备画的，"
    "是服务器用 PIL 排好版、压成 1bpp 点阵发下来的——改文案不用重烧固件。"
)

OUT = ROOT / "firmware" / "kflow_lvgl" / "board_probe.h"


def c_string(text: str) -> str:
    """转成 C 字符串字面量。别用 repr()：repr 选单引号还是双引号随内容变，
    文本里一出现单引号就写出一个编译不过的头文件。"""
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def build_board() -> bytes:
    """照抄 build_board 的组装方式，只是内容自己给，不查库。"""
    spec = LAYOUT["murmur"][2]  # body：216x150 @ size15
    data, stride = render_block(SAMPLE, spec)
    if not data:
        raise SystemExit("服务端没有可用中文字体，生成不了测试板子")
    return struct.pack("<H", 1) + HEADER.pack(
        spec["x"], spec["y"], spec["w"], spec["h"], stride, spec["color"]
    ) + data


def main() -> None:
    blob = build_board()
    count = struct.unpack("<H", blob[:2])[0]
    total_ink = 0
    for i in range(count):
        off = 2 + i * 12
        x, y, w, h, stride, color = struct.unpack("<HHHHHH", blob[off:off + 12])
        # 只数点阵区内声明的位：每行前 w 位有效，stride 补齐出来的尾部不算。
        ink = 0
        for row in range(h):
            base = off + 12 + row * stride
            for col in range(w):
                if blob[base + (col >> 3)] & (0x80 >> (col & 7)):
                    ink += 1
        total_ink += ink
        print(f"block[{i}] x={x} y={y} w={w} h={h} stride={stride} "
              f"color=0x{color:04x} bytes={stride * h} ink_bits={ink}")
    print(f"total ink_bits={total_ink}")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for i in range(0, len(blob), 16):
        lines.append("  " + " ".join(f"0x{b:02X}," for b in blob[i:i + 16]))
    OUT.write_text(
        "// 由 scripts/make_lvgl_probe_board.py 生成，勿手改。\n"
        "// 格式与 apps/terminal/textboard.py build_board() 一致：\n"
        "//   u16 count + 每块 12 字节头(x,y,w,h,stride,color) + stride*h 字节 1bpp。\n"
        "#pragma once\n"
        "#include <stdint.h>\n\n"
        f"static const char PROBE_BOARD_TEXT[] = {c_string(SAMPLE)};\n"
        # 固件解完把墨点数和这个常量对一下。等号成立才证明两端位序一致：
        # 高位在前(0x80>>)还是低位在前，画错了也是一屏能看的噪声，只有计数抓得出。
        f"static const uint32_t PROBE_BOARD_INK_BITS = {total_ink};\n"
        f"static const uint8_t PROBE_BOARD[] = {{\n" + "\n".join(lines) + "\n};\n"
        f"static const uint32_t PROBE_BOARD_LEN = sizeof(PROBE_BOARD);\n"
    )
    print(f"wrote {OUT} ({len(blob)} bytes)")


if __name__ == "__main__":
    main()
