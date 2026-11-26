#!/bin/bash
# 带宽模拟实验：用 tc 在 lo 上模拟 2Mbps 上行，测不同响应体大小的传输耗时
# 测完自动清理限速规则

set -u

RATE="2mbit"
URL_BASE="http://127.0.0.1"
PY=/opt/shopify-ops/venv/bin/python

cleanup() {
    tc qdisc del dev lo root 2>/dev/null || true
    echo ""
    echo "=== 已恢复 lo 接口（无 queueing）==="
    tc qdisc show dev lo
}
trap cleanup EXIT

echo "===== 阶段一：无限速基准（本地回环，几乎无网络开销）====="
for path in "/api/health" "/" "/?nogzip=1"; do
    echo "--- $path ---"
    for i in 1 2 3; do
        if [ "$path" = "/?nogzip=1" ]; then
            curl -s -H 'Accept-Encoding: identity' -o /dev/null \
                -w "  第${i}次 size=%{size_download}B ttfb=%{time_starttransfer}s total=%{time_total}s\n" \
                "$URL_BASE/"
        else
            curl -s -o /dev/null \
                -w "  第${i}次 size=%{size_download}B ttfb=%{time_starttransfer}s total=%{time_total}s\n" \
                "$URL_BASE$path"
        fi
    done
done

echo ""
echo "===== 阶段二：模拟 2Mbps 上行 ====="
tc qdisc add dev lo root handle 1: tbf rate "$RATE" burst 32kbit latency 400ms
tc qdisc show dev lo

for path in "/api/health" "/" "/?nogzip=1"; do
    echo "--- $path ---"
    for i in 1 2 3; do
        if [ "$path" = "/?nogzip=1" ]; then
            curl -s -H 'Accept-Encoding: identity' -o /dev/null \
                -w "  第${i}次 size=%{size_download}B ttfb=%{time_starttransfer}s total=%{time_total}s\n" \
                "$URL_BASE/"
        else
            curl -s -o /dev/null \
                -w "  第${i}次 size=%{size_download}B ttfb=%{time_starttransfer}s total=%{time_total}s\n" \
                "$URL_BASE$path"
        fi
    done
done

echo ""
echo "===== 阶段三：模拟 10Mbps 上行（对比不同带宽档位）====="
tc qdisc change dev lo root handle 1: tbf rate 10mbit burst 64kbit latency 400ms

for path in "/" "/?nogzip=1"; do
    echo "--- $path ---"
    for i in 1 2 3; do
        if [ "$path" = "/?nogzip=1" ]; then
            curl -s -H 'Accept-Encoding: identity' -o /dev/null \
                -w "  第${i}次 size=%{size_download}B ttfb=%{time_starttransfer}s total=%{time_total}s\n" \
                "$URL_BASE/"
        else
            curl -s -o /dev/null \
                -w "  第${i}次 size=%{size_download}B ttfb=%{time_starttransfer}s total=%{time_total}s\n" \
                "$URL_BASE$path"
        fi
    done
done
