"""분석 단계: 수집과 분리. 저장된 데이터만 읽는다.

지금은 기본 통계와 내보내기(AI 분석 입력용 텍스트/CSV)까지.
AI 요약은 기존 ai_service 를 옮겨 와서 export 결과를 읽게 붙이면 된다.
"""
from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

from .store import Store


def stats(store: Store, site: str, product_id: str) -> dict:
    rows = store.reviews(site, product_id)
    ratings = [r["rating"] for r in rows if r["rating"] is not None]
    by_month = Counter((r["date"] or "")[:7] for r in rows if r["date"])
    return {
        "product": store.get_product(site, product_id),
        "review_count": len(rows),
        "avg_rating": round(sum(ratings) / len(ratings), 2) if ratings else None,
        "rating_dist": dict(sorted(Counter(round(x) for x in ratings).items())),
        "by_month": dict(sorted(by_month.items(), reverse=True)[:12]),
        "latest": rows[0]["date"] if rows else None,
        "oldest": rows[-1]["date"] if rows else None,
    }


def export(store: Store, site: str, product_id: str, out_dir: str = "exports") -> list[str]:
    rows = store.reviews(site, product_id)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    base = out / f"{site}_{product_id}"
    with open(f"{base}_reviews.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["date", "rating", "skin_info", "option", "helpful", "review_id", "text"])
        for r in rows:
            w.writerow([r["date"], r["rating"], r["skin_info"], r["option"], r["helpful"], r["review_id"], r["text"]])
    with open(f"{base}_reviews.txt", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(f"[{r['date']}] ★{r['rating'] if r['rating'] is not None else '-'} {r['text']}\n")
    return [f"{base}_reviews.csv", f"{base}_reviews.txt"]
