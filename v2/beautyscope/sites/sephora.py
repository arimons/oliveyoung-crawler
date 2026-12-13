"""세포라(미국) 어댑터.

확인된 사실
- 상품 주소: /product/<이름>-P521628?skuId=2966935. P 번호가 상품, skuId 가 용량·색상 같은 옵션.
- 2026-12-13 클라우드 브라우저 화면: 아이오페 XMD 스템3 세럼(P521628, sku 2966935)은 $59, 리뷰 322개,
  갤러리 12칸(사진 10 + 영상 2), 'Ingredients' 칸 = 핵심 성분 설명 3줄 + 전성분 한 줄.
- 사용자의 예전 세포라 코드(vibe-coding/week07-scraper)는 페이지 원본의 "ingredientDesc" 값을 skuId 근처에서
  꺼내 전성분으로 썼고, 이름은 data-at="brand_name"/"product_name" 에서 읽었다.
- 상품 사진 주소: https://www.sephora.com/productimages/sku/s<sku>-main-zoom.jpg (검색 결과에서 확인),
  나머지 사진은 같은 규칙의 -av-01-zoom.jpg … 로 페이지에 들어 있다.

아직 맥에서 확인할 것
- 크롬 흉내 HTTP 로 상품 페이지가 열리는지 (Akamai 차단 여부).
- 리뷰: 세포라는 Bazaarvoice 리뷰 서비스를 쓴다. 공개용 열쇠(passkey)를 페이지에서 찾고, 못 찾으면
  beautyscope.json 의 sephora.bv_passkey 에 적는다 (개발자 도구 Network 에서 reviews.json 요청의 passkey= 값).
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional
from urllib.parse import parse_qs, quote, urlparse

from bs4 import BeautifulSoup

from ..models import Product, Review
from .base import SiteAdapter
from .common import (bazaarvoice_reviews, bazaarvoice_stats, dedupe, deep_find, deep_find_dict, embedded_json,
                     keep_newer, ld_products, price_value, save_debug, split_inci, strip_tags, to_int)

log = logging.getLogger("beautyscope.sephora")

PID_RE = re.compile(r"(?:^|[-/])(P\d{4,8})(?:$|[?#/&])")
BARE_RE = re.compile(r"^P\d{4,8}$")
SKU_IMG_RE = re.compile(r"/productimages/sku/s(\d{5,9})-([a-z0-9\-]+?)(?:-zoom|-\d+)?\.(?:jpg|jpeg|png|webp)", re.I)
PASSKEY_RE = re.compile(r"""passkey["']?\s*[:=]\s*["']([A-Za-z0-9]{20,60})["']""")
# Bazaarvoice 가 사이트마다 주는 설정 스크립트 (여기에 공개 열쇠 passkey 가 들어 있다)
BV_SCRIPT_RE = re.compile(r"""https?://(?:apps|display)\.(?:ugc\.)?bazaarvoice\.com/[^"'\s<>]+?\.js""")

DEFAULT_REVIEW_API: dict = {
    "url": "https://api.bazaarvoice.com/data/reviews.json",
    "params": {
        "Filter": "ProductId:{product_id}",
        "Sort": "SubmissionTime:desc",
        "Limit": "{size}",
        "Offset": "{offset}",
        "Include": "Products",
        "Stats": "Reviews",
        "passkey": "{passkey}",
        "apiversion": "5.4",
        "Locale": "en_US",
    },
    "page_size": 100,          # Bazaarvoice 한 번 최대 100개
    "max_pages": 50,
}


