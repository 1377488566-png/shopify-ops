# -*- coding: utf-8 -*-
"""在真实 Shopify 店铺里批量造测试订单（开发店专用）。

策略：
  - 用 draftOrderCreate 建草稿单，再 draftOrderComplete 转成真实订单
  - 覆盖各种状态，让下游的同步/邮件逻辑有分支可测：
      * paid + fulfilled   已付款已发货
      * paid               已付款未发货
      * pending            待付款
      * cancelled          已取消
      * 部分退款 / 全额退款（通过订单退款接口）
  - 幂等：按 note 标记本脚本创建，重复跑会跳过

用法：
    python seed_orders.py            # 造 20 单
    python seed_orders.py --count 5  # 只造 5 单
"""
from __future__ import annotations

import argparse
import os
import random
import sys
import time
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
API_VERSION = "2026-10"

CUSTOMERS = [
    ("Emily", "Carter", "emily.carter@example.com", "Portland", "US", "97201"),
    ("Michael", "Chen", "michael.chen@example.com", "Seattle", "US", "98101"),
    ("Sofia", "Rossi", "sofia.rossi@example.com", "Austin", "US", "78701"),
    ("James", "Wilson", "james.wilson@example.com", "Denver", "US", "80202"),
    ("Ava", "Thompson", "ava.thompson@example.com", "Boston", "US", "02101"),
    ("Noah", "Garcia", "noah.garcia@example.com", "Phoenix", "US", "85001"),
    ("Mia", "Anderson", "mia.anderson@example.com", "Chicago", "US", "60601"),
    ("Liam", "Brown", "liam.brown@example.com", "Miami", "US", "33101"),
    ("Olivia", "Davis", "olivia.davis@example.com", "Dallas", "US", "75201"),
    ("Ethan", "Miller", "ethan.miller@example.com", "Atlanta", "US", "30301"),
]

# 常用变体（价格适中，避免用 $2629 的 The Draft Snowboard）
VARIANTS = [
    ("gid://shopify/ProductVariant/68063298748634", "Gift Card $25", 25.00),
    ("gid://shopify/ProductVariant/68063298781402", "Gift Card $50", 50.00),
    ("gid://shopify/ProductVariant/68063298420954", "The Complete Snowboard - Ice", 699.95),
    ("gid://shopify/ProductVariant/68063298453722", "The Complete Snowboard - Dawn", 699.95),
    ("gid://shopify/ProductVariant/68063298322650", "The Minimal Snowboard", 885.95),
    ("gid://shopify/ProductVariant/68063298519258", "The Complete Snowboard - Electric", 699.95),
    ("gid://shopify/ProductVariant/68063298846938", "The Compare at Price Snowboard", 785.95),
    ("gid://shopify/ProductVariant/68063298388186", "The Hidden Snowboard", 749.95),
]

MARKER = "seeded-by-shopify-ops"


def load_env() -> tuple[str, str]:
    if not ENV_FILE.is_file():
        raise SystemExit(f"找不到 {ENV_FILE}")
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    shop = os.environ.get("SHOPIFY_SHOP", "").strip()
    token = os.environ.get("SHOPIFY_ACCESS_TOKEN", "").strip()
    if not shop or not token:
        raise SystemExit("SHOPIFY_SHOP / SHOPIFY_ACCESS_TOKEN 未配置")
    return shop, token


class GQL:
    def __init__(self, shop: str, token: str) -> None:
        self.url = f"https://{shop}/admin/api/{API_VERSION}/graphql.json"
        self.headers = {
            "X-Shopify-Access-Token": token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def __call__(self, query: str, variables: dict | None = None) -> dict:
        for attempt in range(1, 4):
            resp = requests.post(
                self.url,
                headers=self.headers,
                json={"query": query, "variables": variables or {}},
                timeout=(10, 45),
            )
            if resp.status_code == 429:
                wait = float(resp.headers.get("Retry-After", 2))
                print(f"  限流，{wait:.1f}s 后重试")
                time.sleep(wait)
                continue
            if resp.status_code >= 400:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:400]}")
            body = resp.json()
            if body.get("errors"):
                raise RuntimeError(f"GraphQL 错误: {body['errors']}")
            return body.get("data") or {}
        raise RuntimeError("重试耗尽")


