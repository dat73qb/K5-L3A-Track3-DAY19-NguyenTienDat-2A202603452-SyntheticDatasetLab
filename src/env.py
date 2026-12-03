"""
Mini E-Commerce SQLite Environment for LAB 19 (Text-to-SQL).

Provides:
- reset(seed): builds two independent deterministic SQLite databases
  (primary and shadow) with the same schema but different data, to prevent
  hardcoding answers.
- get_schema_ddl(): returns the CREATE TABLE schema shown to the model.
- TASKS: list of SQL tasks with natural-language prompts, difficulty,
  edge-case notes, and reference SQL queries.
"""

from __future__ import annotations

import random
import sqlite3
from dataclasses import dataclass
from typing import List, Tuple

SCHEMA_DDL = """
CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    tier TEXT NOT NULL, -- 'free', 'silver', 'gold'
    signup_date TEXT NOT NULL
);

CREATE TABLE products (
    product_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL, -- 'electronics', 'books', 'home', 'clothing'
    price INTEGER NOT NULL,
    cost INTEGER NOT NULL
);

CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    order_date TEXT NOT NULL,
    status TEXT NOT NULL, -- 'completed', 'cancelled', 'pending'
    discount_pct INTEGER, -- 0, 10, 20, or NULL (treat NULL as 0)
    FOREIGN KEY (customer_id) REFERENCES customers(customer_id)
);

CREATE TABLE order_items (
    item_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(order_id),
    FOREIGN KEY (product_id) REFERENCES products(product_id)
);

CREATE TABLE returns (
    return_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    return_qty INTEGER NOT NULL,
    reason TEXT NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(order_id),
    FOREIGN KEY (product_id) REFERENCES products(product_id)
);
""".strip()


@dataclass(frozen=True)
class SQLTask:
    task_id: str
    difficulty: str  # 'easy', 'medium', 'hard'
    question: str
    ref_sql: str
    order_sensitive: bool = False
    notes: str = ""


