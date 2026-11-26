#!/usr/bin/env python3
"""Gzip 压缩收益实测：对比携带 / 不携带 Accept-Encoding: gzip 的传输耗时。

修正上一版缺陷：明确区分压缩与未压缩两组，各自带上正确的请求头。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request

BANDWIDTHS = [
    ("unlimited", None),
    ("10Mbps", 10_000_000),
    ("4Mbps", 4_000_000),
    ("2Mbps", 2_000_000),
    ("1Mbps", 1_000_000),
]

VARIANTS = [
    ("gzip", {"Accept-Encoding": "gzip, deflate"}),
    ("raw", {"Accept-Encoding": "identity"}),
]


def fetch(base: str, path: str, headers: dict, bandwidth: int | None) -> dict:
    req = urllib.request.Request(base + path, headers={"User-Agent": "bw-bench/2.0", **headers})
    started = time.perf_counter()

    with urllib.request.urlopen(req, timeout=60) as resp:
        ttfb_ms = (time.perf_counter() - started) * 1000
        encoding = resp.headers.get("Content-Encoding", "none")

        bytes_per_sec = (bandwidth / 8.0) if bandwidth else None
        read_started = time.perf_counter()
        total = 0
        while True:
            chunk = resp.read(1024)
            if not chunk:
                break
            total += len(chunk)
            if bytes_per_sec:
                expected = total / bytes_per_sec
                actual = time.perf_counter() - read_started
                if expected > actual:
                    time.sleep(expected - actual)
        download_ms = (time.perf_counter() - read_started) * 1000
        total_ms = (time.perf_counter() - started) * 1000

    return {
        "encoding": encoding,
        "bytes": total,
        "ttfb_ms": round(ttfb_ms, 2),
        "download_ms": round(download_ms, 2),
        "total_ms": round(total_ms, 2),
    }


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1"
    rows = []

    for bw_label, bw in BANDWIDTHS:
        for variant_label, headers in VARIANTS:
            samples = []
            for _ in range(3):
                try:
                    samples.append(fetch(base, "/", headers, bw))
                except Exception as exc:  # noqa: BLE001
                    samples.append({"error": str(exc)})
                time.sleep(0.2)

            ok = [s for s in samples if "error" not in s]
            if ok:
                avg = lambda k: round(sum(s[k] for s in ok) / len(ok), 2)  # noqa: E731
                row = {
                    "bandwidth": bw_label,
                    "variant": variant_label,
                    "encoding": ok[0]["encoding"],
                    "bytes": ok[0]["bytes"],
                    "download_ms": avg("download_ms"),
                    "total_ms": avg("total_ms"),
                }
            else:
                row = {"bandwidth": bw_label, "variant": variant_label, "error": samples[0].get("error")}
            rows.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)

    print("\n===== Gzip 收益汇总 =====")
    header = f"{'带宽':<10}{'变体':<8}{'编码':<10}{'字节':>8}{'传输(ms)':>12}{'总耗时(ms)':>13}{'节省':>8}"
    print(header)
    print("-" * len(header))

    by_bw: dict[str, dict] = {}
    for r in rows:
        if "error" in r:
            print(f"{r['bandwidth']:<10}{r['variant']:<8}  ERROR: {r['error']}")
            continue
        by_bw.setdefault(r["bandwidth"], {})[r["variant"]] = r

    for bw_label, variants in by_bw.items():
        for variant_label, r in variants.items():
            saving = ""
            if variant_label == "gzip" and "raw" in variants:
                raw_t = variants["raw"]["total_ms"]
                gz_t = r["total_ms"]
                if raw_t > 0:
                    saving = f"-{(1 - gz_t / raw_t) * 100:.1f}%"
            print(
                f"{bw_label:<10}{variant_label:<8}{r['encoding']:<10}{r['bytes']:>8}"
                f"{r['download_ms']:>12}{r['total_ms']:>13}{saving:>8}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
