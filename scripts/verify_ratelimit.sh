#!/bin/bash
# 验证限流是否生效：用公网地址发起高并发请求，预期出现 429

echo "===== 并发 50 / 共 300 请求 ====="
ab -n 300 -c 50 -q http://121.196.164.95/ 2>&1 \
  | grep -E 'Complete requests|Non-2xx|Requests per second|Time per request|Document Length'

echo ""
echo "===== Nginx 限流错误日志（最近 10 条）====="
tail -10 /var/log/nginx/shopify-ops.error.log 2>/dev/null || echo "（无日志文件）"

echo ""
echo "===== 访问日志采样（看 rt= 与状态码）====="
tail -6 /var/log/nginx/shopify-ops.access.log 2>/dev/null
