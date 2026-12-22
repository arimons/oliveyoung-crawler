"""얼타 뷰티(미국) 어댑터.

확인된 사실 (2026-12-13 클라우드 브라우저 화면)
- 상품 주소: /p/<이름>-pimprod2015716?sku=2566768 (예전 상품은 xlsImpprod…). pimprod 번호가 상품, sku 가 옵션.
- 상품 화면: 브랜드·이름(h1), 평점·리뷰 수, 가격, 사진 갤러리, Details / How To Use / Ingredients 펼침 칸.
  리뷰 목록은 화면이 뜬 뒤 따로 불러온다. 얼타 리뷰 사진은 PowerReviews 저장소에서 온다(리뷰 서비스 = PowerReviews).
- 아이오페 XMD 스템3 세럼은 세포라 화면에 'Only at Sephora' 로 나와 얼타에는 없는 것으로 보인다(웹 검색에도 없음).

아직 맥에서 확인할 것
- 크롬 흉내 HTTP 로 상품 페이지가 열리는지, 페이지에 상품 JSON(ld+json 등)이 들어 있는지.
- PowerReviews 리뷰 요청의 공개 열쇠(apikey)와 가게 번호(merchant id). 페이지에서 못 찾으면 개발자 도구 Network 의
  display.powerreviews.com 요청 주소에서 값을 beautyscope.json 의 ulta.pr_api_key / ulta.pr_merchant_id 에 적는다.
"""
from __future__ import annotations

import logging
import json
import re
from typing import Any, Optional
from urllib.parse import parse_qs, quote, urlparse

from bs4 import BeautifulSoup

from ..models import Product, Review
from .base import SiteAdapter
from .common import (balanced_plan, browser_capture_urls, dedupe, deep_find, embedded_json, keep_newer, ld_products, load_site_keys,
                     powerreviews_reviews, powerreviews_rollup, price_value, save_debug, save_site_keys, split_inci,
                     strip_tags, to_int)

log = logging.getLogger("beautyscope.ulta")

# 2026-12-14: 짧은 시간에 여러 번 부르면 가끔 상품 대신 이 화면을 200 으로 보낸다. 그대로 읽으면 이름을 덮어쓴다.
ERROR_PAGE_RE = re.compile(r"We can.{0,3}t load this page", re.I)
PID_RE = re.compile(r"((?:pimprod|xlsimpprod)\d{4,12})", re.I)
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
PR_KEY_RE = re.compile(r"""(?:apiKey|api_key|apikey)["']?\s*[:=]\s*["'](""" + UUID + ")", re.I)
PR_MERCHANT_RE = re.compile(r"""(?:merchantId|merchant_id)["']?\s*[:=]\s*["']?(\d{3,9})""", re.I)
MEDIA_RE = re.compile(r"https?://media\.ulta\.com/i/ulta/([0-9A-Za-z_]+)")

# 리뷰 서비스(PowerReviews) 정렬 값
PR_SORTS = {"latest": "Newest", "useful": "MostHelpful", "low_rating": "LowestRating"}

DEFAULT_REVIEW_API: dict = {
    "url": "https://display.powerreviews.com/m/{merchant_id}/l/en_US/product/{page_id}/reviews",
    "params": {"apikey": "{api_key}", "_noconfig": "true", "paging.from": "{offset}",
               "paging.size": "{size}", "sort": "Newest"},
    "page_size": 25,
    "max_pages": 80,
}


