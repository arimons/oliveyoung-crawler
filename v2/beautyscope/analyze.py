"""분석 단계: 수집과 분리. 저장된 데이터만 읽는다.

지금은 기본 통계와 내보내기(AI 분석 입력용 텍스트/CSV)까지.
AI 요약은 기존 ai_service 를 옮겨 와서 export 결과를 읽게 붙이면 된다.
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter
from pathlib import Path

from .store import Store


SECTION_RE = re.compile(r"^\s*[\[<【(]\s*([^\]>】)]{1,40})\s*[\]>】)]\s*:?\s*(.*)$")


def _split_top_level(text: str) -> list[str]:
    """쉼표로 나누되 괄호 안 쉼표와 '1,2-헥산다이올' 처럼 숫자 사이 쉼표는 나누지 않는다."""
    out, buf, depth = [], [], 0
    for i, ch in enumerate(text):
        if ch in "([{（":
            depth += 1
        elif ch in ")]}）" and depth:
            depth -= 1
        if ch == "," and depth == 0:
            prev = text[i - 1] if i else ""
            nxt = text[i + 1] if i + 1 < len(text) else ""
            if not (prev.isdigit() and nxt.isdigit()):
                out.append("".join(buf))
                buf = []
                continue
        buf.append(ch)
    out.append("".join(buf))
    return out


def split_ingredients(text: str) -> list[dict]:
    """전성분 글자 → [{"section", "order", "ingredient"}].

    기획세트처럼 '[본품] … [증정품] …' 으로 구성품별로 나뉘어 있으면 section 에 그 이름을 넣는다.
    """
    rows: list[dict] = []
    section, order = "", 0
    for line in (text or "").replace("\r", "").split("\n"):
        line = line.strip()
        if not line:
            continue
        m = SECTION_RE.match(line)
        if m and (not m.group(2) or "," in m.group(2) or len(m.group(2)) < 60):
            section, order = m.group(1).strip(), 0
            line = m.group(2).strip()
            if not line:
                continue
        for part in _split_top_level(line):
            name = part.strip().strip(".·").strip()
            if not name:
                continue
            order += 1
            rows.append({"section": section, "order": order, "ingredient": name})
    return rows


def stats(store: Store, site: str, product_id: str) -> dict:
    rows = store.reviews(site, product_id)
    ratings = [r["rating"] for r in rows if r["rating"] is not None]
    by_month = Counter((r["date"] or "")[:7] for r in rows if r["date"])
    product = store.get_product(site, product_id)
    return {
        "product": product,
        "detail_image_count": len((product or {}).get("detail_images") or []),
        "ingredient_count": len(split_ingredients((product or {}).get("ingredients") or "")),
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
    files = [f"{base}_reviews.csv", f"{base}_reviews.txt"]
    product = store.get_product(site, product_id)
    if product:
        files += export_product(product, base)
    return files


def export_product(product: dict, base: Path) -> list[str]:
    """상품 정보 + 상품정보 고시 + 상세 이미지 주소를 JSON 으로, 전성분을 한 줄에 한 성분 CSV 로."""
    files = []
    with open(f"{base}_product.json", "w", encoding="utf-8") as f:
        json.dump(product, f, ensure_ascii=False, indent=2, default=str)
    files.append(f"{base}_product.json")
    ings = split_ingredients(product.get("ingredients") or "")
    if ings:
        with open(f"{base}_ingredients.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["section", "order", "ingredient"])
            for r in ings:
                w.writerow([r["section"], r["order"], r["ingredient"]])
        files.append(f"{base}_ingredients.csv")
    return files
