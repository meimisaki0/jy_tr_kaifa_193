"""S8 回测 HTTP 接口（零依赖，只用标准库）。

用法：
    python s8_server.py                # 默认 0.0.0.0:8099
    python s8_server.py --port 9000

接口（全部返回 application/json，已开启 CORS）：
    GET /api/health            服务状态
    GET /api/s8/metrics        绩效指标
    GET /api/s8/nav            每日净值序列
    GET /api/s8/positions      每日持仓权重
    GET /api/s8/latest         最新持仓 + 次日目标（含长/中/短/补仓分层）
    GET /api/s8/trades         逐笔交割单（首次访问时生成）
    GET /api/s8/all            完整载荷
    GET /api/s8?variant=s8-4   指定变体（s8 / s8-4 / s8-6 / s8-8）

前端跨域调用示例：
    fetch("https://your-host/api/s8/latest").then(r => r.json())
"""
from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import s8_engine

THRESHOLDS = {"s8": None, "s8-4": -0.04, "s8-6": -0.06, "s8-8": -0.08}

_cache: dict[str, dict] = {}
_lock = threading.Lock()


def _payload(variant: str, with_trades: bool = False) -> dict:
    key = f"{variant}|{with_trades}"
    with _lock:
        if key not in _cache:
            _cache[key] = s8_engine.run(
                monthly_mdd_threshold=THRESHOLDS[variant],
                with_trades=with_trades,
                with_positions=True,
            )
        return _cache[key]


class Handler(BaseHTTPRequestHandler):
    server_version = "S8Backtest/1.0"

    def log_message(self, fmt, *args):  # 精简日志
        print(f"[{self.log_date_time_string()}] {fmt % args}")

    def _send(self, obj, status: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "public, max-age=300")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        variant = qs.get("variant", ["s8"])[0]
        if variant not in THRESHOLDS:
            self._send({"error": f"variant 只能是 {list(THRESHOLDS)}"}, 400)
            return

        try:
            if path == "/api/health":
                self._send({"status": "ok", "variants": list(THRESHOLDS),
                            "cached": sorted(_cache)})
            elif path == "/api/s8/metrics":
                d = _payload(variant)
                self._send({"strategy": d["strategy"],
                            "meta": d["meta"], "metrics": d["metrics"]})
            elif path == "/api/s8/nav":
                d = _payload(variant)
                self._send({"strategy": d["strategy"], "nav": d["nav"]})
            elif path == "/api/s8/positions":
                d = _payload(variant)
                self._send({"strategy": d["strategy"],
                            "positions_daily": d.get("positions_daily", [])})
            elif path == "/api/s8/latest":
                d = _payload(variant)
                self._send({"strategy": d["strategy"], "meta": d["meta"],
                            "metrics": d["metrics"],
                            "latest": d["latest"], "next": d["next"]})
            elif path == "/api/s8/trades":
                d = _payload(variant, with_trades=True)
                self._send({"strategy": d["strategy"],
                            "count": len(d.get("trades", [])),
                            "trades": d.get("trades", [])})
            elif path in ("/api/s8", "/api/s8/all"):
                self._send(_payload(variant))
            else:
                self._send({"error": "not found", "paths": [
                    "/api/health", "/api/s8/metrics", "/api/s8/nav",
                    "/api/s8/positions", "/api/s8/latest", "/api/s8/trades",
                    "/api/s8/all"]}, 404)
        except Exception as exc:  # noqa: BLE001
            self._send({"error": str(exc)}, 500)


def main() -> None:
    parser = argparse.ArgumentParser(description="S8 回测 HTTP 服务")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8099)
    args = parser.parse_args()

    print("正在预热 S8 回测（首次约需数秒）...")
    _payload("s8")
    print(f"预热完成，监听 http://{args.host}:{args.port}")
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