TASKS: List[SQLTask] = [
    SQLTask(
        task_id="T01_city_gold_count",
        difficulty="easy",
        question=(
            "Count how many 'gold' tier customers live in each city. "
            "Return columns (city, gold_count) sorted by gold_count DESC, city ASC."
        ),
        ref_sql="""
            SELECT city, COUNT(*) AS gold_count
            FROM customers
            WHERE tier = 'gold'
            GROUP BY city
            ORDER BY gold_count DESC, city ASC
        """,
        order_sensitive=True,
        notes="Basic GROUP BY + multi-column ORDER BY.",
    ),
    SQLTask(
        task_id="T02_unpurchased_products",
        difficulty="medium",
        question=(
            "List all products that have NEVER appeared in any order_items row. "
            "Return (product_id, name, category) sorted by product_id ASC."
        ),
        ref_sql="""
            SELECT p.product_id, p.name, p.category
            FROM products p
            LEFT JOIN order_items oi ON p.product_id = oi.product_id
            WHERE oi.item_id IS NULL
            ORDER BY p.product_id ASC
        """,
        order_sensitive=True,
        notes="LEFT JOIN anti-join for products with zero orders.",
    ),
    SQLTask(
        task_id="T03_customer_completed_orders",
        difficulty="medium",
        question=(
            "For EVERY customer, count their number of 'completed' orders "
            "(include customers with 0 completed orders). "
            "Return (customer_id, name, completed_orders) sorted by completed_orders DESC, customer_id ASC."
        ),
        ref_sql="""
            SELECT c.customer_id, c.name, COUNT(o.order_id) AS completed_orders
            FROM customers c
            LEFT JOIN orders o
                ON c.customer_id = o.customer_id AND o.status = 'completed'
            GROUP BY c.customer_id, c.name
            ORDER BY completed_orders DESC, c.customer_id ASC
        """,
        order_sensitive=True,
        notes="Trap: putting status = 'completed' in WHERE drops 0-order customers.",
    ),
    SQLTask(
        task_id="T04_gross_revenue_after_discount",
        difficulty="medium",
        question=(
            "Calculate total gross revenue (before returns) per product category for 'completed' orders, "
            "after applying each order's discount_pct. "
            "Return (category, ROUND(revenue, 2) AS revenue) sorted by revenue DESC, category ASC."
        ),
        ref_sql="""
            SELECT p.category,
                   ROUND(SUM(oi.quantity * p.price * (100 - COALESCE(o.discount_pct, 0)) / 100.0), 2) AS revenue
            FROM order_items oi
            JOIN orders o ON oi.order_id = o.order_id
            JOIN products p ON oi.product_id = p.product_id
            WHERE o.status = 'completed'
            GROUP BY p.category
            ORDER BY revenue DESC, p.category ASC
        """,
        order_sensitive=True,
        notes="Trap: NULL discount_pct causes NULL multiplication without COALESCE.",
    ),
    SQLTask(
        task_id="T05_consecutive_month_buyers",
        difficulty="hard",
        question=(
            "Find customers who placed at least one 'completed' order in 2 or more consecutive calendar months in 2026 "
            "(e.g., 2026-03 and 2026-04). "
            "Return (customer_id, name) sorted by customer_id ASC."
        ),
        ref_sql="""
            WITH cust_months AS (
                SELECT DISTINCT
                       o.customer_id,
                       CAST(substr(o.order_date, 1, 4) AS INTEGER) * 12
                       + CAST(substr(o.order_date, 6, 2) AS INTEGER) AS ym
                FROM orders o
                WHERE o.status = 'completed'
                  AND o.order_date LIKE '2026-%'
            ),
            with_prev AS (
                SELECT customer_id,
                       ym,
                       LAG(ym) OVER (PARTITION BY customer_id ORDER BY ym) AS prev_ym
                FROM cust_months
            )
            SELECT DISTINCT c.customer_id, c.name
            FROM with_prev wp
            JOIN customers c ON wp.customer_id = c.customer_id
            WHERE wp.ym - wp.prev_ym = 1
            ORDER BY c.customer_id ASC
        """,
        order_sensitive=True,
        notes="Consecutive calendar months in SQLite using LAG + year*12+month.",
    ),
    SQLTask(
        task_id="T06_net_units_sold",
        difficulty="hard",
        question=(
            "For each product that was ordered in at least one 'completed' order, compute total ordered units "
            "in completed orders, total returned units (0 if no returns), and net_units = ordered - returned. "
            "Only include products where net_units > 0. "
            "Return (product_id, name, net_units) sorted by net_units DESC, product_id ASC."
        ),
        ref_sql="""
            WITH ordered AS (
                SELECT oi.product_id, SUM(oi.quantity) AS ordered_qty
                FROM order_items oi
                JOIN orders o ON oi.order_id = o.order_id
                WHERE o.status = 'completed'
                GROUP BY oi.product_id
            ),
            ret AS (
                SELECT r.product_id, SUM(r.return_qty) AS returned_qty
                FROM returns r
                JOIN orders o ON r.order_id = o.order_id
                WHERE o.status = 'completed'
                GROUP BY r.product_id
            )
            SELECT p.product_id,
                   p.name,
                   (ord.ordered_qty - COALESCE(ret.returned_qty, 0)) AS net_units
            FROM ordered ord
            JOIN products p ON ord.product_id = p.product_id
            LEFT JOIN ret ON ord.product_id = ret.product_id
            WHERE (ord.ordered_qty - COALESCE(ret.returned_qty, 0)) > 0
            ORDER BY net_units DESC, p.product_id ASC
        """,
        order_sensitive=True,
        notes="Trap: joining order_items and returns directly causes fan-out duplication!",
    ),
    SQLTask(
        task_id="T07_product_pairs_together",
        difficulty="hard",
        question=(
            "Find pairs of distinct products (p1_id, p2_id) with p1_id < p2_id that were bought together "
            "in the same 'completed' order at least 2 times. "
            "Return (p1_id, p2_id, pair_count) sorted by pair_count DESC, p1_id ASC, p2_id ASC."
        ),
        ref_sql="""
            SELECT oi1.product_id AS p1_id,
                   oi2.product_id AS p2_id,
                   COUNT(DISTINCT oi1.order_id) AS pair_count
            FROM order_items oi1
            JOIN order_items oi2
                ON oi1.order_id = oi2.order_id
               AND oi1.product_id < oi2.product_id
            JOIN orders o ON oi1.order_id = o.order_id
            WHERE o.status = 'completed'
            GROUP BY oi1.product_id, oi2.product_id
            HAVING COUNT(DISTINCT oi1.order_id) >= 2
            ORDER BY pair_count DESC, p1_id ASC, p2_id ASC
        """,
        order_sensitive=True,
        notes="Self-join market-basket pair counting with p1_id < p2_id.",
    ),
    SQLTask(
        task_id="T08_top_product_per_category",
        difficulty="hard",
        question=(
            "For each product category, find the single product with the highest total quantity sold "
            "in 'completed' orders (break ties by smallest product_id). "
            "Return (category, product_id, name, total_qty) sorted by category ASC."
        ),
        ref_sql="""
            WITH prod_sales AS (
                SELECT p.category, p.product_id, p.name, SUM(oi.quantity) AS total_qty
                FROM products p
                JOIN order_items oi ON p.product_id = oi.product_id
                JOIN orders o ON oi.order_id = o.order_id
                WHERE o.status = 'completed'
                GROUP BY p.category, p.product_id, p.name
            ),
            ranked AS (
                SELECT *,
                       ROW_NUMBER() OVER (PARTITION BY category ORDER BY total_qty DESC, product_id ASC) AS rn
                FROM prod_sales
            )
            SELECT category, product_id, name, total_qty
            FROM ranked
            WHERE rn = 1
            ORDER BY category ASC
        """,
        order_sensitive=True,
        notes="Window function ROW_NUMBER() with deterministic tie-breaking.",
    ),
    SQLTask(
        task_id="T09_first_vs_latest_order_delta",
        difficulty="hard",
        question=(
            "For customers with at least 2 'completed' orders, compute the difference in gross order value "
            "(after discount, before returns) between their most recent completed order and their earliest completed order "
            "(break same-date ties by order_id). "
            "Return (customer_id, ROUND(latest_val - first_val, 2) AS delta) sorted by delta DESC, customer_id ASC."
        ),
        ref_sql="""
            WITH order_vals AS (
                SELECT o.order_id,
                       o.customer_id,
                       o.order_date,
                       SUM(oi.quantity * p.price * (100 - COALESCE(o.discount_pct, 0)) / 100.0) AS val
                FROM orders o
                JOIN order_items oi ON o.order_id = oi.order_id
                JOIN products p ON oi.product_id = p.product_id
                WHERE o.status = 'completed'
                GROUP BY o.order_id, o.customer_id, o.order_date
            ),
            ranked AS (
                SELECT customer_id,
                       val,
                       ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY order_date ASC, order_id ASC) AS rn_first,
                       ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY order_date DESC, order_id DESC) AS rn_last,
                       COUNT(*) OVER (PARTITION BY customer_id) AS cnt
                FROM order_vals
            )
            SELECT customer_id,
                   ROUND(
                       MAX(CASE WHEN rn_last = 1 THEN val END) -
                       MAX(CASE WHEN rn_first = 1 THEN val END),
                       2
                   ) AS delta
            FROM ranked
            WHERE cnt >= 2
            GROUP BY customer_id
            ORDER BY delta DESC, customer_id ASC
        """,
        order_sensitive=True,
        notes="Trap: LAST_VALUE default window frame omits following rows unless explicitly bounded.",
    ),
    SQLTask(
        task_id="T10_net_profit_per_tier",
        difficulty="hard",
        question=(
            "Compute net profit per customer tier for 'completed' orders, accounting for returns. "
            "For each item in a completed order, net_qty = quantity - returned_qty (for that order_id and product_id). "
            "Profit per unit = price * (100 - COALESCE(discount_pct, 0)) / 100.0 - cost. "
            "Return (tier, ROUND(SUM(net_qty * profit_per_unit), 2) AS net_profit) "
            "sorted by net_profit DESC, tier ASC."
        ),
        ref_sql="""
            WITH item_ret AS (
                SELECT order_id, product_id, SUM(return_qty) AS ret_qty
                FROM returns
                GROUP BY order_id, product_id
            ),
            line_agg AS (
                SELECT o.customer_id,
                       oi.order_id,
                       oi.product_id,
                       SUM(oi.quantity) AS ord_qty,
                       COALESCE(o.discount_pct, 0) AS disc
                FROM order_items oi
                JOIN orders o ON oi.order_id = o.order_id
                WHERE o.status = 'completed'
                GROUP BY o.customer_id, oi.order_id, oi.product_id, COALESCE(o.discount_pct, 0)
            )
            SELECT c.tier,
                   ROUND(SUM(
                       (la.ord_qty - COALESCE(ir.ret_qty, 0)) *
                       (p.price * (100 - la.disc) / 100.0 - p.cost)
                   ), 2) AS net_profit
            FROM line_agg la
            JOIN customers c ON la.customer_id = c.customer_id
            JOIN products p ON la.product_id = p.product_id
            LEFT JOIN item_ret ir ON la.order_id = ir.order_id AND la.product_id = ir.product_id
            GROUP BY c.tier
            ORDER BY net_profit DESC, c.tier ASC
        """,
        order_sensitive=True,
        notes="Complex net profit calculation combining discount, cost, and per-order-product returns.",
    ),
    SQLTask(
        task_id="T11_never_returned_completed_orders",
        difficulty="medium",
        question=(
            "Count how many 'completed' orders had ZERO returns. "
            "Return a single column (clean_orders_count)."
        ),
        ref_sql="""
            SELECT COUNT(*) AS clean_orders_count
            FROM orders o
            WHERE o.status = 'completed'
              AND NOT EXISTS (
                  SELECT 1 FROM returns r WHERE r.order_id = o.order_id
              )
        """,
        order_sensitive=False,
        notes="NOT EXISTS / LEFT JOIN check on completed orders.",
    ),
    SQLTask(
        task_id="T12_above_city_return_rate",
        difficulty="hard",
        question=(
            "Find customers whose personal item return rate (total returned units / total ordered units in 'completed' orders) "
            "is strictly greater than the overall item return rate of their own city (across completed orders). "
            "Only consider customers with at least 1 completed order item. "
            "Return (customer_id, name, city) sorted by customer_id ASC."
        ),
        ref_sql="""
            WITH cust_ord AS (
                SELECT o.customer_id, SUM(oi.quantity) AS ord_qty
                FROM orders o
                JOIN order_items oi ON o.order_id = oi.order_id
                WHERE o.status = 'completed'
                GROUP BY o.customer_id
            ),
            cust_ret AS (
                SELECT o.customer_id, SUM(r.return_qty) AS ret_qty
                FROM orders o
                JOIN returns r ON o.order_id = r.order_id
                WHERE o.status = 'completed'
                GROUP BY o.customer_id
            ),
            cust_rates AS (
                SELECT c.customer_id,
                       c.name,
                       c.city,
                       co.ord_qty,
                       COALESCE(cr.ret_qty, 0) AS ret_qty,
                       1.0 * COALESCE(cr.ret_qty, 0) / co.ord_qty AS cust_rate
                FROM cust_ord co
                JOIN customers c ON co.customer_id = c.customer_id
                LEFT JOIN cust_ret cr ON co.customer_id = cr.customer_id
            ),
            city_rates AS (
                SELECT city,
                       1.0 * SUM(ret_qty) / SUM(ord_qty) AS city_rate
                FROM cust_rates
                GROUP BY city
            )
            SELECT cr.customer_id, cr.name, cr.city
            FROM cust_rates cr
            JOIN city_rates ct ON cr.city = ct.city
            WHERE cr.cust_rate > ct.city_rate
            ORDER BY cr.customer_id ASC
        """,
        order_sensitive=True,
        notes="Nested CTE comparison of customer return rate vs city aggregate return rate.",
    ),
]


