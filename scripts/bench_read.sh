#!/bin/bash
# 逐级并发基线压测（读接口 GET /）
# 用法：bash /tmp/bench.sh [url]

URL="${1:-http://127.0.0.1/}"
OUT="/tmp/bench_read_$(date +%Y%m%d_%H%M%S).txt"

echo "压测目标：$URL" | tee "$OUT"
echo "开始时间：$(date '+%F %T')" | tee -a "$OUT"
echo "" | tee -a "$OUT"

for c in 10 20 40 80; do
    echo "======== CONCURRENCY $c ========" | tee -a "$OUT"
    wrk -t2 -c"$c" -d8s --latency "$URL" 2>&1 \
        | grep -E 'Latency|Req/Sec|Requests/sec|requests in|^ +50%|^ +90%|^ +99%|Socket errors|Non-2xx' \
        | tee -a "$OUT"
    echo "" | tee -a "$OUT"
    sleep 3
done

echo "结束时间：$(date '+%F %T')" | tee -a "$OUT"
echo "结果已存：$OUT"
