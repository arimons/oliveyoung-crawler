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
- 리뷰: 세포라는 Bazaarvoice 리뷰 서비스를 쓴다. 공개용 열쇠(passkey)는 수집기가 스스로 찾는다
  (상품 페이지 → 페이지 스크립트 → 브라우저 허용 시 화면이 보내는 리뷰 요청 주소). 찾으면 data/site_keys.json 에 저장.
  2026-12-13 맥: --no-browser 로는 페이지·스크립트에서 못 찾았고, 화면 없는 브라우저는 Access Denied 로 막힘.
  → 사용자의 예전 코드가 쓰던 자리("bvApi_rwdRating_desktop_read" 의 "token")를 먼저 보게 고침. 세포라는 브라우저로 찾지 않음.
- 2026-12-13 맥: 페이지 JSON 에서 평점·리뷰 수가 비어 나옴 → 화면 글자, 리뷰 서비스 통계 순으로 채운다.
- 세포라 상품 설명은 글이라 '상세 설명 이미지'는 없다(0장이 정상). 사진은 extra.gallery_images.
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
from .common import (KEY_PATTERNS, bazaarvoice_reviews, bazaarvoice_stats, browser_capture_urls, dedupe, deep_find,
                     deep_find_dict, embedded_json, keep_newer, ld_products, load_site_keys, price_value, save_debug,
                     save_site_keys, script_urls, split_inci, strip_tags, to_int)

log = logging.getLogger("beautyscope.sephora")

PID_RE = re.compile(r"(?:^|[-/])(P\d{4,8})(?:$|[?#/&])")
BARE_RE = re.compile(r"^P\d{4,8}$")
# 2026-12-13 실제 세포라 페이지의 Brightcove 계정 번호. 페이지에서 계정 번호를 못 찾을 때만 쓴다.
BRIGHTCOVE_ACCOUNT = "6072792324001"
SKU_IMG_RE = re.compile(r"/productimages/sku/s(\d{5,9})-([a-z0-9\-]+?)(?:-zoom|-\d+)?\.(?:jpg|jpeg|png|webp)", re.I)
PASSKEY_RE = KEY_PATTERNS["passkey"]
# Bazaarvoice 가 사이트마다 주는 설정 스크립트 (여기에 공개 열쇠 passkey 가 들어 있다)
BV_SCRIPT_RE = re.compile(r"""https?://(?:apps|display)\.(?:ugc\.)?bazaarvoice\.com/[^"'\s<>]+?\.js""")

# 리뷰 서비스(Bazaarvoice) 정렬 값
BV_SORTS = {"latest": "SubmissionTime:desc", "useful": "Helpfulness:desc", "low_rating": "Rating:asc"}