def _build_db(seed: int) -> sqlite3.Connection:
    """Create an in-memory SQLite database populated deterministically from seed."""
    rng = random.Random(seed)
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA_DDL)

    cities = ["Hanoi", "HCMC", "Danang", "Haiphong"]
    tiers = ["free", "silver", "gold"]
    customers = []
    for cid in range(1, 21):
        name = f"Customer_{cid:02d}"
        city = rng.choice(cities)
        tier = rng.choice(tiers)
        month = rng.randint(1, 12)
        day = rng.randint(1, 28)
        customers.append((cid, name, city, tier, f"2025-{month:02d}-{day:02d}"))
    conn.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?)", customers)

    categories = ["electronics", "books", "home", "clothing"]
    products = []
    for pid in range(1, 17):
        cat = categories[(pid - 1) % len(categories)]
        price = rng.randint(10, 200) * 10
        cost = int(price * rng.uniform(0.4, 0.7))
        products.append((pid, f"Product_{pid:02d}", cat, price, cost))
    conn.executemany("INSERT INTO products VALUES (?, ?, ?, ?, ?)", products)

    # Leave last 2 customers with 0 orders and last 2 products unpurchased
    active_cids = list(range(1, 19))
    active_pids = list(range(1, 15))
    statuses = ["completed", "completed", "completed", "cancelled", "pending"]
    discounts = [0, 10, 20, None]

    orders = []
    order_items = []
    returns = []
    item_id = 1
    return_id = 1

    for oid in range(1, 56):
        cid = rng.choice(active_cids)
        status = rng.choice(statuses)
        disc = rng.choice(discounts)
        month = rng.randint(1, 12)
        day = rng.randint(1, 28)
        orders.append((oid, cid, f"2026-{month:02d}-{day:02d}", status, disc))

        chosen_pids = rng.sample(active_pids, k=rng.randint(1, 3))
        for pid in chosen_pids:
            qty = rng.randint(1, 5)
            order_items.append((item_id, oid, pid, qty))
            item_id += 1
            if status == "completed" and rng.random() < 0.25:
                ret_qty = rng.randint(1, qty)
                reason = rng.choice(["defective", "wrong_size", "changed_mind"])
                returns.append((return_id, oid, pid, ret_qty, reason))
                return_id += 1

    conn.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", orders)
    conn.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?)", order_items)
    conn.executemany("INSERT INTO returns VALUES (?, ?, ?, ?, ?)", returns)
    conn.commit()
    return conn


class SQLEnvironment:
    """Environment managing primary + shadow SQLite DBs for a given seed."""

    def __init__(self, seed: int = 42) -> None:
        self.seed = seed
        self.db_primary: sqlite3.Connection | None = None
        self.db_shadow: sqlite3.Connection | None = None
        self.reset(seed)

    def reset(self, seed: int) -> Tuple[sqlite3.Connection, sqlite3.Connection]:
        if self.db_primary is not None:
            self.db_primary.close()
        if self.db_shadow is not None:
            self.db_shadow.close()
        self.seed = seed
        self.db_primary = _build_db(seed)
        self.db_shadow = _build_db(seed + 1000)
        return self.db_primary, self.db_shadow

    @staticmethod
    def get_schema_ddl() -> str:
        return SCHEMA_DDL

    @staticmethod
    def get_tasks() -> List[SQLTask]:
        return TASKS
