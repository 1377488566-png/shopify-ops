#!/usr/bin/env python3
"""限流前后对比压测脚本（只依赖标准库）。

与 ab/wrk 的区别：能区分「放行」和「被限流」，分别统计，
否则 429 响应会稀释真实延迟数据。

用法：
    python3 bench_compare.py <url> <concurrency> <duration_seconds>

输出：一行 JSON，方便脚本采集与入库。
"""
from __future__ import annotations

import json
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request


def worker(url: str, stop_at: float, result: dict[str, list]) -> None:
    lat_ok: list[float] = []
    lat_429: list[float] = []
    errors: list[float] = []
    ok_count = 0
    limited = 0

    while time.time() < stop_at:
        started = time.perf_counter()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "bench-compare/1.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = resp.read()
                elapsed = (time.perf_counter() - started) * 1000
                if resp.status == 200:
                    ok_count += 1
                    lat_ok.append(elapsed)
                    del body
                else:
                    lat_429.append(elapsed)
        except urllib.error.HTTPError as exc:
            elapsed = (time.perf_counter() - started) * 1000
            if exc.code == 429:
                limited += 1
                lat_429.append(elapsed)
            else:
                errors.append(elapsed)
        except Exception:  # noqa: BLE001 - 连接失败/超时都算错误
            errors.append((time.perf_counter() - started) * 1000)

    result["ok"].append(ok_count)
    result["limited"].append(limited)
    result["errors"].append(len(errors))
    result["lat_ok"].extend(lat_ok)
    result["lat_429"].extend(lat_429)
    result["lat_err"].extend(errors)


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round((p / 100.0) * (len(ordered) - 1))))
    return round(ordered[idx], 2)


def main() -> int:
    url = sys.argv[1]
    concurrency = int(sys.argv[2])
    duration = float(sys.argv[3])

    result: dict[str, list] = {
        "ok": [], "limited": [], "errors": [],
        "lat_ok": [], "lat_429": [], "lat_err": [],
    }

    stop_at = time.time() + duration
    threads = [
        threading.Thread(target=worker, args=(url, stop_at, result), daemon=True)
        for _ in range(concurrency)
    ]
    started = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.time() - started

    ok = sum(result["ok"])
    limited = sum(result["limited"])
    errors = sum(result["errors"])
    total = ok + limited + errors

    report = {
        "url": url,
        "concurrency": concurrency,
        "duration_s": round(wall, 2),
        "total": total,
        "ok": ok,
        "limited_429": limited,
        "errors": errors,
        "ok_rate": round(ok / total * 100, 2) if total else 0.0,
        "throughput_ok_rps": round(ok / wall, 2),
        "throughput_all_rps": round(total / wall, 2),
        "lat_ok_ms": {
            "avg": round(statistics.mean(result["lat_ok"]), 2) if result["lat_ok"] else 0,
            "p50": pct(result["lat_ok"], 50),
            "p95": pct(result["lat_ok"], 95),
            "p99": pct(result["lat_ok"], 99),
        },
        "lat_429_ms_avg": round(statistics.mean(result["lat_429"]), 2) if result["lat_429"] else 0,
    }
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
