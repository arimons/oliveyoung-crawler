"""여러 사이트 어댑터가 같이 쓰는 도우미.

- 페이지에 박혀 있는 JSON 꺼내기 (ld+json, type="text/json", __NEXT_DATA__ 등)
- 키 이름으로 깊이 찾기, 가격 글자 → 숫자
- 전성분 글자에서 '하이라이트 성분 설명' 줄을 빼고 INCI 목록만 남기기
- Bazaarvoice / PowerReviews 리뷰 응답 → 공통 Review (미국 사이트들이 많이 씀)
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from ..jsonscan import normalize_date
from ..models import Review

log = logging.getLogger("beautyscope.common")


# ── 페이지 안의 JSON ─────────────────────────────────
SCRIPT_RE = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.S | re.I)


def embedded_json(html: str) -> list[tuple[str, Any]]:
    """페이지 안 <script> 중 JSON 인 것들을 (이름, 값) 으로. 이름은 id 나 type."""
    out = []
    for attrs, body in SCRIPT_RE.findall(html or ""):
        a = attrs.lower()
        body = body.strip()
        if not body or body[0] not in "{[":
            continue
        if "json" not in a and "__next_data__" not in a and "linkstore" not in a:
            continue
        try:
            val = json.loads(body)
        except ValueError:
            continue
        m = re.search(r'id\s*=\s*["\']([^"\']+)', attrs)
        name = m.group(1) if m else ("ld+json" if "ld+json" in a else "json")
        out.append((name, val))
    return out


def ld_products(blobs: list[tuple[str, Any]]) -> list[dict]:
    """schema.org Product 들 (ld+json)."""
    found = []

    def walk(o: Any, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(o, dict):
            t = o.get("@type")
            if t == "Product" or (isinstance(t, list) and "Product" in t):
                found.append(o)
            for v in o.values():
                walk(v, depth + 1)
        elif isinstance(o, list):
            for v in o:
                walk(v, depth + 1)

    for _, v in blobs:
        walk(v)
    return found


def deep_find(obj: Any, keys: Iterable[str], depth: int = 0, want=None) -> Any:
    """keys 중 하나를 가진 첫 값 (want 를 주면 그 조건을 만족하는 값만)."""
    keys = tuple(keys)
    if depth > 14:
        return None
    if isinstance(obj, dict):
        for k in keys:
            v = obj.get(k)
            if v not in (None, "", [], {}) and (want is None or want(v)):
                return v
        for v in obj.values():
            r = deep_find(v, keys, depth + 1, want)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj[:200]:
            r = deep_find(v, keys, depth + 1, want)
            if r is not None:
                return r
    return None


def deep_find_dict(obj: Any, pred, depth: int = 0) -> Optional[dict]:
    """pred(dict) 가 참인 첫 dict."""
    if depth > 14:
        return None
    if isinstance(obj, dict):
        if pred(obj):
            return obj
        for v in obj.values():
            r = deep_find_dict(v, pred, depth + 1)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj[:300]:
            r = deep_find_dict(v, pred, depth + 1)
            if r is not None:
                return r
    return None


MONEY_RE = re.compile(r"(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)")


def money(v: Any) -> Optional[float]:
    """'$59.00' · '59' · 59.0 → 59.0 (표시 단위 그대로, 센트로 바꾸지 않음)."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = MONEY_RE.search(str(v).replace("\xa0", " "))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def price_value(v: Any):
    """가격을 저장용으로: 정수면 int, 소수(달러 센트)면 float 그대로."""
    f = money(v)
    if f is None:
        return None
    return int(f) if f == int(f) else f


