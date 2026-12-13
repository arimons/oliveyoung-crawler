"""SQLite 저장소: 상품, 리뷰, 요청 기록(하루 한도), 차단 쿨다운."""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import date
from pathlib import Path
from typing import Iterable, Optional

from .models import Product, Review

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    site TEXT NOT NULL, product_id TEXT NOT NULL,
    url TEXT, name TEXT, brand TEXT, price INTEGER, list_price INTEGER, currency TEXT,
    rating REAL, review_count INTEGER, image_url TEXT, category TEXT, ingredients TEXT,
    detail_images TEXT, notice TEXT, extra TEXT, updated_at TEXT,
    PRIMARY KEY (site, product_id)
);
CREATE TABLE IF NOT EXISTS reviews (
    site TEXT NOT NULL, product_id TEXT NOT NULL, review_id TEXT NOT NULL,
    text TEXT, date TEXT, rating REAL, author TEXT, skin_info TEXT, option TEXT,
    helpful INTEGER, raw TEXT, collected_at TEXT,
    PRIMARY KEY (site, product_id, review_id)
);
CREATE INDEX IF NOT EXISTS idx_reviews_date ON reviews(site, product_id, date);
CREATE TABLE IF NOT EXISTS request_log (
    site TEXT NOT NULL, day TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (site, day)
);
CREATE TABLE IF NOT EXISTS cooldown (
    site TEXT PRIMARY KEY, blocked_until REAL NOT NULL, reason TEXT
);
"""


# 예전 버전에서 만든 DB 에 나중에 생긴 칸을 붙인다
ADDED_PRODUCT_COLUMNS = {"detail_images": "TEXT", "notice": "TEXT"}
JSON_PRODUCT_COLUMNS = ("extra", "detail_images", "notice")
# 검색·랭킹 목록에는 없는 상세 정보. 목록에서 같은 상품을 다시 저장해도 지워지지 않게 한다
DETAIL_COLUMNS = ("ingredients", "detail_images", "notice")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Store:
    def __init__(self, path: str | Path = "data/beautyscope.db"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        have = {r[1] for r in self.db.execute("PRAGMA table_info(products)")}
        for col, typ in ADDED_PRODUCT_COLUMNS.items():
            if col not in have:
                self.db.execute(f"ALTER TABLE products ADD COLUMN {col} {typ}")
        self.db.commit()

    # ── 상품 ─────────────────────────────────────────
    def upsert_product(self, p: Product) -> None:
        d = p.to_dict()
        old = self.get_product(p.site, p.product_id)
        if old:
            for col in DETAIL_COLUMNS:
                if not d.get(col) and old.get(col):
                    d[col] = old[col]
            if old.get("extra"):
                d["extra"] = {**old["extra"], **(d.get("extra") or {})}
        for col in JSON_PRODUCT_COLUMNS:
            d[col] = json.dumps(d[col], ensure_ascii=False)
        d["updated_at"] = _now()
        cols = ", ".join(d)
        ph = ", ".join(f":{k}" for k in d)
        self.db.execute(f"INSERT OR REPLACE INTO products ({cols}) VALUES ({ph})", d)
        self.db.commit()

    def get_product(self, site: str, product_id: str) -> Optional[dict]:
        r = self.db.execute("SELECT * FROM products WHERE site=? AND product_id=?", (site, product_id)).fetchone()
        if not r:
            return None
        d = dict(r)
        for col in JSON_PRODUCT_COLUMNS:
            try:
                d[col] = json.loads(d[col]) if d.get(col) else ({} if col == "extra" else [])
            except (TypeError, ValueError):
                pass
        return d

    # ── 리뷰 ─────────────────────────────────────────
    def add_reviews(self, reviews: Iterable[Review]) -> int:
        """새로 들어간 리뷰 수를 돌려준다 (이미 있는 리뷰는 건너뜀)."""
        added = 0
        for rv in reviews:
            d = rv.to_dict()
            d["collected_at"] = _now()
            cols = ", ".join(d)
            ph = ", ".join(f":{k}" for k in d)
            cur = self.db.execute(f"INSERT OR IGNORE INTO reviews ({cols}) VALUES ({ph})", d)
            added += cur.rowcount
        self.db.commit()
        return added

    def reviews(self, site: str, product_id: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM reviews WHERE site=? AND product_id=? "
            # 같은 날짜 안에서는 리뷰 번호가 큰(나중에 쓴) 것이 먼저. 번호가 숫자가 아니면 모은 순서
            "ORDER BY date DESC, CASE WHEN review_id GLOB '[0-9]*' THEN CAST(review_id AS INTEGER) END DESC, "
            "collected_at DESC", (site, product_id)
        ).fetchall()
        return [dict(r) for r in rows]

    def known_review_ids(self, site: str, product_id: str) -> set:
        rows = self.db.execute(
            "SELECT review_id FROM reviews WHERE site=? AND product_id=?", (site, product_id)
        ).fetchall()
        return {r[0] for r in rows}

    def latest_review_date(self, site: str, product_id: str) -> Optional[str]:
        r = self.db.execute(
            "SELECT MAX(date) FROM reviews WHERE site=? AND product_id=?", (site, product_id)
        ).fetchone()
        return r[0] if r and r[0] else None

    # ── 하루 요청 한도 ───────────────────────────────
    def count_request(self, site: str) -> int:
        day = date.today().isoformat()
        self.db.execute(
            "INSERT INTO request_log(site, day, count) VALUES (?, ?, 1) "
            "ON CONFLICT(site, day) DO UPDATE SET count = count + 1",
            (site, day),
        )
        self.db.commit()
        return self.requests_today(site)

    def requests_today(self, site: str) -> int:
        r = self.db.execute(
            "SELECT count FROM request_log WHERE site=? AND day=?", (site, date.today().isoformat())
        ).fetchone()
        return r[0] if r else 0

    # ── 차단 쿨다운 ──────────────────────────────────
    def set_cooldown(self, site: str, hours: float, reason: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO cooldown(site, blocked_until, reason) VALUES (?, ?, ?)",
            (site, time.time() + hours * 3600, reason),
        )
        self.db.commit()

    def cooldown(self, site: str) -> Optional[tuple[float, str]]:
        r = self.db.execute("SELECT blocked_until, reason FROM cooldown WHERE site=?", (site,)).fetchone()
        if r and r[0] > time.time():
            return r[0], r[1]
        return None

    def clear_cooldown(self, site: str) -> None:
        self.db.execute("DELETE FROM cooldown WHERE site=?", (site,))
        self.db.commit()
