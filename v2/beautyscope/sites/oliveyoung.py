"""올리브영 어댑터.

확인된 사실 (2026-12-12, 브라우저로 화면 확인)
- 검색(getSearchMain.do)과 랭킹(getBestList.do)은 예전 방식(서버가 HTML 을 다 만들어 보냄) 페이지.
- 상품 상세는 새 디자인. 상품명/가격/평점/리뷰 수가 화면에 보이고, 리뷰 목록은 페이지가 뜬 뒤 따로 불러온다(JSON).
- 리뷰 탭 주소는 상세 주소 뒤에 &tab=review, 정렬 버튼에 '최신순' 이 있다.

아직 모르는 것
- 리뷰 JSON 의 정확한 주소와 구조. → `discover` 명령으로 찾고, 찾으면 beautyscope.json 의
  oliveyoung.review_api 에 적어 두면 그다음부터는 브라우저 없이 수집한다.
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..blocking import DailyCapReached
from ..jsonscan import extract_reviews, key_outline
from ..models import Product, Review
from .base import SiteAdapter

log = logging.getLogger("beautyscope.oliveyoung")

GOODS_RE = re.compile(r"goodsNo=([A-Z]\d{9,15})")
BARE_ID_RE = re.compile(r"^[A-Z]\d{9,15}$")
PRICE_RE = re.compile(r"(\d{1,3}(?:,\d{3})+|\d{3,7})\s*원")


def _int(s: Any) -> Optional[int]:
    if s is None:
        return None
    m = re.search(r"\d[\d,]*", str(s))
    return int(m.group().replace(",", "")) if m else None


NAME_KEYS = ("goodsName", "goodsNm", "productName", "prdtName")
BRAND_KEYS = ("brandName", "brandNm", "onlineBrandName", "onlBrndNm")
PRICE_KEYS = ("finalPrice", "salePrice", "salePrc", "finalPrc", "price")
LIST_PRICE_KEYS = ("normalPrice", "orgPrice", "originalPrice", "normPrc")
IMAGE_KEYS = ("imageUrl", "imgUrl", "thumbnailUrl", "goodsImage")


def _first(d: dict, keys: tuple[str, ...]) -> Any:
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


def _deep_find(obj: Any, keys: tuple[str, ...], depth: int = 0) -> Any:
    if depth > 12:
        return None
    if isinstance(obj, dict):
        for k in keys:
            if k in obj and obj[k] not in (None, "", [], {}):
                return obj[k]
        for v in obj.values():
            r = _deep_find(v, keys, depth + 1)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj[:100]:
            r = _deep_find(v, keys, depth + 1)
            if r is not None:
                return r
    return None


def _fill(template: Any, values: dict) -> Any:
    if isinstance(template, str):
        out = template
        for k, v in values.items():
            out = out.replace("{" + k + "}", str(v))
        return out
    if isinstance(template, dict):
        return {k: _fill(v, values) for k, v in template.items()}
    if isinstance(template, list):
        return [_fill(v, values) for v in template]
    return template


class OliveYoung(SiteAdapter):
    site = "oliveyoung"
    base_url = "https://www.oliveyoung.co.kr"

    # ── 주소 ──────────────────────────────────────────
    def parse_id(self, url_or_id: str) -> str:
        s = url_or_id.strip()
        m = GOODS_RE.search(s)
        if m:
            return m.group(1)
        if BARE_ID_RE.match(s):
            return s
        raise ValueError(f"올리브영 상품번호(goodsNo)를 찾을 수 없어요: {url_or_id}")

    def product_url(self, goods_no: str) -> str:
        return f"{self.base_url}/store/goods/getGoodsDetail.do?goodsNo={goods_no}"

    # ── 목록 (검색/랭킹): 서버가 만든 HTML 을 그대로 읽는다 ─────────
    def search(self, keyword: str, limit: int = 20) -> list[Product]:
        r = self.http.get(f"{self.base_url}/store/search/getSearchMain.do",
                          params={"query": keyword, "giftYn": "N"}, referer=self.base_url + "/store/main/main.do")
        return self.parse_cards(r.text, category=f"search:{keyword}")[:limit]

    def ranking(self, limit: int = 20) -> list[Product]:
        r = self.http.get(f"{self.base_url}/store/main/getBestList.do", referer=self.base_url + "/store/main/main.do")
        return self.parse_cards(r.text, category="ranking")[:limit]

    def parse_cards(self, html: str, category: str = "") -> list[Product]:
        """목록 HTML 에서 상품 카드를 읽는다. 카드가 안 보이면 페이지에 심어 둔 JSON 에서 찾는다."""
        items = self._parse_card_html(html, category)
        if not items:
            items = self._parse_embedded_products(html, category)
            if items:
                log.info("카드 HTML 대신 페이지 안 JSON 에서 상품 %d개를 읽었어요.", len(items))
        return items

    def _parse_card_html(self, html: str, category: str) -> list[Product]:
        soup = BeautifulSoup(html, "html.parser")
        seen: dict[str, Product] = {}
        order: list[str] = []
        # 링크 주소(goodsNo=) 또는 data-ref-goodsno / data-goodsno / data-goods-no 속성을 가진 요소
        sel = ("a[href*='goodsNo='], [data-ref-goodsno], [data-goodsno], [data-goods-no], "
               "[data-ref-goodsNo], [data-goodsNo]")
        for a in soup.select(sel):
            gid = None
            for attr in ("data-ref-goodsno", "data-goodsno", "data-goods-no"):
                v = a.get(attr)
                if v and BARE_ID_RE.match(v.strip()):
                    gid = v.strip()
                    break
            if not gid:
                m = GOODS_RE.search(a.get("href", "") or "")
                gid = m.group(1) if m else None
            if not gid:
                continue
            box = a.find_parent("li") or a.find_parent(class_=re.compile("prd_info")) or a.parent
            if gid in seen:
                continue
            brand = box.select_one(".tx_brand")
            name = box.select_one(".tx_name")
            org = box.select_one(".tx_org .tx_num") or box.select_one(".tx_org")
            cur = box.select_one(".tx_cur .tx_num") or box.select_one(".tx_cur")
            img = box.select_one("img")
            text = box.get_text(" ", strip=True)
            prices = [_int(p) for p in PRICE_RE.findall(text)]
            prices = [p for p in prices if p]
            p_cur = _int(cur.get_text()) if cur else (min(prices) if prices else None)
            p_org = _int(org.get_text()) if org else (max(prices) if len(prices) > 1 else None)
            name_txt = name.get_text(" ", strip=True) if name else ""
            brand_txt = brand.get_text(" ", strip=True) if brand else ""
            if not name_txt:
                # 이름 칸 클래스가 바뀐 경우: 같은 상자 안 링크 중 가장 긴 글자
                cands = [x.get_text(" ", strip=True) for x in box.select(f"a[href*='{gid}'], a[href*='goodsNo']")]
                cands += [p.get_text(" ", strip=True) for p in box.select("p")]
                name_txt = max(cands, key=len) if cands else ""
                if brand_txt and name_txt.startswith(brand_txt + " "):
                    name_txt = name_txt[len(brand_txt) + 1:]
            seen[gid] = Product(
                site=self.site, product_id=gid, url=self.product_url(gid), name=name_txt, brand=brand_txt,
                price=p_cur, list_price=p_org if p_org != p_cur else None, currency="KRW",
                image_url=(img.get("data-original") or img.get("src") or "") if img else "",
                category=category,
            )
            order.append(gid)
        return [seen[g] for g in order]

    def _parse_embedded_products(self, html: str, category: str) -> list[Product]:
        """새 디자인 페이지처럼 상품 목록이 HTML 카드가 아니라 스크립트 속 JSON 으로 오는 경우.

        __NEXT_DATA__ 같은 JSON 블록을 먼저 보고, 없으면 글자 그대로 "goodsNo":"A000..." 주변을 읽는다.
        """
        soup = BeautifulSoup(html, "html.parser")
        found: dict[str, Product] = {}
        order: list[str] = []

        def add(d: dict) -> None:
            gid = str(d.get("goodsNo") or d.get("goodsNumber") or "")
            if not BARE_ID_RE.match(gid) or gid in found:
                return
            name = str(_first(d, NAME_KEYS) or "")
            if not name:
                return
            price = _int(_first(d, PRICE_KEYS))
            org = _int(_first(d, LIST_PRICE_KEYS))
            img = _first(d, IMAGE_KEYS)
            found[gid] = Product(
                site=self.site, product_id=gid, url=self.product_url(gid), name=name,
                brand=str(_first(d, BRAND_KEYS) or ""), price=price,
                list_price=org if org and org != price else None, currency="KRW",
                image_url=str(img or ""), category=category,
            )
            order.append(gid)

        def walk(obj: Any, depth: int = 0) -> None:
            if depth > 15:
                return
            if isinstance(obj, dict):
                if "goodsNo" in obj or "goodsNumber" in obj:
                    add(obj)
                for v in obj.values():
                    walk(v, depth + 1)
            elif isinstance(obj, list):
                for v in obj:
                    walk(v, depth + 1)

        for sc in soup.find_all("script"):
            body = (sc.string or "").strip()
            if sc.get("id") == "__NEXT_DATA__" or "json" in (sc.get("type") or ""):
                try:
                    walk(json.loads(body))
                except Exception:
                    pass
        if found:
            return [found[g] for g in order]

        # 마지막 수단: 스크립트 글자 속 "goodsNo":"A..." 와 그 뒤 몇 백 글자에서 이름/가격 찾기
        raw = html.replace('\\"', '"')
        for m in re.finditer(r'"goods(?:No|Number)"\s*:\s*"([A-Z]\d{9,15})"', raw):
            gid = m.group(1)
            if gid in found:
                continue
            window = raw[max(0, m.start() - 600): m.end() + 1200]
            d: dict = {"goodsNo": gid}
            for k in NAME_KEYS + BRAND_KEYS + PRICE_KEYS + LIST_PRICE_KEYS + IMAGE_KEYS:
                km = re.search(r'"%s"\s*:\s*("((?:[^"\\]|\\.)*)"|\d+)' % re.escape(k), window)
                if km and k not in d:
                    d[k] = km.group(2) if km.group(2) is not None else km.group(1)
            add(d)
        return [found[g] for g in order]

    # ── 상품 상세 ──────────────────────────────────────
    def product(self, product_id: str) -> Product:
        gid = self.parse_id(product_id)
        url = self.product_url(gid)
        r = self.http.get(url, referer=self.base_url + "/store/main/main.do")
        p = self.parse_product(gid, r.text)
        if (not p.name or p.price is None) and self.allow_browser:
            log.info("HTML 만으로는 상품 정보가 부족해 브라우저로 한 번 그려서 읽습니다.")
            from ..browser import BrowserSession
            with BrowserSession() as b:
                self.store.count_request(self.site)
                b.goto(url, wait=4)
                rendered = self.parse_product(gid, b.rendered_html())
                for k, v in rendered.to_dict().items():
                    if v not in (None, "", {}) and getattr(p, k) in (None, "", {}):
                        setattr(p, k, v)
        return p

    def parse_product(self, gid: str, html: str) -> Product:
        soup = BeautifulSoup(html, "html.parser")
        p = Product(site=self.site, product_id=gid, url=self.product_url(gid), currency="KRW")

        def meta(prop: str) -> str:
            t = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
            return (t.get("content") or "").strip() if t else ""

        # 1) JSON-LD (검색엔진용 표준 상품 데이터) 가 있으면 가장 믿을 만하다
        for s in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(s.string or "")
            except Exception:
                continue
            for d in (data if isinstance(data, list) else [data]):
                if isinstance(d, dict) and "Product" in str(d.get("@type", "")):
                    p.name = p.name or str(d.get("name") or "")
                    b = d.get("brand")
                    p.brand = p.brand or (b.get("name") if isinstance(b, dict) else str(b or ""))
                    offers = d.get("offers") or {}
                    if isinstance(offers, list):
                        offers = offers[0] if offers else {}
                    p.price = p.price or _int(offers.get("price"))
                    agg = d.get("aggregateRating") or {}
                    p.rating = p.rating or (float(agg["ratingValue"]) if agg.get("ratingValue") else None)
                    p.review_count = p.review_count or _int(agg.get("reviewCount") or agg.get("ratingCount"))
                    img = d.get("image")
                    p.image_url = p.image_url or (img[0] if isinstance(img, list) and img else str(img or ""))

        # 2) Next.js 가 심어 두는 초기 데이터
        nd = soup.find("script", id="__NEXT_DATA__")
        if nd and nd.string:
            try:
                data = json.loads(nd.string)
                p.name = p.name or str(_deep_find(data, ("goodsName", "goodsNm", "productName")) or "")
                p.brand = p.brand or str(_deep_find(data, ("brandName", "brandNm", "onlineBrandName")) or "")
                p.price = p.price or _int(_deep_find(data, ("finalPrice", "salePrice", "salePrc", "price")))
                p.list_price = p.list_price or _int(_deep_find(data, ("normalPrice", "orgPrice", "originalPrice")))
                p.review_count = p.review_count or _int(_deep_find(data, ("reviewCount", "totalReviewCount", "gdasCnt")))
                rs = _deep_find(data, ("reviewScore", "ratingAverage", "avgScore"))
                p.rating = p.rating or (float(rs) if rs not in (None, "") else None)
            except Exception:
                pass

        # 3) 일반 메타 태그
        title = meta("og:title") or (soup.title.get_text(strip=True) if soup.title else "")
        title = re.sub(r"\s*\|\s*올리브영\s*$", "", title)
        p.name = p.name or title
        p.image_url = p.image_url or meta("og:image")
        p.price = p.price or _int(meta("product:price:amount"))

        # 4) 화면 글자 (브라우저로 그린 HTML 에서 주로 쓰임)
        h3 = soup.select_one("main h3") or soup.select_one("h3")
        if not p.name and h3:
            p.name = h3.get_text(" ", strip=True)
        text = soup.get_text(" ", strip=True)
        if p.rating is None:
            m = re.search(r"평점\s*([0-5](?:\.\d)?)", text) or re.search(r"([0-5]\.\d)\s*\|?\s*리뷰\s*[\d,]+\s*건", text)
            p.rating = float(m.group(1)) if m else None
        if p.review_count is None:
            m = re.search(r"리뷰\s*([\d,]+)\s*건", text)
            p.review_count = _int(m.group(1)) if m else None
        if p.price is None and h3 is not None:
            area = h3.find_parent()
            for _ in range(3):
                if area is not None and len(PRICE_RE.findall(area.get_text(" ", strip=True))) >= 1:
                    break
                area = area.find_parent() if area is not None else None
            prices = [_int(x) for x in PRICE_RE.findall(area.get_text(" ", strip=True))] if area is not None else []
            prices = [x for x in prices if x]
            if prices:
                p.price = min(prices)
                p.list_price = max(prices) if max(prices) != min(prices) else None
        crumbs = [a.get_text(strip=True) for a in soup.select("main a[href*='dispCatNo'], .loc_history a")]
        p.category = " > ".join(dict.fromkeys(c for c in crumbs if c))[:200]
        return p

    # ── 리뷰 ──────────────────────────────────────────
    def reviews(self, product_id: str, since: Optional[str] = None, max_reviews: int = 300) -> list[Review]:
        gid = self.parse_id(product_id)
        api = self.config.get("review_api")
        if api:
            return self._reviews_http(gid, api, since, max_reviews)
        if not self.allow_browser:
            raise RuntimeError(
                "리뷰 데이터 주소(review_api)가 아직 설정되지 않았어요. 먼저 `discover` 로 찾거나 --browser 를 허용하세요."
            )
        return self._reviews_browser(gid, since, max_reviews)

    def _reviews_http(self, gid: str, api: dict, since: Optional[str], max_reviews: int) -> list[Review]:
        out: list[Review] = []
        seen: set[str] = set()
        page = int(api.get("first_page", 1))
        size = int(api.get("page_size", 20))
        method = api.get("method", "GET").upper()
        for _ in range(int(api.get("max_pages", 200))):
            vals = {"goods_no": gid, "page": page, "size": size}
            url = _fill(api["url"], vals)
            r = self.http.request(method, url, params=_fill(api.get("params"), vals),
                                  json_body=_fill(api.get("body"), vals) if method != "GET" else None,
                                  headers=api.get("headers"), referer=self.product_url(gid) + "&tab=review",
                                  expect_html=False)
            try:
                payload = r.json()
            except Exception:
                log.warning("리뷰 응답이 JSON 이 아니에요 (HTTP %s). 설정을 확인하세요.", r.status)
                break
            batch = [rv for rv in extract_reviews(self.site, gid, payload) if rv.review_id not in seen]
            if not batch:
                break
            for rv in batch:
                seen.add(rv.review_id)
                if since and rv.date and rv.date < since:
                    continue
                out.append(rv)
            if len(out) >= max_reviews:
                break
            dates = [rv.date for rv in batch if rv.date]
            if since and dates and min(dates) < since:
                break
            page += 1
        return out[:max_reviews]

    def _reviews_browser(self, gid: str, since: Optional[str], max_reviews: int) -> list[Review]:
        from ..browser import BrowserSession
        collected: dict[str, Review] = {}
        hint: Optional[dict] = None

        def harvest() -> None:
            nonlocal hint
            for c in b.captured:
                got = extract_reviews(self.site, gid, c.payload)
                if got and hint is None:
                    hint = {"method": c.method, "url": c.url, "post_data": c.post_data}
                for rv in got:
                    collected.setdefault(rv.review_id, rv)
            b.captured.clear()

        def done() -> bool:
            harvest()
            if self.store.requests_today(self.site) >= self.http.s.daily_cap:
                raise DailyCapReached("오늘 요청 한도에 도달해 리뷰 수집을 멈췄어요.")
            self.store.count_request(self.site)
            fresh = [r for r in collected.values() if not since or not r.date or r.date >= since]
            if len(fresh) >= max_reviews:
                return True
            dates = [r.date for r in collected.values() if r.date]
            return bool(since and dates and min(dates) < since)

        with BrowserSession() as b:
            self.store.count_request(self.site)
            b.goto(self.product_url(gid) + "&tab=review", wait=4)
            if not b.click_text("최신순"):
                log.warning("'최신순' 버튼을 못 찾았어요. 기본 정렬로 진행합니다.")
            b.scroll_until(done, max_scrolls=80, pause=2.0)
            harvest()

        if hint:
            self._save_hint(gid, hint)
        else:
            log.warning("리뷰 JSON 을 하나도 잡지 못했어요. `discover` 보고서를 확인해 주세요.")
        out = sorted(collected.values(), key=lambda r: r.date, reverse=True)
        if since:
            out = [r for r in out if not r.date or r.date >= since]
        return out[:max_reviews]

    def _save_hint(self, gid: str, hint: dict) -> None:
        path = Path(self.store.path).parent / "oliveyoung_review_api_hint.json"
        path.write_text(json.dumps({"goods_no": gid, **hint}, ensure_ascii=False, indent=2), encoding="utf-8")
        log.info("리뷰 데이터 주소 후보를 %s 에 저장했어요. 확인 후 beautyscope.json 의 review_api 에 옮기면 "
                 "다음부터 브라우저 없이 수집돼요.", path)

    # ── 데이터 주소 찾기 ───────────────────────────────
    def discover(self, product_id: str, out_dir: str = "data") -> dict:
        """상품 페이지와 리뷰 탭을 열고, 페이지가 받아오는 JSON 주소를 전부 기록한다."""
        from ..browser import BrowserSession
        gid = self.parse_id(product_id)
        report: dict = {"goods_no": gid, "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"), "responses": []}
        with BrowserSession() as b:
            self.store.count_request(self.site)
            b.goto(self.product_url(gid), wait=4)
            clicked_tab = b.click_text(re.compile("리뷰"))
            clicked_sort = b.click_text("최신순")
            for _ in range(3):
                b.page.mouse.wheel(0, 4000)
                time.sleep(2)
                b.check_blocked()
                self.store.count_request(self.site)
            report["clicked_review_tab"] = clicked_tab
            report["clicked_latest_sort"] = clicked_sort
            for c in b.captured:
                revs = extract_reviews(self.site, gid, c.payload)
                report["responses"].append({
                    "method": c.method, "status": c.status, "url": c.url, "post_data": c.post_data,
                    "looks_like_reviews": len(revs),
                    "sample_review_fields": {k: v for k, v in (revs[0].to_dict().items() if revs else []) if k not in ("raw", "author")},
                    "json_outline": key_outline(c.payload, depth=3),
                })
        report["responses"].sort(key=lambda x: -x["looks_like_reviews"])
        best = next((x for x in report["responses"] if x["looks_like_reviews"]), None)
        report["best_review_candidate"] = {k: best[k] for k in ("method", "url", "post_data")} if best else None
        out = Path(out_dir) / f"discover_oliveyoung_{gid}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        report["report_path"] = str(out)
        return report
