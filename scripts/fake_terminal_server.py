#!/usr/bin/env python3
"""假终端服务：给真机喂一份「已升级后端的」摘要，用来验屏幕排版。

为什么需要：v0.11.0 的新字段（`points.rank` / `rank_total`）和新的已读接口
都在后端代码里，而设备连的是生产机。等生产机部署完再验，等于把「六行会不会
压到页脚」「+30 K 会不会盖住 streak」这类纯排版问题拖到下一轮才发现——而
排版问题只有真机看才知道，本地跑测试永远看不出来。

顺带能验已读闭环：POST 回来 `cleared` / `unread`，设备据此清红点、写缓存。

用法：
    python scripts/fake_terminal_server.py --port 8898
    # 设备侧：串口 u → http://<本机IP>:8898，然后 t 进数据页、p 翻页、n 回传整屏
    # 测完：串口 u → https://mg.kfc-linlin.top
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {
    "balance": 1095,
    "bump": 0,          # 第几次请求之后开始涨
    "bumped_to": 1125,
    "requests": 0,
    "unread": 3,
}


def summary_payload() -> dict:
    now = time.time()
    # 前 bump 次给原值，之后给新值：这样设备第二次同步才会看到 +30，
    # 一次同步内看到差值是假的（那说明它自己算错了）。
    balance = STATE["balance"]
    if STATE["bump"] and STATE["requests"] > STATE["bump"]:
        balance = STATE["bumped_to"]

    items = []
    if STATE["unread"]:
        items = [
            {"id": 965, "type": "reply", "label": "REPLY", "title": "Re: 桌面屏这个想法不错", "is_read": False},
            {"id": 964, "type": "badge", "label": "BADGE", "title": "earned a new badge", "is_read": False},
            {"id": 963, "type": "system", "label": "SYSTEM", "title": "weekly digest ready", "is_read": True},
        ]

    return {
        "ok": True,
        "server_time": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now)),
        "epoch": int(now),
        "user": {"username": "kieran", "display_name": "Kieran"},
        "points": {
            "balance": balance,
            "total_earned": 2400,
            "total_spent": 1305,
            "reputation_level": 3,
            "streak": 12,
            "contribution": 640,
            "rank": 3,
            "rank_total": 48,
        },
        "notifications": {"unread": STATE["unread"], "latest_id": 965, "items": items},
        "community": {
            "topics": 37, "replies": 214, "likes_received": 96,
            "badges": 9, "active_days": 68,
        },
        "checkin": {"done": True, "reward": 5},
        "device": {"name": "书桌屏", "firmware": "0.11.0", "sync_count": STATE["requests"]},
        "refresh_seconds": 300,
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[fake-term] {self.address_string()} {fmt % args}\n")

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if self.path.startswith("/api/terminal/notifications/read"):
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            cleared = STATE["unread"]
            STATE["unread"] = 0
            self.log_message("mark-read: cleared=%d", cleared)
            self._json({"ok": True, "cleared": cleared, "unread": 0})
            return
        if self.path.startswith("/api/terminal/checkin"):
            self._json({"ok": True, "awarded": False, "points": 0, "balance": 1095,
                        "streak": 12, "reward": 5, "done": True})
            return
        self._json({"ok": False, "error": "not implemented"}, 404)

    def do_GET(self) -> None:
        if self.path.startswith("/api/terminal/summary"):
            STATE["requests"] += 1
            self.log_message("summary #%d balance=%d", STATE["requests"], summary_payload()["points"]["balance"])
            self._json(summary_payload())
            return
        # 中文位图不实现：翻到那两页会显示 "can't load"，不影响本次要验的排版。
        body = b"{}"
        self.send_response(404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8898)
    ap.add_argument("--bump", type=int, default=1, help="第 N 次 summary 之后把余额抬高（0=不抬）")
    args = ap.parse_args()
    STATE["bump"] = args.bump
    print(f"[fake-term] 监听 0.0.0.0:{args.port}  balance 1095 → {STATE['bumped_to']}（第 {args.bump} 次之后）")
    print(f"[fake-term] 设备：串口 u → http://<本机IP>:{args.port}")
    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[fake-term] 停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
