#!/usr/bin/env python3
"""串口探针：抓开机日志、按次序发指令、把回包原样打出来。

为什么要个脚本而不是手工敲：开机日志只有最初两三秒，手工进串口监视器经常
已经滚过去一半；而且断了之后没法复现同一段输出。这里把「什么时候发、等
多久、收到什么」都固定成参数，同一条命令跑两次能贴出同样的日志。

用法：
    python scripts/serial_probe.py                       # 只看 6 秒开机日志
    python scripts/serial_probe.py -b 3 -s v:4 -s t:12   # 抓 3 秒后发 v，等 4 秒
    python scripts/serial_probe.py -s o:25               # 查一次 OTA

`-s 键:秒数` 里的键就是固件认的串口字符，一个字符一次。

注意：ESP32-S3 走原生 USB CDC 时 DTR/RTS 复位不一定生效，所以默认不复位，
只被动听。要看开机日志就先跑 -r 试一下，不生效就按一下板子上的 RST。
"""
from __future__ import annotations

import argparse
import sys
import time

try:
    import serial
except ImportError:  # pragma: no cover
    sys.exit("需要 pyserial：.venv/bin/pip install pyserial")


def stamp() -> str:
    return time.strftime("%H:%M:%S")


def pump(port: serial.Serial, seconds: float, label: str) -> str:
    """读满 seconds 秒，边读边打。返回这轮的全文，方便事后比对。"""
    deadline = time.time() + seconds
    buf = bytearray()
    while time.time() < deadline:
        chunk = port.read(port.in_waiting or 1)
        if chunk:
            buf += chunk
            sys.stdout.write(chunk.decode("utf-8", errors="replace"))
            sys.stdout.flush()
    if buf:
        tail = "" if buf.endswith(b"\n") else "\n"
        sys.stdout.write(tail)
    print(f"--- [{stamp()}] {label} 共 {len(buf)} 字节 ---")
    return buf.decode("utf-8", errors="replace")


def main() -> int:
    ap = argparse.ArgumentParser(description="KFlow 串口探针")
    ap.add_argument("-p", "--port", default="/dev/cu.usbmodem11301")
    ap.add_argument("-b", "--boot", type=float, default=6.0, help="打开端口后先被动听几秒")
    ap.add_argument("-s", "--step", action="append", default=[],
                    metavar="键:秒", help="发一个字符然后等几秒，可重复")
    ap.add_argument("-r", "--reset", action="store_true", help="先试着通过 DTR/RTS 复位")
    ap.add_argument("--baud", type=int, default=115200)
    args = ap.parse_args()

    try:
        port = serial.Serial(args.port, args.baud, timeout=0.2)
    except serial.SerialException as exc:
        return print(f"打不开 {args.port}：{exc}\n（串口监视器还开着？）") or 1

    try:
        if args.reset:
            # 经典 esptool 时序：DTR 拉低进复位，RTS 再动一下放出来。
            port.setDTR(False)
            port.setRTS(True)
            time.sleep(0.1)
            port.setRTS(False)
            time.sleep(0.1)
            port.setDTR(True)
            print(f"--- [{stamp()}] 已尝试复位（没看到 boot 日志就手按 RST）---")

        pump(port, args.boot, "开机/静默")

        for step in args.step:
            key, _, secs = step.partition(":")
            wait = float(secs) if secs else 4.0
            port.write(key.encode())
            port.flush()
            print(f"\n>>> [{stamp()}] 发送 {key!r}，等 {wait:g}s")
            pump(port, wait, f"回包 {key!r}")
    finally:
        port.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
