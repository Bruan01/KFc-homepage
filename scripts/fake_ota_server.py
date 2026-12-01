#!/usr/bin/env python3
"""假 OTA 服务器：只为一件事——证明设备端的 ECDSA 验签真的挡得住篡改。

为什么需要它：后端的 `published()` 在扫描阶段就验签，篡改包会被标成
`sig_error="signature does not match this bin"`，`update_plan()` 直接拒绝下发。
这是好事（多一道墙），但也意味着**没法用生产机做反面测试**——设备根本收不到
那个包，测出来的"通过"什么也没证明。

设备端验签真正要防的是「服务器本身被攻破」：攻击者能改 bin、能改 manifest 里
的 md5 和 sha256，但拿不到私钥，所以签名只能是旧的。这个脚本就精确复现那个
局面——size / md5 / sha256 全部按篡改后的文件算，唯独 sig 沿用原签名。

顺带把 1.2MB 的 chunked 下载也跑了：生产环境走 nginx + Cloudflare，必是 chunked，
而本地 runserver 有 Content-Length，永远测不到那条路径（0.9.x 的越界 bug 就是
这么漏过去的）。

用法：
    python scripts/fake_ota_server.py --bin uploads/firmware/kflow_terminal-0.10.1.bin \\
        --sig uploads/firmware/kflow_terminal-0.10.1.sig --version 9.9.9 --tamper

设备侧：
    串口 u → 输入 http://<本机局域网IP>:8899 + 回车
    串口 o → 应当下载 1.2MB 后拒绝：signature rejected / FAILED，重启仍是原版本
    测完串口 u 再输回真实地址
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import random
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

STATE: dict = {}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 默认日志太吵，只打我们关心的
        sys.stderr.write(f"[fake-ota] {self.address_string()} {fmt % args}\n")

    def _json(self, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _chunked_bin(self, blob: bytes) -> None:
        """按 nginx 的样子发 chunked：块大小不等，终止块是 0\\r\\n\\r\\n。

        块大小故意在 4–6KB 之间抖，且不落在 4KB 整——固件那边是按
        available() 逐块推的，写死一个大块反而测不出边界问题。
        """
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()

        pos = 0
        total = len(blob)
        while pos < total:
            size = min(random.randint(4000, 6000), total - pos)
            piece = blob[pos:pos + size]
            self.wfile.write(b"%x\r\n" % len(piece) + piece + b"\r\n")
            pos += size
        self.wfile.write(b"0\r\n\r\n")
        self.log_message("sent %d bytes chunked", total)

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)

        if url.path.endswith("/firmware/latest"):
            current = (query.get("current") or [""])[0]
            payload = {
                "update_available": True,
                "current": current,
                "latest": STATE["version"],
                "size": STATE["size"],
                "md5": STATE["md5"],
                "sha256": STATE["sha256"],
                "sig": STATE["sig"],
                "url": f"/api/terminal/firmware/download?version={STATE['version']}",
            }
            self.log_message("manifest: latest=%s size=%d tampered=%s",
                             STATE["version"], STATE["size"], STATE["tampered"])
            self._json(payload)
            return

        if url.path.endswith("/firmware/download"):
            self._chunked_bin(STATE["blob"])
            return

        # 其它接口（summary / textboard）一律 404。设备这轮同步会失败，
        # 但 OTA 走的是独立请求，不受影响；测完把地址改回去就好。
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--sig", required=True, help="原签名边车（.sig，base64）")
    ap.add_argument("--version", default="9.9.9", help="谎报的版本号，必须高于设备当前版本")
    ap.add_argument("--tamper", action="store_true", help="改一个字节，签名保持原样")
    ap.add_argument("--offset", type=int, default=200000)
    ap.add_argument("--port", type=int, default=8899)
    args = ap.parse_args()

    blob = bytearray(Path(args.bin).read_bytes())
    if args.tamper:
        original = blob[args.offset]
        blob[args.offset] = original ^ 0xFF  # 只翻一个字节，够用了
        print(f"[fake-ota] 篡改 offset={args.offset}: {original:#04x} -> {blob[args.offset]:#04x}")

    blob = bytes(blob)
    sig_b64 = Path(args.sig).read_text().strip()
    base64.b64decode(sig_b64)  # 先自己确认边车是合法 base64，省得设备报个看不懂的错

    STATE.update(
        version=args.version,
        blob=blob,
        size=len(blob),
        md5=hashlib.md5(blob).hexdigest(),
        sha256=hashlib.sha256(blob).hexdigest(),
        sig=sig_b64,
        tampered=args.tamper,
    )

    print(f"[fake-ota] version={args.version} size={len(blob)}")
    print(f"[fake-ota] sha256={STATE['sha256']}")
    print(f"[fake-ota] sig={sig_b64[:24]}... ({len(base64.b64decode(sig_b64))} bytes)")
    print(f"[fake-ota] 监听 0.0.0.0:{args.port}  →  设备串口 u 填 http://<本机IP>:{args.port}")

    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[fake-ota] 停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
