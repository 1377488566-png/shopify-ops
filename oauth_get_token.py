"""OAuth 换取 Shopify Admin API access token（一次性脚本）。

用法：
    set SHOPIFY_SHOP=lizy-mujpt44h.myshopify.com
    set SHOPIFY_CLIENT_ID=xxx
    set SHOPIFY_CLIENT_SECRET=shpss_xxx
    python oauth_get_token.py

流程：
    1. 本地起一个 http 服务监听 127.0.0.1:3000
    2. 打印授权 URL，你在浏览器打开并点「安装/同意」
    3. Shopify 带 ?code=... 回调到 http://127.0.0.1:3000/auth/callback
    4. 脚本用 code 换 access token，写入 .env
"""
from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import os
import secrets
import socketserver
import sys
import urllib.parse
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
PORT = 3000
# 回址必须与 Dev Dashboard 里「允许的重定向 URL」完全一致：
#   http://127.0.0.1:3000/auth/callback
# 不读环境变量，避免 shell 里残留旧值把端口/协议写错。
REDIRECT_URI = f"http://127.0.0.1:{PORT}/auth/callback"
SCOPES = "read_orders,read_customers,read_products"

_issued_state: str = ""


def fail(msg: str) -> None:
    print(f"\n[失败] {msg}\n", file=sys.stderr)
    sys.exit(1)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        print(f"  [http] {fmt % args}")

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)

        if parsed.path != "/auth/callback":
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"not found")
            return

        # 浏览器可能先发一个预检/探测请求到根路径，收到非 callback 路径说明用户已经
        # 被跳转到本机但路径不对，打一行日志方便排查。
        print(f"  [收到的路径] {parsed.path}")

        if "error" in qs:
            self._reply(f"授权被拒绝：{qs['error'][0]}", 200)
            fail(f"Shopify 返回错误：{qs['error'][0]}")

        code = (qs.get("code") or [""])[0]
        state = (qs.get("state") or [""])[0]
        shop = (qs.get("shop") or [""])[0]

        if not code:
            self._reply("没有拿到 code", 400)
            fail("回调里没有 code 参数")
        if state != _issued_state:
            self._reply("state 校验失败", 400)
            fail("state 不匹配——可能是被伪造的回调，已中止")

        print(f"\n[1/3] 拿到 code，长度 {len(code)}，shop={shop}")

        shop_domain = os.getenv("SHOPIFY_SHOP", "").strip() or shop
        token = exchange_code(shop_domain, code)

        self._reply("授权成功，token 已写入 .env，可以关闭此页面了。", 200)
        print("\n[3/3] 完成，3 秒后退出")
        raise SystemExit(0)

    def _reply(self, text: str, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            f"<html><body style='font-family:sans-serif;padding:40px'>"
            f"<h2>{text}</h2></body></html>".encode("utf-8")
        )


def exchange_code(shop_domain: str, code: str) -> str:
    client_id = os.getenv("SHOPIFY_CLIENT_ID", "").strip()
    client_secret = os.getenv("SHOPIFY_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        fail("缺少 SHOPIFY_CLIENT_ID 或 SHOPIFY_CLIENT_SECRET 环境变量")

    url = f"https://{shop_domain}/admin/oauth/access_token"
    payload = {
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
    }
    print(f"[2/3] 正在向 {shop_domain} 换取 access token ...")
    resp = requests.post(url, json=payload, timeout=(10, 30))

    if resp.status_code != 200:
        fail(f"换取 token 失败 HTTP {resp.status_code}\n{resp.text[:800]}")

    data = resp.json()
    token = data.get("access_token", "")
    if not token:
        fail(f"响应里没有 access_token：{json.dumps(data, ensure_ascii=False)[:500]}")

    write_env(token, shop_domain, ",".join(data.get("scope", "").split(",")))
    print(f"\n  token 前缀：{token[:10]}…  长度 {len(token)}")
    print(f"  授权范围：{data.get('scope', '')}")
    return token


def write_env(token: str, shop_domain: str, scope: str) -> None:
    lines: list[str] = []
    if ENV_FILE.is_file():
        kept: list[str] = []
        skip = {"SHOPIFY_SHOP", "SHOPIFY_ACCESS_TOKEN", "MOCK"}
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            key = line.split("=", 1)[0].strip()
            if key in skip:
                continue
            kept.append(line)
        lines = kept

    lines.append(f"SHOPIFY_SHOP={shop_domain}")
    lines.append(f"SHOPIFY_ACCESS_TOKEN={token}")
    lines.append("SHOPIFY_API_VERSION=2024-07")
    lines.append("MOCK=false")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"  已写入 {ENV_FILE}（MOCK=false，真实模式）")


def build_auth_url(shop_domain: str) -> str:
    client_id = os.getenv("SHOPIFY_CLIENT_ID", "").strip()
    if not client_id:
        fail("缺少 SHOPIFY_CLIENT_ID 环境变量")
    return (
        f"https://{shop_domain}/admin/oauth/authorize?"
        + urllib.parse.urlencode(
            {
                "client_id": client_id,
                "scope": SCOPES,
                "redirect_uri": REDIRECT_URI,
                "state": _issued_state,
            }
        )
    )


def main() -> None:
    global _issued_state

    shop_domain = os.getenv("SHOPIFY_SHOP", "").strip()
    if not shop_domain:
        fail("请先设置 SHOPIFY_SHOP，例如：lizy-mujpt44h.myshopify.com")
    if not shop_domain.endswith(".myshopify.com"):
        shop_domain += ".myshopify.com"

    _issued_state = secrets.token_urlsafe(24)
    auth_url = build_auth_url(shop_domain)

    print("=" * 70)
    print("Shopify OAuth 授权")
    print("=" * 70)
    print(f"店铺       ：{shop_domain}")
    print(f"回调地址   ：{REDIRECT_URI}")
    print(f"申请权限   ：{SCOPES}")
    print()
    print("★ 请在浏览器打开下面这个链接，点了「安装」之后会自动回调：")
    print()
    print(auth_url)
    print()
    print("=" * 70)
    print(f"本地服务已启动，等待回调。浏览器跳转时如果打不开页面没关系，"
          f"只要这里打印出 [1/3] 就说明 code 拿到了。")
    print(f"监听：http://127.0.0.1:{PORT}/auth/callback")

    with socketserver.TCPServer(("127.0.0.1", PORT), Handler) as httpd:
        httpd.serve_forever()


if __name__ == "__main__":
    main()
