#!/bin/bash
# 限流后对比压测：依次跑 10 / 20 / 40 并发
PY=/opt/shopify-ops/venv/bin/python
URL=http://127.0.0.1/
DUR=8

for c in 10 20 40; do
    echo "======== concurrency=$c ========"
    $PY /tmp/bench_compare.py "$URL" "$c" "$DUR"
    echo ""
    sleep 3
done