class Ulta(SiteAdapter):
    site = "ulta"
    base_url = "https://www.ulta.com"
    hosts = ("ulta.com",)

    def parse_id(self, url_or_id: str) -> str:
        m = PID_RE.search(url_or_id.strip())
        if m:
            s = m.group(1)
            return "xlsImpprod" + s[10:] if s.lower().startswith("xlsimpprod") else s.lower()
        raise ValueError(f"얼타 상품번호(pimprod…)를 찾을 수 없어요: {url_or_id}")

    @staticmethod
    def sku_from(url_or_id: str) -> str:
        q = parse_qs(urlparse(url_or_id).query) if "://" in url_or_id else {}
        return (q.get("sku") or [""])[0]

    def product_url(self, pid: str, sku: str = "", slug: str = "") -> str:
        return f"{self.base_url}/p/{(slug + '-') if slug else ''}{pid}" + (f"?sku={sku}" if sku else "")

    # ── 검색 ─────────────────────────────────────────
    def search(self, keyword: str, limit: int = 20) -> list[Product]:
        r = self.http.get(f"{self.base_url}/search?search={quote(keyword)}", referer=self.base_url + "/")
        soup = BeautifulSoup(r.text, "html.parser")
        out, seen = [], set()
        for a in soup.find_all("a", href=True):
            m = PID_RE.search(a["href"])
            if not m or "/p/" not in a["href"]:
                continue
            pid = self.parse_id(a["href"])
            if pid in seen:
                continue
            seen.add(pid)
            card = a.find_parent(attrs={"class": re.compile("ProductCard", re.I)}) or a
            text = card.get_text(" ", strip=True)
            price = re.search(r"\$\s?\d[\d,]*(?:\.\d{2})?", text)
            href = a["href"] if a["href"].startswith("http") else self.base_url + a["href"]
            out.append(Product(site=self.site, product_id=pid, url=href, currency="USD",
                               name=a.get_text(" ", strip=True)[:200], price=price_value(price.group(0)) if price else None))
            if len(out) >= limit:
                break
        if not out:
            save_debug(self.site, "search", r.text)
        return out

    # ── 상품 ─────────────────────────────────────────
    def product(self, product_id: str, details: bool = True) -> Product:
        pid = self.parse_id(product_id)
        sku = self.sku_from(product_id) or str(self.config.get("sku") or "")
        src = product_id if product_id.startswith("http") else self.product_url(pid, sku)
        r = self.http.get(src, referer=self.base_url + "/")
        p = self.parse_product(pid, r.text, sku, url=src)
        if ERROR_PAGE_RE.search(r.text) and p.price is None:
            # 오류 화면에도 추천 상품의 구조화 데이터가 섞여 있어, 문구가 있고 가격을 못 읽었을 때 오류로 본다
            save_debug(self.site, "product_error_page", r.text)
            raise RuntimeError("얼타가 상품 대신 오류 화면('We can't load this page')을 보냈어요. "
                               "상품 주소 전체(이름이 들어간 주소)로 수집해 주세요.")
        if not p.name:
            save_debug(self.site, "product", r.text)
        self._page_html = r.text
        return p

    def parse_product(self, pid: str, html: str, sku: str = "", url: str = "") -> Product:
        soup = BeautifulSoup(html, "html.parser")
        blobs = embedded_json(html)
        ld = (ld_products(blobs) or [{}])[0]
        p = Product(site=self.site, product_id=pid, url=url or self.product_url(pid, sku), currency="USD")
        h1 = soup.find("h1")
        brand_a = h1.find("a") if h1 else None
        b = ld.get("brand")
        p.brand = (b.get("name") if isinstance(b, dict) else b) or (brand_a.get_text(strip=True) if brand_a else "")
        p.name = ld.get("name") or ""
        if not p.name and h1:
            spans = [s.get_text(strip=True) for s in h1.find_all("span")]
            p.name = spans[-1] if spans else h1.get_text(" ", strip=True)
        if p.brand and p.name.startswith(p.brand + " "):
            p.name = p.name[len(p.brand) + 1:]
        off = ld.get("offers")
        off = (off[0] if isinstance(off, list) and off else off) or {}
        p.price = price_value(off.get("price") or off.get("lowPrice"))
        if p.price is None:
            m = re.search(r"\$\s?(\d[\d,]*\.\d{2})", soup.get_text(" ", strip=True)[:20000])
            p.price = price_value(m.group(1)) if m else None
        agg = ld.get("aggregateRating") or {}
        p.rating = _float(agg.get("ratingValue"))
        p.review_count = to_int(agg.get("reviewCount") or agg.get("ratingCount"))
        if p.rating is None:
            a = soup.find("a", href="#reviews")
            m = re.search(r"([\d.]+)\s+out of 5 stars\.?\s*([\d,]+)\s+reviews", a.get_text(" ") if a else "", re.I) \
                or re.search(r"([\d.]+)\s+out of 5 stars\.?\s*([\d,]+)\s+reviews", html, re.I)
            if m:
                p.rating, p.review_count = _float(m.group(1)), to_int(m.group(2))
        sku = sku or str(ld.get("sku") or "")
        nav = soup.find("nav", attrs={"aria-label": "breadcrumbs"})
        p.category = " > ".join(a.get_text(strip=True) for a in nav.find_all("a")[1:]) if nav else ""

        sections = {name: self._section(soup, blobs, name) for name in ("Details", "How To Use", "Ingredients")}
        summary = self._summary(soup)
        if not sections["Ingredients"]:
            sections["Ingredients"] = property_ingredients(html)   # 닫힌 펼침 칸은 HTML 에 없다(2026-12-14 확인)
        inci, highlights = split_inci(sections["Ingredients"])
        p.ingredients = inci
        if highlights:
            p.extra["ingredient_highlights"] = highlights
        p.notice = [{"title": "Ulta product details", "items": {k: strip_tags(v) for k, v in
                     {"Summary": summary, **sections, "Item": sku}.items() if v}}]

        gallery = self.gallery_images(html, ld, sku)
        p.image_url = gallery[0] if gallery else ""
        p.extra.update({"sku": sku, "gallery_images": gallery})
        return p

    @staticmethod
    def _summary(soup: BeautifulSoup) -> str:
        for h in soup.find_all(["h2", "h3"]):
            if h.get_text(strip=True).lower() == "summary":
                nxt = h.find_next_sibling()
                return nxt.get_text("\n", strip=True) if nxt else ""
        return ""

    @staticmethod
    def _section(soup: BeautifulSoup, blobs: list, name: str) -> str:
        """Details / How To Use / Ingredients 펼침 칸 글자. 닫혀 있어도 HTML 에 있으면 읽고, 없으면 JSON 에서 찾는다."""
        for h in soup.find_all(["h2", "h3", "h4"]):
            if h.get_text(strip=True).lower() == name.lower():
                box = h.find_parent(["details", "section"]) or h.parent
                # 같은 칸 안에서 제목 다음에 오는 글자
                txt = box.get_text("\n", strip=True) if box else ""
                txt = txt.split("\n", 1)[1] if txt.lower().startswith(name.lower()) and "\n" in txt else ""
                if len(txt) > 10:
                    return txt
                sib = (h.find_parent("button") or h).find_next_sibling()
                if sib is not None and len(sib.get_text(strip=True)) > 10:
                    return sib.get_text("\n", strip=True)
        key = {"Details": ("details", "description", "longDescription"),
               "How To Use": ("howToUse", "usage", "directions"),
               "Ingredients": ("ingredients", "ingredientList", "ingredient")}[name]
        for _, b in blobs:
            v = deep_find(b, key, want=lambda x: isinstance(x, str) and len(x) > 10)
            if v:
                return v
        return ""

    def gallery_images(self, html: str, ld: dict, sku: str) -> list[str]:
        ids = []
        img = ld.get("image")
        for u in (img if isinstance(img, list) else [img] if img else []):
            m = MEDIA_RE.search(str(u))
            if m:
                ids.append(m.group(1))
        for m in MEDIA_RE.finditer(html):
            ident = m.group(1)
            if not sku or ident.split("_")[0] == sku:
                ids.append(ident)
        ids = dedupe(ids)
        ids.sort(key=lambda i: (i.split("_")[0] != (sku or i.split("_")[0]), "_" in i, i))
        return [f"https://media.ulta.com/i/ulta/{i}?w=2000&h=2000&fmt=jpg" for i in ids]

    # ── 리뷰 (PowerReviews) ─────────────────────────────
    def _review_keys(self, pid: str, product_id: str) -> tuple[str, str]:
        saved = load_site_keys(self.site)
        key = self.config.get("pr_api_key") or saved.get("pr_api_key") or ""
        merchant = str(self.config.get("pr_merchant_id") or saved.get("pr_merchant_id") or "")
        found_new = False
        if not (key and merchant):
            found_new = True
            html = getattr(self, "_page_html", "")
            if not html:
                src = product_id if product_id.startswith("http") else self.product_url(pid)
                html = self.http.get(src, referer=self.base_url + "/").text
            m1, m2 = PR_KEY_RE.search(html), PR_MERCHANT_RE.search(html)
            key = key or (m1.group(1) if m1 else "")
            merchant = merchant or (m2.group(1) if m2 else "")
        if not (key and merchant) and self.allow_browser and hasattr(self, "http") and self.http is not None:
            src = product_id if product_id.startswith("http") else self.product_url(pid)
            log.info("리뷰 서비스 값을 글자에서 못 찾아서, 화면 없는 브라우저로 상품 페이지를 한 번 열어 찾아요.")
            for u in browser_capture_urls(src, "powerreviews.com"):
                mk, mm = re.search(r"apikey=(" + UUID + ")", u, re.I), re.search(r"/m/(\d{3,9})/", u)
                key, merchant = key or (mk.group(1) if mk else ""), merchant or (mm.group(1) if mm else "")
                if key and merchant:
                    break
        if not (key and merchant):
            hint = "" if self.allow_browser else " --no-browser 를 빼고 다시 돌리면 화면 없는 브라우저로 한 번 열어서 찾아요."
            raise RuntimeError("얼타 리뷰 서비스(PowerReviews)의 공개 열쇠·가게 번호를 페이지에서 못 찾았어요." + hint)
        if found_new:
            save_site_keys(self.site, {"pr_api_key": key, "pr_merchant_id": merchant})
        return key, merchant

    supports_review_sort = True

    def reviews(self, product_id: str, since: Optional[str] = None, max_reviews: int = 300,
                known_ids: Optional[set] = None, sort: str = "latest") -> list[Review]:
        """sort: latest · useful · low_rating · balanced(도움 40 · 낮은 별점 40 · 최신 20). PowerReviews 의 sort 값으로 받는다."""
        pid = self.parse_id(product_id)
        key, merchant = self._review_keys(pid, product_id)
        api = {**DEFAULT_REVIEW_API, **(self.config.get("review_api") or {})}
        args = (pid, key, merchant, api, since, known_ids)
        if sort != "balanced":
            return self._reviews_once(*args, PR_SORTS.get(sort, PR_SORTS["latest"]), max_reviews, set())
        out: list[Review] = []
        seen: set[str] = set()
        parts = []
        for k, label, quota in balanced_plan(max_reviews):
            bucket = self._reviews_once(*args, PR_SORTS[k], quota, seen)
            out += bucket
            parts.append(f"{label} {len(bucket)}")
        self.last_review_stop = " · ".join(parts)
        return out[:max_reviews]

    def _reviews_once(self, pid, key, merchant, api, since, known_ids, pr_sort: str, quota: int,
                      seen: set) -> list[Review]:
        """정렬 하나로 quota 개까지. 최신순만 저장된 리뷰·since 에 닿으면 멈추고, 다른 정렬은 이미 받은 것만 건너뛴다."""
        chronological = pr_sort == "Newest"
        size = int(api.get("page_size", 25))
        page_id = str(self.config.get("pr_page_id") or pid)
        known = set(known_ids or ())
        out: list[Review] = []
        for page in range(int(api.get("max_pages", 80))):
            if len(out) >= quota:
                break
            vals = {"merchant_id": merchant, "page_id": page_id, "api_key": key, "size": size, "offset": page * size}
            params = {k: str(v).format(**vals) for k, v in api["params"].items()}
            params["sort"] = pr_sort
            r = self.http.get(api["url"].format(**vals), params=params,
                              referer=self.base_url + "/", expect_html=False,
                              headers={"Accept": "application/json", "Origin": self.base_url})
            try:
                payload = r.json()
            except ValueError:
                save_debug(self.site, "reviews", r.text)
                break
            batch = powerreviews_reviews(self.site, pid, payload)
            if page == 0 and not seen and not out:
                log.info("리뷰 서비스 기준 %s", powerreviews_rollup(payload))
                if not batch:
                    save_debug(self.site, "reviews", r.text)
            if chronological:
                keep, reached = keep_newer(batch, since, known_ids)
            else:
                keep, reached = [rv for rv in batch if rv.review_id not in known], False
            keep = [rv for rv in keep if rv.review_id not in seen][:quota - len(out)]
            seen.update(rv.review_id for rv in keep)   # 실제로 담은 것만 '받음'으로 (못 담은 것은 다음 정렬에서 받게)
            out += keep
            if reached or len(batch) < size:
                break
            if chronological and since and batch and batch[-1].date and batch[-1].date < since:
                break
        return out


def _float(v: Any) -> Optional[float]:
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return None


PROPERTY_INGREDIENTS_RE = re.compile(
    r'"name"\s*:\s*"Product Ingredients"\s*,\s*"value"\s*:\s*(\[[^\]]*\])')


def property_ingredients(html: str) -> str:
    """페이지 구조화 데이터의 {"name": "Product Ingredients", "value": [...]} 를 전성분 한 줄로.
    얼타가 쉼표로 미리 잘라 둬 '1,2-Hexanediol' 이 "1", "2-Hexanediol" 로 갈라져 있으므로 숫자만 있는 조각은 다음 조각과 붙인다."""
    m = PROPERTY_INGREDIENTS_RE.search(html or "")
    if not m:
        return ""
    try:
        parts = [str(x).strip() for x in json.loads(m.group(1)) if str(x).strip()]
    except ValueError:
        return ""
    out: list[str] = []
    for x in parts:
        if out and re.fullmatch(r"\d+", out[-1]) and re.match(r"\d", x):
            out[-1] = out[-1] + "," + x
        else:
            out.append(x)
    return ", ".join(out)
