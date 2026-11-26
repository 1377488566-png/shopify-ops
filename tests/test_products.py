"""商品模块测试：健康检查规则 + 图表聚合 + 同步幂等。

为什么单独一个文件：
    原来的 test_smoke.py 只覆盖订单/邮件/webhook，商品模块是后加的，
    而健康检查里全是「漏了就赔钱」的业务规则（缺 SKU、超卖、无图），
    这些规则必须有测试钉住，否则改一行 SQL 就可能静默失效。

运行（项目根目录）：
    python -m unittest tests.test_products -v
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from db import connect, init_db
from webapp.server import _chart_data, _product_health


def _conn() -> sqlite3.Connection:
    """建一个内存/临时库，表结构走真实的 init_db，不手写 DDL。"""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    conn = connect(tmp.name)
    init_db(conn)
    return conn


def _add_product(conn, pid, title, status="ACTIVE", image_count=1,
                 product_type="Snowboard", vendor="Test"):
    conn.execute(
        """
        INSERT INTO products (id, gid, title, status, product_type, vendor,
                              image_count, featured_image, online_store_url, synced_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, '2026-11-26T00:00:00Z')
        """,
        (pid, "gid://shopify/Product/%d" % pid, title, status,
         product_type, vendor, image_count),
    )


def _add_variant(conn, vid, pid, title="Default Title", sku=None, price=100.0,
                 compare_at_price=None, qty=10, tracked=1, policy="DENY"):
    conn.execute(
        """
        INSERT INTO variants (id, gid, product_id, title, display_name, sku,
                              barcode, price, compare_at_price, inventory_quantity,
                              inventory_policy, tracked, weight, weight_unit, synced_at)
        VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, NULL, NULL, '2026-11-26T00:00:00Z')
        """,
        (vid, "gid://shopify/ProductVariant/%d" % vid, pid, title, title,
         sku, price, compare_at_price, qty, policy, tracked),
    )


class TestProductHealth(unittest.TestCase):
    """六个检查项，每条规则单独钉住。"""

    def setUp(self) -> None:
        self.conn = _conn()
        self.addCleanup(self.conn.close)

    def _kinds(self, data):
        return [i["kind"] for i in data["issues"]]

    def test_clean_product_has_no_issues(self) -> None:
        """完全合规的商品不应该被报任何问题（防误报）。"""
        _add_product(self.conn, 1, "Good Board", image_count=3)
        _add_variant(self.conn, 11, 1, sku="GB-001", price=100.0, qty=50)
        data = _product_health(self.conn)
        self.assertEqual(data["issues"], [], "合规商品不该有问题")
        self.assertEqual(data["summary"]["high"], 0)

    def test_out_of_stock_still_active(self) -> None:
        """库存 0 但仍在售 —— 高危，顾客下单即缺货。"""
        _add_product(self.conn, 2, "Empty Board")
        _add_variant(self.conn, 21, 2, sku="EB-1", qty=0)
        data = _product_health(self.conn)
        self.assertIn("库存耗尽仍在售", self._kinds(data))
        self.assertEqual(data["summary"]["high"], 1)

    def test_negative_stock_is_medium(self) -> None:
        """负库存（数据异常）按中危处理，与 0 库存区分开。"""
        _add_product(self.conn, 3, "Neg Board")
        _add_variant(self.conn, 31, 3, sku="NB-1", qty=-1)
        data = _product_health(self.conn)
        self.assertIn("库存耗尽仍在售", self._kinds(data))
        self.assertEqual(data["summary"]["medium"], 1)

    def test_untracked_inventory_is_high_risk(self) -> None:
        """关闭库存追踪 = 超卖风险，这是高危。"""
        _add_product(self.conn, 4, "Untracked Board")
        _add_variant(self.conn, 41, 4, sku="UB-1", qty=10, tracked=0)
        data = _product_health(self.conn)
        self.assertIn("库存不追踪（超卖风险）", self._kinds(data))

    def test_active_without_image(self) -> None:
        """上架但 0 张图 —— 转化率杀手。"""
        _add_product(self.conn, 5, "No Image Board", image_count=0)
        _add_variant(self.conn, 51, 5, sku="NI-1", qty=10)
        data = _product_health(self.conn)
        self.assertIn("上架商品无图片", self._kinds(data))

    def test_multi_variant_missing_sku(self) -> None:
        """多变体全缺 SKU 报高危，单变体缺 SKU 只报提示。"""
        _add_product(self.conn, 6, "Multi SKU Board")
        _add_variant(self.conn, 61, 6, title="Red", sku=None)
        _add_variant(self.conn, 62, 6, title="Blue", sku="")
        _add_product(self.conn, 7, "Single SKU Board")
        _add_variant(self.conn, 71, 7, sku=None)

        data = _product_health(self.conn)
        kinds = self._kinds(data)
        self.assertIn("多变体商品全部缺 SKU", kinds)
        self.assertIn("单变体无 SKU", kinds)

    def test_compare_at_price_reversed(self) -> None:
        """对比价 ≤ 现价 —— 折扣逻辑填反了。"""
        _add_product(self.conn, 8, "Bad Compare Board")
        _add_variant(self.conn, 81, 8, sku="BC-1", price=100.0, compare_at_price=80.0)
        data = _product_health(self.conn)
        self.assertIn("对比价逻辑异常", self._kinds(data))

    def test_normal_compare_at_price_is_fine(self) -> None:
        """对比价高于现价是正常打折，不该报问题。"""
        _add_product(self.conn, 9, "Good Compare Board")
        _add_variant(self.conn, 91, 9, sku="GC-1", price=80.0, compare_at_price=100.0)
        data = _product_health(self.conn)
        self.assertNotIn("对比价逻辑异常", self._kinds(data))

    def test_archived_with_stock(self) -> None:
        """归档商品还占着库存 —— 提示级。"""
        _add_product(self.conn, 10, "Archived Board", status="ARCHIVED")
        _add_variant(self.conn, 101, 10, sku="AR-1", qty=30)
        data = _product_health(self.conn)
        self.assertIn("ARCHIVED 商品仍有库存", self._kinds(data))

    def test_inactive_products_skip_stock_checks(self) -> None:
        """草稿/归档商品库存为 0 时，不该报「库存耗尽仍在售」——那是给在售商品用的。"""
        _add_product(self.conn, 11, "Draft Empty", status="DRAFT")
        _add_variant(self.conn, 111, 11, sku="DE-1", qty=0)
        data = _product_health(self.conn)
        self.assertNotIn("库存耗尽仍在售", self._kinds(data))

    def test_issue_sort_order(self) -> None:
        """问题清单必须按 高危 → 中危 → 提示 排序，否则第一屏看不到最要紧的。"""
        _add_product(self.conn, 12, "Mixed Board", image_count=0)
        _add_variant(self.conn, 121, 12, sku=None, price=100.0, compare_at_price=50.0, qty=0)
        data = _product_health(self.conn)
        rank = {"high": 0, "medium": 1, "low": 2}
        sev = [rank[i["severity"]] for i in data["issues"]]
        self.assertEqual(sev, sorted(sev), "应按严重程度升序排列")

    def test_summary_counts_match_issues(self) -> None:
        """概览里的 high/medium/low 计数必须和问题清单一致。"""
        _add_product(self.conn, 13, "Board A", image_count=0)
        _add_variant(self.conn, 131, 13, sku="A-1", qty=0)
        _add_product(self.conn, 14, "Board B")
        _add_variant(self.conn, 141, 14, sku="B-1", price=100.0, compare_at_price=90.0)

        data = _product_health(self.conn)
        s = data["summary"]
        for sev in ("high", "medium", "low"):
            expected = sum(1 for i in data["issues"] if i["severity"] == sev)
            self.assertEqual(s[sev], expected, "%s 计数与清单不符" % sev)


class TestChartData(unittest.TestCase):
    """图表聚合：这些数字会直接画给面试官看，算错就是自曝。"""

    def setUp(self) -> None:
        self.conn = _conn()
        self.addCleanup(self.conn.close)

    def test_price_buckets_cover_all_variants(self) -> None:
        """所有变体都要落进某个价格档，不能丢。"""
        _add_product(self.conn, 20, "P 20")
        for i, price in enumerate([10, 50, 200, 500, 800, 2000]):
            _add_variant(self.conn, 200 + i, 20, sku="P20-%d" % i, price=price)

        data = _chart_data(self.conn)
        total = sum(b["count"] for b in data["price_dist"])
        self.assertEqual(total, 6, "6 个变体应全部落档")

    def test_price_bucket_boundaries(self) -> None:
        """档位边界：25 应落在 $25-100，不是 $0-25（左闭右开）。"""
        _add_product(self.conn, 21, "P 21")
        _add_variant(self.conn, 210, 21, sku="P21-1", price=25.0)
        data = _chart_data(self.conn)
        buckets = {b["label"]: b["count"] for b in data["price_dist"]}
        self.assertEqual(buckets["$25-100"], 1)
        self.assertEqual(buckets["$0-25"], 0)

    def test_inventory_summed_per_product(self) -> None:
        """库存按商品汇总，不是按变体各算一条。"""
        _add_product(self.conn, 22, "P 22")
        _add_variant(self.conn, 220, 22, title="A", sku="P22-A", qty=10)
        _add_variant(self.conn, 221, 22, title="B", sku="P22-B", qty=15)

        data = _chart_data(self.conn)
        row = next(r for r in data["inventory"] if r["label"] == "P 22")
        self.assertEqual(row["stock"], 25)

    def test_inventory_risk_flag(self) -> None:
        """有变体缺货的商品要标 risk，方便图表标红。"""
        _add_product(self.conn, 23, "Risky")
        _add_variant(self.conn, 230, 23, sku="R-1", qty=0)
        _add_product(self.conn, 24, "Healthy")
        _add_variant(self.conn, 240, 24, sku="H-1", qty=100)

        data = _chart_data(self.conn)
        by_label = {r["label"]: r for r in data["inventory"]}
        self.assertTrue(by_label["Risky"]["risk"])
        self.assertFalse(by_label["Healthy"]["risk"])

    def test_empty_db_does_not_crash(self) -> None:
        """空库必须返回空列表而不是抛异常（新部署的站点就是空库）。"""
        data = _chart_data(self.conn)
        self.assertEqual(data["inventory"], [])
        self.assertEqual(sum(b["count"] for b in data["price_dist"]), 0)


class TestProductSyncIdempotent(unittest.TestCase):
    """同步幂等：重复同步不能产生重复行。

    注意：这里必须在同一个事务里连续写两遍，且在中间 commit，
    才能真实模拟「跑两次同步」的场景。用 INSERT 撞主键抛异常
    并不能证明幂等，只能证明唯一约束存在。
    """

    def test_upsert_twice_keeps_counts(self) -> None:
        conn = _conn()
        self.addCleanup(conn.close)

        upsert_product = (
            "INSERT INTO products (id, gid, title, status, product_type, vendor, "
            "image_count, featured_image, online_store_url, synced_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "title = excluded.title, status = excluded.status, synced_at = excluded.synced_at"
        )
        upsert_variant = (
            "INSERT INTO variants (id, gid, product_id, title, display_name, sku, "
            "barcode, price, compare_at_price, inventory_quantity, inventory_policy, "
            "tracked, weight, weight_unit, synced_at) "
            "VALUES (?, ?, ?, ?, ?, ?, NULL, ?, NULL, ?, ?, ?, NULL, NULL, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "sku = excluded.sku, inventory_quantity = excluded.inventory_quantity, "
            "synced_at = excluded.synced_at"
        )

        def push(title: str, qty: int, ts: str) -> None:
            conn.execute(upsert_product, (30, "gid://p/30", title, "ACTIVE",
                                          "Snowboard", "Test", 1, ts))
            conn.execute(upsert_variant, (300, "gid://v/300", 30, "Default Title",
                                          "Default Title", "S-1", 100.0, qty, "DENY", 1, ts))
            conn.commit()

        push("Sync Board", 10, "2026-11-26T00:00:00Z")
        n1_p = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        n1_v = conn.execute("SELECT COUNT(*) FROM variants").fetchone()[0]

        # 第二遍：同名同 id，只改库存和标题，模拟店铺侧变动后重新同步
        push("Sync Board v2", 7, "2026-11-26T01:00:00Z")
        n2_p = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        n2_v = conn.execute("SELECT COUNT(*) FROM variants").fetchone()[0]

        self.assertEqual(n1_p, n2_p, "重复同步不应增加商品行数")
        self.assertEqual(n1_v, n2_v, "重复同步不应增加变体行数")

        # 幂等不仅看行数，还要看内容确实被更新了（不是被忽略）
        title = conn.execute("SELECT title FROM products WHERE id = 30").fetchone()[0]
        qty = conn.execute("SELECT inventory_quantity FROM variants WHERE id = 300").fetchone()[0]
        self.assertEqual(title, "Sync Board v2", "UPSERT 应更新标题")
        self.assertEqual(qty, 7, "UPSERT 应更新库存")


if __name__ == "__main__":
    unittest.main(verbosity=2)