def balanced_plan(max_reviews: int) -> list[tuple[str, str, int]]:
    """올리브영과 같은 비율(도움 40% · 낮은 별점 40% · 최신 20%). 세포라는 정렬별 개수 한도가 없다."""
    if max_reviews <= 0:
        return []
    useful = round(max_reviews * 0.4)
    low = round(max_reviews * 0.4)
    latest = max(0, max_reviews - useful - low)
    return [(k, label, n) for k, label, n in (("useful", "도움순", useful), ("low_rating", "낮은 별점순", low),
                                              ("latest", "최신순", latest)) if n > 0]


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
        url = f"{self.base_url}/search?keyword={quote(keyword)}"
        r = self.http.get(url, referer=self.base_url + "/")
        items = self.products_from_html(r.text)
        if not items:
            # 2026-12-13 맥: 검색 페이지가 2.5KB 짜리 작은 응답(화면이 뜬 뒤 목록을 따로 불러오는 형태로 보임)
            save_debug(self.site, "search", r.text)
            if self.allow_browser:
                items = self._search_browser(url)
        return items[:limit]

    def _search_browser(self, url: str) -> list[Product]:
        from ..browser import BrowserSession
        with BrowserSession(locale="en-US") as b:
            b.goto(url, wait=5)
            html = b.rendered_html()
            items = self.products_from_html(html)
            seen = {p.product_id for p in items}
            for c in b.captured:                 # 화면이 따로 불러온 목록 JSON
                for p in self.products_from_html("<script type=\"application/json\">" + json.dumps(c.payload).replace("</", "<\\/") + "</script>"):
                    if p.product_id not in seen:
                        seen.add(p.product_id)
                        items.append(p)
            if not items:                         # 마지막으로 화면의 상품 링크
                for m in re.finditer(r'href="(/product/[^"]*?-(P\d{4,8})[^"]*)"', html):
                    if m.group(2) not in seen:
                        seen.add(m.group(2))
                        items.append(Product(site=self.site, product_id=m.group(2), url=self.base_url + m.group(1),
                                             currency="USD"))
        return items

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
        self._page = (pid, r.text)
        if p.rating is None or p.review_count is None:
            # 페이지 JSON 에 평점·리뷰 수가 없으면 리뷰 서비스 통계에서 (요청 1번, 열쇠를 브라우저 없이 찾을 수 있을 때)
            pk = self.review_key(pid, sku, use_browser=False)
            if pk:
                st = self.review_stats(pid, pk)
                p.rating = p.rating if p.rating is not None else st.get("rating")
                p.review_count = p.review_count if p.review_count is not None else st.get("review_count")
                p.extra["rating_source"] = "bazaarvoice"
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
        videos = self.videos(html)
        if videos:
            p.extra["videos"] = videos
            ids = self.video_ids(videos)
            if ids:
                p.extra["video_ids"] = ids
        p.extra["review_key_found"] = bool(self.config.get("bv_passkey") or _passkey(html))
        if p.rating is None or p.review_count is None:     # 화면 글자에서 (예: "4.6 out of 5 stars", "322 reviews")
            text = soup.get_text(" ", strip=True)[:60000]
            m = re.search(r"(\d(?:\.\d+)?)\s*out of 5 stars", text)
            n = re.search(r"([\d,.]+K?)\s+Reviews?\b", text, re.I)
            p.rating = p.rating if p.rating is not None else (_float(m.group(1)) if m else None)
            p.review_count = p.review_count if p.review_count is not None else (to_int(n.group(1)) if n else None)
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
        if sku:
            # 페이지 글자 안의 같은 상품 사진도 더한다. 예전 수집기가 캐러셀(사진 눌렀을 때 열리는 확대 보기)에서
            # 모으던 사진이 main, av-01, av-02 … 이고, JSON 목록에 빠진 것이 있어도 여기서 채워진다.
            found = []
            for m in re.finditer(r"/productimages/sku/s" + re.escape(sku) + r"-[A-Za-z0-9\-]+\.(?:jpg|jpeg|png|webp)", html.replace("\\/", "/"), re.I):
                u = _zoom(self.base_url + m.group(0))
                if re.search(r"-(main|av-\d+)-zoom\.", u, re.I) and u not in found:
                    found.append(u)
            found.sort(key=lambda u: (0, 0) if "-main-" in u else (1, int(re.search(r"-av-(\d+)", u).group(1))))
            urls += [u for u in found if u not in urls]
        return dedupe(urls)

    @staticmethod
    def videos(html: str) -> list[str]:
        """캐러셀에 같이 나오는 상품 영상 주소 (예전 sephora.py 와 같은 방식으로 페이지 글자에서 찾음). 영상 파일은 받지 않고 주소만 저장.

        세포라 영상은 Brightcove 에 올라가 있어서 한 영상이 세포라 주소(sephora.com/<영상 번호>)와
        Brightcove 플레이어 주소(players.brightcove.net/<계정>/<플레이어>/index.html?videoId=<영상 번호>)로 함께 나온다.
        영상 번호로 묶어 한 번만 저장하고, 주소는 모두 Brightcove 플레이어 주소로 통일한다 (2026-12-13 사용자 결정).
        """
        text = html.replace("\\/", "/").replace("\\u0026", "&").replace("&amp;", "&")
        bc = re.search(r"players\.brightcove\.net/(\d+)/([A-Za-z0-9_\-]+)/", text)
        acct = re.search(r'(?:data-account|"accountId"|"brightcoveAccountId")\s*[=:]\s*"?(\d{6,})', text)
        account = bc.group(1) if bc else (acct.group(1) if acct else BRIGHTCOVE_ACCOUNT)
        player = bc.group(2) if bc else "default_default"
        out: list[str] = []
        seen: set[str] = set()
        cands = [m.group(1) for m in re.finditer(r'"(?:embedUrl|contentUrl|videoUrl|video_url|videoFile|filePath)"\s*:\s*"((?:[^"\\]|\\.)+)"', html, re.I)]
        cands += [m.group(0) for m in re.finditer(r'https?:(?:\\?/){2}[^"\'<>\s]+?(?:\.mp4|\.m3u8|youtube\.com/(?:watch|embed|shorts)[^"\'<>\s]*|youtu\.be/[^"\'<>\s]+|vimeo\.com/[^"\'<>\s]+|players\.brightcove\.net/[^"\'<>\s]+)', html, re.I)]
        for c in cands:
            u = _abs(c.replace("\\/", "/").replace("\\u0026", "&").replace("&amp;", "&"))
            low = u.lower()
            # 세포라 productVideos 의 videoUrl 은 https://www.sephora.com/<영상 번호> 형식이라 따로 허용한다.
            sephora_video = "sephora.com/" in low and re.search(r"/\d{6,}$", u) is not None
            if not low.startswith("http") or not (sephora_video or any(t in low for t in (".mp4", ".m3u8", "youtube.com", "youtu.be", "vimeo.com", "brightcove"))):
                continue
            m_id = re.search(r"/(\d{6,})$", u) if sephora_video else re.search(r"brightcove.*[?&]videoId=(\d+)", u, re.I)
            if m_id:
                key = m_id.group(1)
                u = f"https://players.brightcove.net/{account}/{player}/index.html?videoId={key}"
            else:
                key = u
            if key not in seen:
                seen.add(key)
                out.append(u)
        return out[:10]

    @staticmethod
    def video_ids(urls: list[str]) -> list[str]:
        """Brightcove 영상 번호만 따로 (주소가 바뀌어도 이 번호로 같은 영상을 찾을 수 있다)."""
        return [m.group(1) for u in urls for m in [re.search(r"[?&]videoId=(\d+)", u)] if m]

    # ── 리뷰 (Bazaarvoice) ──────────────────────────────
    def review_key(self, pid: str, sku: str = "", use_browser: bool = True) -> str:
        """리뷰 서비스 공개 열쇠(passkey)를 스스로 찾는다. 순서: 설정 → 저장된 값 → 상품 페이지 → 페이지 스크립트 → 브라우저."""
        pk = self.config.get("bv_passkey") or getattr(self, "_pk_cache", "") or load_site_keys(self.site).get("bv_passkey")
        if pk:
            self._pk_cache = pk
            return pk
        page = getattr(self, "_page", None)
        html = page[1] if page and page[0] == pid else \
            self.http.get(self.product_url(pid, sku), referer=self.base_url + "/").text
        pk = _passkey(html) or self._passkey_from_scripts(html)
        if not pk:
            save_debug(self.site, "product_nokey", html)
        if not pk and use_browser and self.allow_browser:
            log.info("리뷰 서비스 열쇠를 글자에서 못 찾아서, 화면 없는 브라우저로 상품 페이지를 한 번 열어 찾아요.")
            for u in browser_capture_urls(self.product_url(pid, sku), "bazaarvoice.com"):
                pk = _passkey(u)
                if pk:
                    break
        if pk:
            self._pk_cache = pk
            save_site_keys(self.site, {"bv_passkey": pk})
        return pk or ""

    def _passkey_from_scripts(self, html: str) -> str:
        """페이지가 불러오는 스크립트(Bazaarvoice 설정 먼저, 그다음 세포라 화면 스크립트 몇 개)에서 passkey 찾기."""
        cands = dedupe(BV_SCRIPT_RE.findall(html or "") + script_urls(
            html, self.base_url, prefer=("bazaarvoice", "bv", "review", "product", "main"), limit=5))
        for src in cands[:6]:
            try:
                r = self.http.get(src, referer=self.base_url + "/", expect_html=False)
            except Exception as e:      # 스크립트 하나 못 받는 건 넘어감 (차단이면 위에서 멈춤)
                if type(e).__name__ in ("BlockedError", "DailyCapReached", "RateLimitedError"):
                    raise
                continue
            text = r.text or ""
            for m in PASSKEY_RE.finditer(text):
                near = text[max(0, m.start() - 400): m.end() + 400].lower()
                if "bazaarvoice" in near or "bv" in near or "review" in near or "bazaarvoice" in src:
                    log.info("스크립트에서 리뷰 서비스 열쇠를 찾았어요 (%s)", src.split("?")[0])
                    return m.group(1)
        return ""

    def review_stats(self, pid: str, pk: str) -> dict:
        api = {**DEFAULT_REVIEW_API, **(self.config.get("review_api") or {})}
        vals = {"product_id": pid, "size": 1, "offset": 0, "passkey": pk}
        try:
            r = self.http.get(api["url"], params={k: str(v).format(**vals) for k, v in api["params"].items()},
                              referer=self.base_url + "/", expect_html=False,
                              headers={"Accept": "application/json", "Origin": self.base_url})
            st = bazaarvoice_stats(r.json(), pid)
        except ValueError:
            return {}
        if st.get("review_count") is None:
            st["review_count"] = st.get("total_results")
        return st

    supports_review_sort = True

    def reviews(self, product_id: str, since: Optional[str] = None, max_reviews: int = 300,
                known_ids: Optional[set] = None, sort: str = "latest") -> list[Review]:
        """sort: latest(최신순) · useful(도움순) · low_rating(별점 낮은 순) · balanced(도움 40 · 낮은 별점 40 · 최신 20).
        세포라 리뷰 서비스(Bazaarvoice)의 Sort 값으로 받는다. 올리브영과 달리 비로그인 개수 한도가 없다."""
        pid = self.parse_id(product_id)
        # 2026-12-13 맥: 화면 없는 브라우저는 세포라가 Access Denied 로 막음 → 세포라는 브라우저로 열쇠를 찾지 않는다
        pk = self.review_key(pid, self.sku_from(product_id), use_browser=False)
        if not pk:
            raise RuntimeError("세포라 리뷰 서비스(Bazaarvoice)의 공개 열쇠를 페이지와 스크립트에서 못 찾았어요. "
                               "data/debug/ 에 상품 페이지를 저장했어요.")
        api = {**DEFAULT_REVIEW_API, **(self.config.get("review_api") or {})}
        if sort != "balanced":
            return self._reviews_once(pid, pk, api, BV_SORTS.get(sort, BV_SORTS["latest"]), max_reviews,
                                      since, known_ids, set())
        out: list[Review] = []
        seen: set[str] = set()
        parts = []
        for key, label, quota in balanced_plan(max_reviews):
            bucket = self._reviews_once(pid, pk, api, BV_SORTS[key], quota, since, known_ids, seen)
            out += bucket
            parts.append(f"{label} {len(bucket)}")
        self.last_review_stop = " · ".join(parts)
        return out[:max_reviews]

    def _reviews_once(self, pid: str, pk: str, api: dict, bv_sort: str, quota: int, since: Optional[str],
                      known_ids: Optional[set], seen: set) -> list[Review]:
        """정렬 하나로 quota 개까지. 최신순만 저장된 리뷰·since 에 닿으면 멈추고, 다른 정렬은 이미 받은 것만 건너뛴다."""
        chronological = bv_sort.startswith("SubmissionTime")
        size = min(int(api.get("page_size", 100)), max(1, quota))
        known = set(known_ids or ())
        out: list[Review] = []
        for page in range(int(api.get("max_pages", 50))):
            if len(out) >= quota:
                break
            vals = {"product_id": pid, "size": size, "offset": page * size, "passkey": pk}
            params = {k: str(v).format(**vals) for k, v in api["params"].items()}
            params["Sort"] = bv_sort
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
            if page == 0 and not seen and not out:
                st = bazaarvoice_stats(payload, pid)
                log.info("리뷰 서비스 기준 전체 %s개, 평균 %s", st.get("total_results"), st.get("rating"))
            if chronological:
                keep, reached = keep_newer(batch, since, known_ids)
            else:
                keep, reached = [rv for rv in batch if rv.review_id not in known], False
            keep = [rv for rv in keep if rv.review_id not in seen]
            seen.update(rv.review_id for rv in keep)
            out += keep[:quota - len(out)]
            if reached or len(batch) < size:
                break
            if chronological and since and batch and batch[-1].date and batch[-1].date < since:
                break
        return out


def _passkey(html: str) -> str:
    """세포라 페이지 글자에서 리뷰 서비스 공개 열쇠.

    사용자의 예전 코드(sephora.py, _extract_bazaarvoice_token)가 쓰던 자리를 먼저 본다:
    페이지 JSON 의 "bvApi_rwdRating_desktop_read": {..."token": "<열쇠>"} (모바일은 bvApi_rwdRating_mWeb_read).
    그다음 passkey=… 꼴.
    """
    html = html or ""
    for name in ("bvApi_rwdRating_desktop_read", "bvApi_rwdRating_mWeb_read", r"bvApi_[A-Za-z_]*read"):
        m = re.search(r'"' + name + r'"\s*:\s*\{[^}]*?"token"\s*:\s*"([^"\\]{16,120})"', html)
        if m:
            return m.group(1)
    m = PASSKEY_RE.search(html)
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
