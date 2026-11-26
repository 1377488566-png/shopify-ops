# -*- coding: utf-8 -*-
"""商品与变体同步：从真实 Shopify 店铺拉商品数据，落进本地 SQLite。

为什么单独写这个模块（而不是塞进 sync.py）：
  1. Shopify 对未审核应用限制订单接口（protected customer data），
     但商品接口 read_products 完全开放，这是当前唯一能拿到的真实业务数据；
  2. 商品数据的结构（商品 → 变体 → 库存）跟订单完全不同，混在一起会互相拖累；
  3. 订单同步的逻辑保持原样不动，将来审核通过随时能接上。

同步的东西：
  - 商品：id / 标题 / handle / 状态 / 供应商 / 类型 / 创建时间 / 更新时间
  - 变体：id / SKU / 价格 / 对比价 / 库存数量 / 库存策略 / 重量

幂等：按商品 id / 变体 id UPSERT，重复跑不会产生重复行。
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from typing import Any, Iterable

import requests

from config import Config, setup_logging

log = setup_logging("products")

#: Shopify GraphQL 单页上限
PAGE_SIZE = 100

PRODUCTS_QUERY = """
query ProductsPage($first: Int!, $after: String) {
  products(first: $first, after: $after, sortKey: UPDATED_AT) {
    edges {
      cursor
      node {
        id
        legacyResourceId
        title
        handle
        status
        vendor
        productType
        createdAt
        updatedAt
        descriptionHtml
        onlineStoreUrl
        featuredImage { url altText }
        images(first: 10) { edges { node { url altText } } }
        variants(first: 100) {
          edges {
            node {
              id
              legacyResourceId
              title
              displayName
              sku
              barcode
              price
              compareAtPrice
              inventoryQuantity
              inventoryPolicy
              inventoryItem {
                tracked
                measurement { weight { value unit } }
              }
            }
          }
        }
      }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""


class ShopifyError(RuntimeError):
    """调用 Shopify 出错。"""


class ProductClient:
    """只管商品读取的轻量客户端。"""

    def __init__(self, config: Config, *, timeout: tuple[int, int] = (10, 45)) -> None:
        self.config = config
        self.timeout = timeout
        self.url = (
            f"https://{config.shop}/admin/api/{config.api_version}/graphql.json"
        )
        self.headers = {
            "X-Shopify-Access-Token": config.access_token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _post(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(1, 4):
            try:
                resp = requests.post(
                    self.url,
                    headers=self.headers,
                    json={"query": query, "variables": variables},
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                last_error = exc
                log.warning("第 %d 次请求失败：%s", attempt, exc)
                continue

            if resp.status_code == 429:
                wait = float(resp.headers.get("Retry-After", 2))
                log.warning("被限流，%.1fs 后重试", wait)
                import time

                time.sleep(wait)
                continue

            if resp.status_code >= 400:
                raise ShopifyError(f"HTTP {resp.status_code}：{resp.text[:300]}")

            body = resp.json()
            if body.get("errors"):
                raise ShopifyError(f"GraphQL 错误：{body['errors']}")
            return body.get("data") or {}

        raise ShopifyError(f"重试 3 次仍失败：{last_error}")

    def iter_products(self) -> Iterable[list[dict[str, Any]]]:
        """按页产出商品列表（原始 GraphQL 节点）。"""
        cursor: str | None = None
        page = 0
        while True:
            page += 1
            data = self._post(PRODUCTS_QUERY, {"first": PAGE_SIZE, "after": cursor})
            block = data.get("products") or {}
            edges = block.get("edges") or []
            nodes = [e.get("node") or {} for e in edges]
            log.info("商品第 %d 页，%d 个", page, len(nodes))
            if nodes:
                yield nodes

            info = block.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                break
            cursor = info.get("endCursor")
            if not cursor:
                break


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def flatten_product(node: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把 GraphQL 商品节点拆成 (商品行, 变体行列表)。"""
    images = [
        (e.get("node") or {}).get("url")
        for e in ((node.get("images") or {}).get("edges") or [])
    ]
    featured = (node.get("featuredImage") or {}).get("url")

    legacy = node.get("legacyResourceId")
    try:
        pid = int(legacy) if legacy is not None else node.get("id")
    except (TypeError, ValueError):
        pid = node.get("id")

    product = {
        "id": pid,
        "gid": node.get("id"),
        "title": node.get("title"),
        "handle": node.get("handle"),
        "status": (node.get("status") or "").upper() or None,
        "vendor": node.get("vendor"),
        "product_type": node.get("productType"),
        "created_at": node.get("createdAt"),
        "updated_at": node.get("updatedAt"),
        "description_html": node.get("descriptionHtml"),
        "online_store_url": node.get("onlineStoreUrl"),
        "featured_image": featured,
        "image_count": len([u for u in images if u]),
        "images_json": images,
    }

    variants: list[dict[str, Any]] = []
    for edge in ((node.get("variants") or {}).get("edges") or []):
        v = edge.get("node") or {}
        vlegacy = v.get("legacyResourceId")
        try:
            vid = int(vlegacy) if vlegacy is not None else v.get("id")
        except (TypeError, ValueError):
            vid = v.get("id")

        inventory_item = v.get("inventoryItem") or {}
        measurement = ((inventory_item.get("measurement") or {}).get("weight") or {})
        variants.append(
            {
                "id": vid,
                "gid": v.get("id"),
                "product_id": pid,
                "title": v.get("title"),
                "display_name": v.get("displayName"),
                "sku": v.get("sku"),
                "barcode": v.get("barcode"),
                "price": _to_float(v.get("price")),
                "compare_at_price": _to_float(v.get("compareAtPrice")),
                "inventory_quantity": v.get("inventoryQuantity"),
                "inventory_policy": v.get("inventoryPolicy"),
                "tracked": 1 if inventory_item.get("tracked") else 0,
                "weight": _to_float(measurement.get("value")),
                "weight_unit": measurement.get("unit"),
            }
        )

    return product, variants


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def run_products_sync(config: Config, *, conn: Any) -> dict[str, Any]:
    """执行一次商品同步。返回统计摘要。"""
    started = _utc_now()
    log.info("开始同步商品｜%s", config.describe())

    client = ProductClient(config)
    total_products = 0
    total_variants = 0

    for batch in client.iter_products():
        for node in batch:
            product, variants = flatten_product(node)
            _upsert_product(conn, product)
            for variant in variants:
                _upsert_variant(conn, variant)
            total_products += 1
            total_variants += len(variants)
        conn.commit()

    finished = _utc_now()
    log.info(
        "商品同步完成｜商品 %d 个｜变体 %d 个｜耗时 %s → %s",
        total_products,
        total_variants,
        started,
        finished,
    )
    return {
        "products": total_products,
        "variants": total_variants,
        "started_at": started,
        "finished_at": finished,
    }


def _upsert_product(conn: Any, p: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO products (
            id, gid, title, handle, status, vendor, product_type,
            created_at, updated_at, description_html, online_store_url,
            featured_image, image_count, images_json, synced_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            gid=excluded.gid,
            title=excluded.title,
            handle=excluded.handle,
            status=excluded.status,
            vendor=excluded.vendor,
            product_type=excluded.product_type,
            created_at=excluded.created_at,
            updated_at=excluded.updated_at,
            description_html=excluded.description_html,
            online_store_url=excluded.online_store_url,
            featured_image=excluded.featured_image,
            image_count=excluded.image_count,
            images_json=excluded.images_json,
            synced_at=excluded.synced_at
        """,
        (
            p["id"], p["gid"], p["title"], p["handle"], p["status"], p["vendor"],
            p["product_type"], p["created_at"], p["updated_at"], p["description_html"],
            p["online_store_url"], p["featured_image"], p["image_count"],
            str(p["images_json"]), _utc_now(),
        ),
    )


def _upsert_variant(conn: Any, v: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO variants (
            id, gid, product_id, title, display_name, sku, barcode,
            price, compare_at_price, inventory_quantity, inventory_policy,
            tracked, weight, weight_unit, synced_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            gid=excluded.gid,
            product_id=excluded.product_id,
            title=excluded.title,
            display_name=excluded.display_name,
            sku=excluded.sku,
            barcode=excluded.barcode,
            price=excluded.price,
            compare_at_price=excluded.compare_at_price,
            inventory_quantity=excluded.inventory_quantity,
            inventory_policy=excluded.inventory_policy,
            tracked=excluded.tracked,
            weight=excluded.weight,
            weight_unit=excluded.weight_unit,
            synced_at=excluded.synced_at
        """,
        (
            v["id"], v["gid"], v["product_id"], v["title"], v["display_name"],
            v["sku"], v["barcode"], v["price"], v["compare_at_price"],
            v["inventory_quantity"], v["inventory_policy"], v["tracked"],
            v["weight"], v["weight_unit"], _utc_now(),
        ),
    )


def main() -> int:
    """命令行入口：python sync_products.py"""
    from db import connect, init_db

    config = Config.from_env()
    if config.is_mock:
        print("当前是 mock 模式，商品同步只对真实店铺有效。请检查 .env")
        return 1

    conn = connect(config.db_path)
    try:
        init_db(conn)
        result = run_products_sync(config, conn=conn)
    finally:
        conn.close()

    print(f"\n商品：{result['products']} 个")
    print(f"变体：{result['variants']} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