def to_int(v: Any) -> Optional[int]:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip().upper().replace(",", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*([KM]?)", s)
    if not m:
        return None
    n = float(m.group(1)) * {"K": 1000, "M": 1_000_000}.get(m.group(2), 1)
    return int(n)


def dedupe(seq: Iterable[str]) -> list[str]:
    seen, out = set(), []
    for s in seq:
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def strip_tags(fragment: str) -> str:
    s = re.sub(r"(?i)<br\s*/?>", "\n", fragment or "")
    s = re.sub(r"(?i)</(p|div|li|h\d)>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = (s.replace("&amp;", "&").replace("&nbsp;", " ").replace("&#39;", "'").replace("&quot;", '"')
         .replace("\\u003cbr\\u003e", "\n").replace("\\n", "\n"))
    return "\n".join(line.strip() for line in s.split("\n") if line.strip())


def split_inci(text: str) -> tuple[str, list[str]]:
    """전성분 칸 글자 → (INCI 목록 글자, 하이라이트 설명 줄들).

    세포라처럼 '-PDRN: 피부 장벽…' 같은 핵심 성분 설명 줄 뒤에 진짜 전성분이 오는 경우가 많다.
    쉼표가 4개 이상인 줄을 전성분으로 보고, 나머지 짧은 설명 줄은 따로 돌려준다.
    """
    lines = [l.strip() for l in strip_tags(text).split("\n") if l.strip()]
    inci, notes = [], []
    for line in lines:
        if line.count(",") >= 4 and not re.match(r"^[-•*]", line):
            inci.append(line)
        else:
            notes.append(line)
    if not inci:            # 쉼표 많은 줄이 없으면 그대로 둔다
        return "\n".join(lines), []
    return "\n".join(inci), notes


def save_debug(site: str, label: str, text: str) -> Optional[str]:
    """알아보지 못한 응답을 $BEAUTYSCOPE_DATA/debug/ 에 저장 (사이트에 다시 요청하지 않고 원인 확인용)."""
    try:
        d = Path(os.environ.get("BEAUTYSCOPE_DATA", "data")) / "debug"
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{site}_{label}_{time.strftime('%Y%m%d_%H%M%S')}.txt"
        path.write_text(text or "", encoding="utf-8")
        log.warning("응답을 %s 에 저장했어요.", path)
        return str(path)
    except OSError:
        return None


# ── Bazaarvoice (세포라 등) ───────────────────────────
def bazaarvoice_reviews(site: str, product_id: str, payload: Any) -> list[Review]:
    """Bazaarvoice conversations API (reviews.json) 응답 → Review."""
    out = []
    for d in (payload or {}).get("Results") or []:
        if not isinstance(d, dict):
            continue
        title = (d.get("Title") or "").strip()
        body = (d.get("ReviewText") or "").strip()
        text = f"{title}\n{body}".strip() if title else body
        if not text:
            continue
        ctx = d.get("ContextDataValues") or {}
        skin = "; ".join(f"{k}={(v or {}).get('ValueLabel') or (v or {}).get('Value')}"
                         for k, v in ctx.items() if isinstance(v, dict))
        photos = [((p.get("Sizes") or {}).get("large") or (p.get("Sizes") or {}).get("normal") or {}).get("Url")
                  for p in d.get("Photos") or [] if isinstance(p, dict)]
        raw = {k: d.get(k) for k in ("Id", "Rating", "SubmissionTime", "IsRecommended", "IsIncentivizedReview",
                                     "TotalPositiveFeedbackCount", "TotalNegativeFeedbackCount", "ProductId",
                                     "OriginalProductName", "ContentLocale", "Badges")}
        raw["ContextDataValues"] = ctx
        raw["Photos"] = [p for p in photos if p]
        out.append(Review(
            site=site, product_id=product_id, review_id=str(d.get("Id") or ""), text=text,
            date=normalize_date(d.get("SubmissionTime")), rating=_f(d.get("Rating")),
            author=str(d.get("UserNickname") or ""), skin_info=skin[:300],
            option=str(d.get("OriginalProductName") or ""),
            helpful=d.get("TotalPositiveFeedbackCount") if isinstance(d.get("TotalPositiveFeedbackCount"), int) else None,
            raw=json.dumps(raw, ensure_ascii=False)[:4000],
        ))
    return out


def bazaarvoice_stats(payload: Any, product_id: str) -> dict:
    prods = ((payload or {}).get("Includes") or {}).get("Products") or {}
    p = prods.get(product_id) or next(iter(prods.values()), {}) if isinstance(prods, dict) else {}
    st = (p or {}).get("ReviewStatistics") or {}
    return {"rating": _f(st.get("AverageOverallRating")), "review_count": st.get("TotalReviewCount"),
            "total_results": (payload or {}).get("TotalResults")}


# ── PowerReviews (얼타 등) ────────────────────────────
def powerreviews_reviews(site: str, product_id: str, payload: Any) -> list[Review]:
    """PowerReviews display API 응답 → Review. results[0].reviews[] 구조."""
    items = []
    for res in (payload or {}).get("results") or []:
        if isinstance(res, dict):
            items += [r for r in res.get("reviews") or [] if isinstance(r, dict)]
    out = []
    for d in items:
        det = d.get("details") or {}
        met = d.get("metrics") or {}
        title = (det.get("headline") or "").strip()
        body = (det.get("comments") or "").strip()
        text = f"{title}\n{body}".strip() if title else body
        if not text:
            continue
        props = []
        for prop in det.get("properties") or []:
            if isinstance(prop, dict):
                val = prop.get("value")
                val = "/".join(map(str, val)) if isinstance(val, list) else val
                props.append(f"{prop.get('label') or prop.get('key')}={val}")
        out.append(Review(
            site=site, product_id=product_id, review_id=str(d.get("review_id") or d.get("ugc_id") or ""),
            text=text, date=normalize_date(det.get("created_date")), rating=_f(met.get("rating")),
            author=str(det.get("nickname") or ""), skin_info="; ".join(props)[:300],
            helpful=met.get("helpful_votes") if isinstance(met.get("helpful_votes"), int) else None,
            raw=json.dumps({k: d.get(k) for k in ("review_id", "ugc_id", "badges", "media")} |
                           {"details": det, "metrics": met}, ensure_ascii=False, default=str)[:4000],
        ))
    return out


def powerreviews_rollup(payload: Any) -> dict:
    for res in (payload or {}).get("results") or []:
        ro = (res or {}).get("rollup") or {}
        if ro:
            return {"rating": _f(ro.get("average_rating")), "review_count": ro.get("review_count")}
    return {}


def _f(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def keep_newer(batch: list[Review], since: Optional[str], known_ids: Optional[set]) -> tuple[list[Review], bool]:
    """최신순 묶음에서 since 이후, 이미 저장된 리뷰 전까지만. (남길 것, 이미 저장된 데 닿았는지)."""
    out = []
    for rv in batch:
        if known_ids and rv.review_id in known_ids:
            return out, True
        if since and rv.date and rv.date < since:
            continue
        out.append(rv)
    return out, False


# ── 리뷰 서비스 공개 열쇠: 스스로 찾고 한 번 찾으면 저장 ─────────────
# 미국 사이트 리뷰(Bazaarvoice, PowerReviews)는 화면이 쓰는 '공개 열쇠'가 요청 주소에 들어간다.
# 비밀번호가 아니라 그 사이트 화면이 누구에게나 보내는 값이다. 사용자가 개발자 도구에서 찾지 않아도 되게,
# 아래 순서로 수집기가 스스로 찾고 data/site_keys.json 에 적어 두어 다음부터는 바로 쓴다.
#   1) 저장해 둔 값  2) 상품 페이지 글자  3) 페이지가 불러오는 스크립트 몇 개
#   4) (브라우저 허용 시) 화면 없는 브라우저로 상품 페이지를 한 번 열고, 화면이 보내는 리뷰 요청 주소에서 읽기
KEY_PATTERNS = {
    "passkey": re.compile(r"""passkey["']?\s*[:=]\s*["']?([A-Za-z0-9]{20,64})""", re.I),
    "uuid": re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I),
}
SCRIPT_SRC_RE = re.compile(r"""<script\b[^>]*\bsrc=["']([^"']+)["']""", re.I)


def _keys_path() -> Path:
    return Path(os.environ.get("BEAUTYSCOPE_DATA", "data")) / "site_keys.json"


def load_site_keys(site: str) -> dict:
    try:
        return (json.loads(_keys_path().read_text(encoding="utf-8")) or {}).get(site) or {}
    except (OSError, ValueError):
        return {}


def save_site_keys(site: str, values: dict) -> None:
    path = _keys_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError:
        data = {}
    data[site] = {**(data.get(site) or {}), **values, "found_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        log.info("%s 리뷰 서비스 값을 %s 에 저장했어요 (다음부터 바로 씀).", site, path)
    except OSError:
        pass


def script_urls(html: str, base_url: str, prefer: Iterable[str] = (), limit: int = 6) -> list[str]:
    """페이지가 불러오는 스크립트 주소. prefer 글자가 든 것을 앞에."""
    prefer = [p.lower() for p in prefer]
    urls = []
    for src in SCRIPT_SRC_RE.findall(html or ""):
        src = src.replace("&amp;", "&")
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/"):
            src = base_url.rstrip("/") + src
        if src.startswith("http"):
            urls.append(src)
    urls = dedupe(urls)
    urls.sort(key=lambda u: (not any(p in u.lower() for p in prefer),))
    return urls[:limit]


def browser_capture_urls(page_url: str, url_contains: str, scroll_text: Iterable[str] = ("Reviews", "리뷰"),
                         wait: float = 4.0) -> list[str]:
    """화면 없는 브라우저로 페이지를 열고 아래로 내려 리뷰 칸을 띄운 뒤, 화면이 보낸 요청 중 url_contains 가 든 주소들.

    봇 확인 화면이 나오면 BlockedError 로 멈춘다 (풀지 않음).
    """
    from ..browser import BrowserSession
    seen: list[str] = []
    with BrowserSession(locale="en-US") as b:
        b.page.on("request", lambda req: seen.append(req.url) if url_contains in req.url else None)
        b.goto(page_url, wait=wait)
        b.scroll_until(lambda: bool(seen), max_scrolls=25, pause=1.5)
    return dedupe(seen)


def balanced_plan(max_reviews: int) -> list[tuple[str, str, int]]:
    """리뷰 균형 수집 비율(도움 40% · 낮은 별점 40% · 최신 20%). 정렬 이름은 useful·low_rating·latest.
    올리브영은 비로그인 한도 때문에 자체 계획(정렬당 100개 상한)을 쓰고, 세포라·얼타는 이것을 쓴다."""
    if max_reviews <= 0:
        return []
    useful = round(max_reviews * 0.4)
    low = round(max_reviews * 0.4)
    latest = max(0, max_reviews - useful - low)
    return [(k, label, n) for k, label, n in (("useful", "도움순", useful), ("low_rating", "낮은 별점순", low),
                                              ("latest", "최신순", latest)) if n > 0]

