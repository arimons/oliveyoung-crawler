"""JSON 안에서 '리뷰처럼 생긴 목록'을 찾아 공통 Review 형식으로 바꾸는 도우미.

사이트의 내부 데이터(JSON) 구조를 미리 몰라도 동작하도록, 키 이름을 보고 추정한다.
정확한 구조를 알게 되면 어댑터에서 전용 파서로 바꾸면 된다.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

TEXT_KEYS = ("content", "reviewContent", "reviewContents", "contents", "reviewText", "text", "body",
             "reviewBody", "comment", "reviewCont", "review_text", "ReviewText")
DATE_KEYS = ("createdDateTime", "createdAt", "createDate", "regDate", "registDate", "registDt", "regDt",
             "writeDate", "reviewDate", "date", "created_at", "datePublished", "SubmissionTime", "submissionTime")
RATING_KEYS = ("reviewScore", "score", "rating", "star", "starScore", "gdasScrVal", "ratingValue", "Rating",
               "reviewRating", "point")
ID_KEYS = ("reviewId", "reviewNo", "gdasSeq", "id", "review_id", "Id", "reviewSeq")
AUTHOR_KEYS = ("nickname", "nickName", "memberNickname", "author", "userName", "UserNickname", "mbrNickNm")
OPTION_KEYS = ("optionName", "itemName", "goodsOptionName", "option")
HELPFUL_KEYS = ("recommendCount", "helpfulCount", "usefulCount", "likeCount", "TotalPositiveFeedbackCount")


def _first(d: dict, keys: Iterable[str]) -> Any:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    lower = {k.lower(): v for k, v in d.items()}
    for k in keys:
        v = lower.get(k.lower())
        if v not in (None, ""):
            return v
    return None


def normalize_date(v: Any) -> str:
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)):
        ts = v / 1000 if v > 1e11 else v
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    s = str(v).strip()
    m = re.search(r"(\d{4})[.\-/년 ]\s*(\d{1,2})[.\-/월 ]\s*(\d{1,2})", s)
    if m:
        y, mo, d = m.groups()
        return f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"
    m = re.search(r"/Date\((\d+)", s)
    if m:
        return normalize_date(int(m.group(1)))
    return s[:10]


def _to_float(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _looks_like_review(d: Any) -> bool:
    if not isinstance(d, dict):
        return False
    t = _first(d, TEXT_KEYS)
    return isinstance(t, str) and len(t.strip()) >= 2 and (
        _first(d, DATE_KEYS) is not None or _first(d, RATING_KEYS) is not None
    )


def find_review_lists(obj: Any, _path: str = "$") -> list[tuple[str, list]]:
    """리뷰처럼 생긴 dict 들이 모인 list 를 모두 찾아 (경로, 목록) 으로 돌려준다."""
    found = []
    if isinstance(obj, list):
        dicts = [x for x in obj if isinstance(x, dict)]
        if dicts and sum(_looks_like_review(x) for x in dicts) >= max(1, len(dicts) // 2):
            found.append((_path, dicts))
        else:
            for i, x in enumerate(obj[:50]):
                found += find_review_lists(x, f"{_path}[{i}]")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            found += find_review_lists(v, f"{_path}.{k}")
    return found


def _skin_info(d: dict) -> str:
    parts = []
    for k, v in d.items():
        kl = k.lower()
        if ("skin" in kl or "피부" in kl) and isinstance(v, (str, int, float)) and str(v).strip():
            parts.append(f"{k}={v}")
        elif ("skin" in kl) and isinstance(v, list):
            vals = [str(x.get("name", x) if isinstance(x, dict) else x) for x in v][:5]
            if vals:
                parts.append(f"{k}={'/'.join(vals)}")
    return "; ".join(parts)[:300]


def to_reviews(site: str, product_id: str, items: list[dict]) -> list:
    from .models import Review
    out = []
    for d in items:
        if not _looks_like_review(d):
            continue
        text = str(_first(d, TEXT_KEYS)).strip()
        date = normalize_date(_first(d, DATE_KEYS))
        rid = _first(d, ID_KEYS)
        if rid is None:
            rid = hashlib.sha1(f"{date}|{text[:200]}".encode()).hexdigest()[:16]
        rating = _to_float(_first(d, RATING_KEYS))
        if rating is not None and rating > 5 and rating <= 10:
            rating = rating / 2          # 10점 만점 → 5점 만점
        elif rating is not None and rating > 10:
            rating = round(rating / 20, 1)  # 100점 만점 → 5점 만점
        helpful = _first(d, HELPFUL_KEYS)
        out.append(Review(
            site=site, product_id=product_id, review_id=str(rid), text=text, date=date, rating=rating,
            author=str(_first(d, AUTHOR_KEYS) or ""), skin_info=_skin_info(d),
            option=str(_first(d, OPTION_KEYS) or ""),
            helpful=int(helpful) if isinstance(helpful, (int, float)) else None,
            raw=json.dumps(d, ensure_ascii=False)[:4000],
        ))
    return out


def extract_reviews(site: str, product_id: str, payload: Any) -> list:
    """JSON 전체에서 리뷰를 찾아 바꾼다. 여러 목록이 있으면 가장 큰 것 우선, 중복 제거."""
    lists = sorted(find_review_lists(payload), key=lambda x: -len(x[1]))
    seen, out = set(), []
    for _, items in lists:
        for rv in to_reviews(site, product_id, items):
            if rv.review_id not in seen:
                seen.add(rv.review_id)
                out.append(rv)
    return out


def key_outline(obj: Any, depth: int = 3) -> Any:
    """JSON 구조를 값 없이 키 모양만 요약 (discover 보고서용, 개인정보 노출 방지)."""
    if depth < 0:
        return "…"
    if isinstance(obj, dict):
        return {k: key_outline(v, depth - 1) for k, v in list(obj.items())[:40]}
    if isinstance(obj, list):
        return [key_outline(obj[0], depth - 1), f"(총 {len(obj)}개)"] if obj else []
    return type(obj).__name__
