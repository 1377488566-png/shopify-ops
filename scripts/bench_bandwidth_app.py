#!/usr/bin/env python3
"""带宽模拟实验（应用层限速，不改动任何系统网络配置）。

原理：在客户端读取响应体时主动限速到目标带宽，精确模拟不同网络条件下
的下载耗时。不依赖 tc，不影响服务器自身网络。

用法：
    python3 bench_bandwidth_app.py [base_url]
"""
from __future__ import annotations

import json
import socket
import sys
import time
import urllib.request

# 待测目标：(标签, 路径, 是否只看未压缩)
TARGETS = [
    ("health_121B", "/api/health", False),
    ("index_gzip", "/", False),
    ("index_raw", "/", True),
]

# 带宽档位：bit/s
BANDWIDTHS = [
    ("unlimited", None),
    ("10Mbps", 10_000_000),
    ("4Mbps", 4_000_000),
    ("2Mbps", 2_000_000),
    ("1Mbps", 1_000_000),
]


def fetch_timed(base: str, path: str, no_gzip: bool, bandwidth: int | None) -> dict:
    """请求一次并按带宽限速读取，返回耗时明细（毫秒）。"""
    headers = {"User-Agent": "bw-bench/1.0"}
    if no_gzip:
        headers["Accept-Encoding"] = "identity"

    req = urllib.request.Request(base + path, headers=headers)
    started = time.perf_counter()

    with urllib.request.urlopen(req, timeout=30) as resp:
        ttfb = (time.perf_counter() - started) * 1000

        if bandwidth is None:
            body = resp.read()
            download_ms = (time.perf_counter() - started) * 1000 - ttfb
        else:
            # 限速读取：每读一块就按目标速率补齐等待时间
            bytes_per_sec = bandwidth / 8.0
            read_started = time.perf_counter()
            total = 0
            chunk_size = 1024
            while True:
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                total += len(chunk)
                expected = total / bytes_per_sec
                actual = time.perf_counter() - read_started
                if expected > actual:
                    time.sleep(expected - actual)
            download_ms = (time.perf_counter() - read_started) * 1000
            body = b"x" * total  # 只关心长度

    total_ms = (time.perf_counter() - started) * 1000
    return {
        "ttfb_ms": round(ttfb, 2),
        "download_ms": round(download_ms, 2),
        "total_ms": round(total_ms, 2),
        "bytes": len(body) if bandwidth is None else total,
    }


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1"
    results = []

    for bw_label, bw_value in BANDWIDTHS:
        for label, path, no_gzip in TARGETS:
            samples = []
            for _ in range(3):
                try:
                    samples.append(fetch_timed(base, path, no_gzip, bw_value))
                except Exception as exc:  # noqa: BLE001
                    samples.append({"error": str(exc)})
                time.sleep(0.2)

            ok = [s for s in samples if "error" not in s]
            if not ok:
                row = {"bandwidth": bw_label, "target": label, "error": samples[0].get("error")}
            else:
                avg = lambda k: round(sum(s[k] for s in ok) / len(ok), 2)  # noqa: E731
                row = {
                    "bandwidth": bw_label,
                    "target": label,
                    "bytes": ok[0]["bytes"],
                    "ttfb_ms": avg("ttfb_ms"),
                    "download_ms": avg("download_ms"),
                    "total_ms": avg("total_ms"),
                }
            results.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)

    print("\n===== 汇总表 =====")
    header = f"{'带宽':<10}{'目标':<14}{'字节':>8}{'TTFB(ms)':>12}{'下载(ms)':>12}{'总计(ms)':>12}"
    print(header)
    print("-" * len(header))
    for r in results:
        if "error" in r:
            print(f"{r['bandwidth']:<10}{r['target']:<14}  ERROR: {r['error']}")
        else:
            print(
                f"{r['bandwidth']:<10}{r['target']:<14}{r['bytes']:>8}"
                f"{r['ttfb_ms']:>12}{r['download_ms']:>12}{r['total_ms']:>12}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