class Sephora(SiteAdapter):
    site = "sephora"
    base_url = "https://www.sephora.com"
    hosts = ("sephora.com",)

    def parse_id(self, url_or_id: str) -> str:
        s = url_or_id.strip()
        if BARE_RE.match(s):
            return s
        path = urlparse(s).path if "://" in s else s
        m = PID_RE.search(path + "?")
        if m:
            return m.group(1)
        raise ValueError(f"세포라 상품번호(P로 시작)를 찾을 수 없어요: {url_or_id}")

    @staticmethod
    def sku_from(url_or_id: str) -> str:
        q = parse_qs(urlparse(url_or_id).query) if "://" in url_or_id else {}
        return (q.get("skuId") or [""])[0]

    def product_url(self, pid: str, sku: str = "") -> str:
        return f"{self.base_url}/product/{pid}" + (f"?skuId={sku}" if sku else "")

    # ── 검색 ─────────────────────────────────────────
    def search(self, keyword: str, limit: int = 20) -> list[Product]:
        r = self.http.get(f"{self.base_url}/search?keyword={quote(keyword)}", referer=self.base_url + "/")
        items = self.products_from_html(r.text)
        if not items:
            save_debug(self.site, "search", r.text)
        return items[:limit]

    def products_from_html(self, html: str) -> list[Product]:
        out, seen = [], set()

        def walk(o: Any, depth: int = 0) -> None:
            if depth > 12 or len(out) >= 200:
                return
            if isinstance(o, dict):
                pid = o.get("productId")
                name = o.get("displayName") or o.get("productName")
                if isinstance(pid, str) and BARE_RE.match(pid) and isinstance(name, str) and pid not in seen:
                    seen.add(pid)
                    sku = o.get("currentSku") or {}
                    out.append(Product(
                        site=self.site, product_id=pid, currency="USD", name=name,
                        url=self.base_url + (o.get("targetUrl") or f"/product/{pid}"),
                        brand=str(o.get("brandName") or ""),
                        price=price_value(sku.get("listPrice") if isinstance(sku, dict) else None),
                        rating=_float(o.get("rating")), review_count=to_int(o.get("reviews")),
                        image_url=_abs(o.get("heroImage") or o.get("image450") or ""),
                    ))
                for v in o.values():
                    walk(v, depth + 1)
            elif isinstance(o, list):
                for v in o:
                    walk(v, depth + 1)

        for _, blob in embedded_json(html):
            walk(blob)
        return out

    # ── 상품 ─────────────────────────────────────────
    def product(self, product_id: str, details: bool = True) -> Product:
        pid = self.parse_id(product_id)
        sku = self.sku_from(product_id) or str(self.config.get("sku") or "")
        url = self.product_url(pid, sku)
        r = self.http.get(url, referer=self.base_url + "/")
        p = self.parse_product(pid, r.text, sku)
        if not p.name:
            save_debug(self.site, "product", r.text)
        self._pk_cache = self.config.get("bv_passkey") or _passkey(r.text)
        return p

    def parse_product(self, pid: str, html: str, sku: str = "") -> Product:
        soup = BeautifulSoup(html, "html.parser")
        blobs = embedded_json(html)
        prod = None
        for _, b in blobs:
            prod = deep_find_dict(b, lambda d: d.get("productId") == pid and ("currentSku" in d or "productDetails" in d))
            if prod:
                break
        prod = prod or {}
        details = prod.get("productDetails") or {}
        cur = prod.get("currentSku") or {}
        if sku and str(cur.get("skuId")) != sku:
            alt = deep_find_dict(prod, lambda d: str(d.get("skuId")) == sku and ("listPrice" in d or "ingredientDesc" in d))
            cur = alt or cur
        sku = sku or str(cur.get("skuId") or "")
        ld = (ld_products(blobs) or [{}])[0]

        def dat(name: str) -> str:
            t = soup.find(attrs={"data-at": name})
            return t.get_text(" ", strip=True) if t else ""

        p = Product(site=self.site, product_id=pid, url=self.product_url(pid, sku), currency="USD")
        p.name = details.get("displayName") or dat("product_name") or ld.get("name") or ""
        brand = details.get("brand") or prod.get("brand") or {}
        p.brand = (brand.get("displayName") if isinstance(brand, dict) else str(brand)) or dat("brand_name") or \
            _ld_brand(ld)
        if not p.name:
            h1 = soup.find("h1")
            if h1:
                full = h1.get_text(" ", strip=True)
                p.name = full[len(p.brand):].strip() if p.brand and full.startswith(p.brand) else full
        p.price = price_value(cur.get("salePrice") or cur.get("listPrice")) or price_value(_ld_price(ld))
        p.list_price = price_value(cur.get("listPrice"))
        p.rating = _float(prod.get("rating")) or _float(((ld.get("aggregateRating") or {}).get("ratingValue")))
        p.review_count = to_int(prod.get("reviews")) or to_int((ld.get("aggregateRating") or {}).get("reviewCount"))
        cat = prod.get("parentCategory") or {}
        crumbs = []
        while isinstance(cat, dict) and cat.get("displayName") and len(crumbs) < 6:
            crumbs.insert(0, cat["displayName"])
            cat = cat.get("parentCategory")
        if not crumbs:
            nav = soup.find("nav", attrs={"aria-label": "Breadcrumb"})
            crumbs = [a.get_text(strip=True) for a in nav.find_all("a")] if nav else []
        p.category = " > ".join(crumbs)

        # 전성분: JSON 의 ingredientDesc (예전 코드와 같은 값). 없으면 화면의 Ingredients 칸
        ing = cur.get("ingredientDesc") or self._ingredient_from_source(html, sku) or self._section_text(soup, "Ingredients")
        inci, highlights = split_inci(ing or "")
        p.ingredients = inci
        if highlights:
            p.extra["ingredient_highlights"] = highlights
        about = details.get("longDescription") or self._section_text(soup, "About the Product")
        usage = details.get("suggestedUsage") or self._section_text(soup, "How to Use")
        p.notice = [{"title": "Sephora product details", "items": {k: v for k, v in {
            "About the Product": strip_tags(about or ""), "Ingredients": strip_tags(ing or ""),
            "How to Use": strip_tags(usage or ""), "Size": str(cur.get("size") or ""),
            "Item": sku}.items() if v}}]

        gallery = self.gallery_images(html, sku, cur)
        p.image_url = gallery[0] if gallery else ""
        p.extra.update({"sku": sku, "gallery_images": gallery,
                        "highlights": [h.get("name") if isinstance(h, dict) else h for h in cur.get("highlights") or []]})
        p.extra["review_key_found"] = bool(self.config.get("bv_passkey") or _passkey(html))
        return p

    @staticmethod
    def _ingredient_from_source(html: str, sku: str) -> str:
        """예전 코드 방식: skuId 근처의 "ingredientDesc":"…" 값."""
        anchor = html.find(f'"skuId":"{sku}"') if sku else -1
        window = html[max(0, anchor - 200): anchor + 8000] if anchor != -1 else html
        m = re.search(r'"ingredientDesc"\s*:\s*"((?:[^"\\]|\\.)*)"', window)
        if not m:
            return ""
        try:
            return json.loads(f'"{m.group(1)}"')
        except ValueError:
            return m.group(1)

    @staticmethod
    def _section_text(soup: BeautifulSoup, heading: str) -> str:
        for h in soup.find_all(["h2", "h3"]):
            if h.get_text(strip=True).lower() == heading.lower():
                box = h.find_parent("button")
                nxt = (box or h).find_next_sibling()
                if nxt is None and box is not None:
                    nxt = box.find_next()
                if nxt is not None:
                    return nxt.get_text("\n", strip=True)
        return ""

    def gallery_images(self, html: str, sku: str, cur: dict) -> list[str]:
        """상품 사진(갤러리) 주소, 화면 순서. 가장 큰 크기(-zoom) 로."""
        urls = []
        for key in ("skuImages", "alternateImages"):
            v = cur.get(key)
            for d in (v if isinstance(v, list) else [v] if isinstance(v, dict) else []):
                if isinstance(d, dict):
                    src = d.get("imageUrl") or d.get("image1500") or d.get("image450") or ""
                    if src:
                        urls.append(_zoom(_abs(src)))
        if not urls and sku:
            # JSON 을 못 찾으면 페이지 글자 안의 사진 주소를 그대로 모은다 (main 먼저, 그다음 av-01, av-02 …)
            found = {}
            for m in SKU_IMG_RE.finditer(html):
                if m.group(1) == sku:
                    found.setdefault(m.group(2).lower(), None)
            names = sorted(found, key=lambda n: (n != "main", n))
            urls = [f"{self.base_url}/productimages/sku/s{sku}-{n}-zoom.jpg" for n in names]
        return dedupe(urls)

    # ── 리뷰 (Bazaarvoice) ──────────────────────────────
    def _passkey(self, html: str = "") -> str:
        pk = self.config.get("bv_passkey") or _passkey(html)
        if not pk:
            raise RuntimeError(
                "세포라 리뷰 서비스(Bazaarvoice)의 공개 열쇠(passkey)를 찾지 못했어요. 평소 크롬에서 상품 리뷰를 열고 "
                "개발자 도구 Network 에서 'reviews.json' 요청 주소의 passkey= 값을 beautyscope.json 의 "
                "sephora.bv_passkey 에 적어 주세요.")
        return pk

    def _passkey_from_bv_script(self, html: str) -> str:
        """페이지가 불러오는 Bazaarvoice 설정 스크립트에서 passkey 를 찾는다 (요청 1번)."""
        for src in dedupe(BV_SCRIPT_RE.findall(html or ""))[:2]:
            r = self.http.get(src, referer=self.base_url + "/", expect_html=False)
            pk = _passkey(r.text)
            if pk:
                log.info("리뷰 서비스 설정 스크립트에서 공개 열쇠를 찾았어요 (%s)", src.split("?")[0])
                return pk
        return ""

    def reviews(self, product_id: str, since: Optional[str] = None, max_reviews: int = 300,
                known_ids: Optional[set] = None) -> list[Review]:
        pid = self.parse_id(product_id)
        pk = getattr(self, "_pk_cache", "") or self.config.get("bv_passkey")
        if not pk:
            r = self.http.get(self.product_url(pid, self.sku_from(product_id)), referer=self.base_url + "/")
            pk = _passkey(r.text) or self._passkey_from_bv_script(r.text) or self._passkey("")
        api = {**DEFAULT_REVIEW_API, **(self.config.get("review_api") or {})}
        size = int(api.get("page_size", 100))
        out: list[Review] = []
        for page in range(int(api.get("max_pages", 50))):
            vals = {"product_id": pid, "size": size, "offset": page * size, "passkey": pk}
            params = {k: str(v).format(**vals) for k, v in api["params"].items()}
            r = self.http.get(api["url"], params=params, referer=self.base_url + "/", expect_html=False,
                              headers={"Accept": "application/json", "Origin": self.base_url})
            try:
                payload = r.json()
            except ValueError:
                save_debug(self.site, "reviews", r.text)
                break
            if payload.get("HasErrors"):
                save_debug(self.site, "reviews", r.text)
                raise RuntimeError(f"리뷰 서비스가 오류를 돌려줬어요: {str(payload.get('Errors'))[:300]}")
            batch = bazaarvoice_reviews(self.site, pid, payload)
            keep, reached = keep_newer(batch, since, known_ids)
            out += keep
            if page == 0:
                st = bazaarvoice_stats(payload, pid)
                log.info("리뷰 서비스 기준 전체 %s개, 평균 %s", st.get("total_results"), st.get("rating"))
            if reached or len(out) >= max_reviews or len(batch) < size:
                break
            if since and batch and batch[-1].date and batch[-1].date < since:
                break
        return out[:max_reviews]


def _passkey(html: str) -> str:
    m = PASSKEY_RE.search(html or "")
    return m.group(1) if m else ""


def _abs(src: str) -> str:
    if not src:
        return ""
    if src.startswith("//"):
        return "https:" + src
    if src.startswith("/"):
        return "https://www.sephora.com" + src
    return src


def _zoom(url: str) -> str:
    """세포라 사진 주소를 가장 큰 크기로: …-main-hero-300.jpg → …-main-zoom.jpg"""
    u = url.split("?")[0]
    return re.sub(r"(-(?:main|av-\d+))(?:-[a-z0-9]+)*?(?:-\d+)?\.(jpg|jpeg|png|webp)$", r"\1-zoom.\2", u, flags=re.I)


def _float(v: Any) -> Optional[float]:
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return None


def _ld_brand(ld: dict) -> str:
    b = ld.get("brand")
    return (b.get("name") if isinstance(b, dict) else b) or ""


def _ld_price(ld: dict) -> Any:
    off = ld.get("offers")
    if isinstance(off, list):
        off = off[0] if off else {}
    return (off or {}).get("price") or (off or {}).get("lowPrice")
