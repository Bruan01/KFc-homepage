#!/usr/bin/env python3
"""把串口 n 指令回传的整屏字节存成 PNG。

固件发的是裸 RGB565 大端：`IMG 240 320 565\\n` + 153600 字节 + `\\nIMG_END\\n`。
不用 base64、不用 JSON——153KB 走串口已经够慢了，任何编码都只是加时间。

为什么要存图：版式问题（压字、越界、行距）只有看着才知道。print 出"第 6 行
y=226，字体 4 高 26，页脚线在 252"这种推理，在真机上经常差几个像素，
而差几个像素就是压线和没压线的区别。
"""
from __future__ import annotations

import argparse
import sys

import serial
from PIL import Image


def capture(port, baud: int = 115200, timeout: float = 90.0) -> Image.Image:
    ser = serial.Serial(port, baud, timeout=0.2)
    try:
        ser.reset_input_buffer()
        ser.write(b"n")
        ser.flush()

        # 头部那行前面可能还混着上一轮的状态报告，所以先攒到 "IMG " 出现，
        # 再攒到它后面的换行。攒够了才知道尺寸，也才知道后面该收多少字节。
        buf = bytearray()
        while b"IMG " not in buf:
            buf += ser.read(ser.in_waiting or 1)
        start = buf.index(b"IMG ")
        while b"\n" not in bytes(buf[start:]):
            buf += ser.read(ser.in_waiting or 1)

        line, _, rest = bytes(buf[start:]).partition(b"\n")
        fields = line.split()
        width, height, fmt = (int(v) for v in fields[1:4])
        if fmt != 565:
            raise ValueError(f"不认识的像素格式 {fmt}")
        need = width * height * 2
        print(f"[dump] {width}x{height} 565，需要 {need} 字节", file=sys.stderr)

        pixels = bytearray(rest)
        stalled = 0
        while len(pixels) < need:
            chunk = ser.read(min(4096, need - len(pixels)))
            if chunk:
                pixels += chunk
                stalled = 0
                continue
            # 串口一次读空就再等一轮。连等 50 轮（约 10 秒）还不动，说明
            # 中间断流了，这时候报字节数比报"超时"有用得多。
            stalled += 1
            if stalled > 50:
                raise IOError(f"只收到 {len(pixels)}/{need} 字节")
    finally:
        ser.close()

    img = Image.new("RGB", (width, height))
    px = img.load()
    for y in range(height):
        row = y * width * 2
        for x in range(width):
            v = (pixels[row + x * 2] << 8) | pixels[row + x * 2 + 1]
            px[x, y] = (
                ((v >> 11) & 0x1F) * 255 // 31,
                ((v >> 5) & 0x3F) * 255 // 63,
                (v & 0x1F) * 255 // 31,
            )
    return img


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-p", "--port", default="/dev/cu.usbmodem11301")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--timeout", type=float, default=90.0)
    args = ap.parse_args()
    img = capture(args.port, timeout=args.timeout)
    img.save(args.out)
    print(f"[dump] 已保存 {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