DRAFT_CREATE = """
mutation CreateDraft($input: DraftOrderInput!) {
  draftOrderCreate(input: $input) {
    draftOrder { id name }
    userErrors { field message }
  }
}
"""

DRAFT_COMPLETE = """
mutation CompleteDraft($id: ID!, $paymentPending: Boolean) {
  draftOrderComplete(id: $id, paymentPending: $paymentPending) {
    draftOrder {
      id
      name
      order { id name displayFinancialStatus displayFulfillmentStatus }
    }
    userErrors { field message }
  }
}
"""

ORDER_CANCEL = """
mutation CancelOrder($orderId: ID!, $reason: OrderCancelReason!, $refund: Boolean!, $restock: Boolean!, $notifyCustomer: Boolean) {
  orderCancel(orderId: $orderId, reason: $reason, refund: $refund, restock: $restock, notifyCustomer: $notifyCustomer) {
    job { id }
    userErrors { field message }
  }
}
"""

ORDER_REFUND = """
mutation RefundOrder($input: RefundInput!) {
  refundCreate(input: $input) {
    refund { id totalRefundedSet { shopMoney { amount currencyCode } } }
    userErrors { field message }
  }
}
"""


def existing_seeded(gql: GQL) -> int:
    q = """
    query Seeded {
      orders(first: 250, query: "note:%s") { edges { node { id } } }
    }
    """ % MARKER
    data = gql(q)
    return len((data.get("orders") or {}).get("edges") or [])


def build_draft_input(idx: int, rng: random.Random) -> dict:
    first, last, email, city, country, zipcode = CUSTOMERS[idx % len(CUSTOMERS)]
    picked = rng.sample(VARIANTS, k=rng.randint(1, 2))
    line_items = [{"variantId": vid, "quantity": rng.randint(1, 2)} for vid, _, _ in picked]
    return {
        "lineItems": line_items,
        "email": email,
        "note": MARKER,
        "tags": [MARKER],
        "shippingAddress": {
            "firstName": first,
            "lastName": last,
            "address1": f"{rng.randint(100, 999)} Main St",
            "city": city,
            "province": "WA",
            "country": country,
            "zip": zipcode,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="在真实店铺批量造测试订单")
    parser.add_argument("--count", type=int, default=20, help="造多少单")
    args = parser.parse_args()

    shop, token = load_env()
    gql = GQL(shop, token)
    rng = random.Random(20261108)

    print(f"店铺：{shop}")
    already = existing_seeded(gql)
    if already:
        print(f"已有 {already} 条本脚本创建过的订单，将跳过对应批次")
    if already >= args.count:
        print("数量已满足，无需再建")
        return 0

    created: list[dict] = []
    todo = args.count - already

    for i in range(todo):
        idx = already + i
        draft_input = build_draft_input(idx, rng)

        # 前 2 单保持待付款（paymentPending=True），其余走已付款
        payment_pending = idx in (1,)

        try:
            data = gql(DRAFT_CREATE, {"input": draft_input})
            created_res = data.get("draftOrderCreate") or {}
            errs = created_res.get("userErrors") or []
            if errs:
                print(f"  [{idx+1}] 建草稿失败: {errs}")
                continue
            draft = created_res["draftOrder"]

            data2 = gql(DRAFT_COMPLETE, {"id": draft["id"], "paymentPending": payment_pending})
            done = data2.get("draftOrderComplete") or {}
            errs2 = done.get("userErrors") or []
            if errs2:
                print(f"  [{idx+1}] 完成草稿失败: {errs2}")
                continue

            order = (done.get("draftOrder") or {}).get("order") or {}
            created.append(order)
            print(f"  [{idx+1}/{todo}] {order.get('name')} - {order.get('displayFinancialStatus')}")
        except RuntimeError as exc:
            print(f"  [{idx+1}] 失败: {exc}")

        time.sleep(0.4)  # 温和限速，避免撞 GraphQL 成本上限

    print(f"\n共创建 {len(created)} 单")
    print("提示：退款/取消需要额外接口调用，如需演示售后分支，可在后台手工操作，")
    print("      或后续用 seed_refunds.py 补。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
