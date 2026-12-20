"""아마존(미국) 어댑터.

확인된 사실
- 목표 상품: https://www.amazon.com/IOPE-Stem-Clinical-Recovery-Serum/dp/B0GMRSG6YF
  ("IOPE XMD Stem III Clinical Recovery Serum, 1.01 fl. oz.", 2026-12-13 웹 검색). 상품 번호는 /dp/ 뒤 10글자(ASIN).
- 이 세션의 클라우드 브라우저는 amazon.com 을 열 수 없어서 화면 구조는 아마존 상품 페이지의 오래된 공통 구조
  (#productTitle, #landingImage, 'colorImages', #aplus, #important-information, data-hook="review")를 따랐다.
  맥에서 처음 돌릴 때 이름이 비면 응답을 data/debug/ 에 저장하니 그 파일로 고친다.

수집 범위
- 사진: 상품 갤러리 큰 사진(hiRes) → extra["gallery_images"].
- 상세 설명 이미지: 'From the brand' / 'Product description' 의 A+ 이미지 → detail_images (올리브영처럼 이어 붙임).
- 전성분: 'Important information' 의 Ingredients 칸(아래 칸 또는 위쪽 '빠른 보기' 사본), 상품 정보 표의 Ingredients 줄,
  'About this item'·상품 설명·A+ 글 속 'Ingredients: …' (find_ingredients). 2026-12-13 맥에서 받은 IOPE 페이지는
  글 어디에도 전성분이 없었다(핵심 성분 소개와 판매자가 채운 'Active Ingredients: Retinol' 뿐) → ingredients_missing.
- 리뷰: 2026-12-13 맥에서 받은 페이지는 리뷰 칸이 'Sign in to see customer reviews' 였다(리뷰 글 0개).
  로그인 없이 보이는 것: 별점 분포(%), 'Customers say' 요약, 항목별(보습·효과·광채 …) 언급 수·긍부정 수·요약과
  리뷰 발췌문 몇 줄(리뷰 번호 포함) → product 가 extra 에 저장. 리뷰 글이 페이지에 있으면 reviews 가 읽는다.
- 리뷰 전문(2026-12-20 추가): 로그인 쿠키 파일(cookies.txt)을 정해 주면 그 로그인 상태로 리뷰 목록
  /product-reviews/<ASIN>/ 을 쪽마다 받는다. 정렬 × 별점 필터마다 최대 10쪽(100개)이라 나눠 받는다.
  로그인 화면으로 넘겨지면 SignInRequired 로 멈추고 쿠키 파일을 새로 받으라고 알린다(로그인을 대신 하지 않음).
  클라우드에서는 amazon.com 에 닿지 못해 이 부분은 만든 예시 화면으로만 시험했다. 실제 화면 구조는 맥에서 확인.
- 'Robot Check' 화면이 나오면 풀지 않고 멈춘다(blocking.py).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime
from typing import Optional
from urllib.parse import quote, urlencode, urlparse

from bs4 import BeautifulSoup

from ..blocking import SignInRequired
from ..cookies import domain_matches, load_cookie_file
from ..models import Product, Review
from .base import SiteAdapter
from .common import dedupe, keep_newer, price_value, save_debug, split_inci, to_int

log = logging.getLogger("beautyscope.amazon")

ASIN_RE = re.compile(r"(?:/dp/|/gp/product/|/gp/aw/d/|/product-reviews/|asin=)([A-Z0-9]{10})(?=$|[/?&#])", re.I)
BARE_RE = re.compile(r"^(?=.*\d)[A-Z0-9]{10}$", re.I)
HIRES_RE = re.compile(r'"hiRes"\s*:\s*"(https://[^"]+)"')
LARGE_RE = re.compile(r'"large"\s*:\s*"(https://[^"]+)"')
PIXEL = ("grey-pixel", "transparent-pixel", "pixel.gif", "spacer", "1x1")
# 'Important information' 이 실리는 곳: 아래쪽 칸(옛 이름·새 이름), 위쪽 빠른 보기 사본, 식품형 성분 칸
INFO_BOXES = ("#important-information, #importantInformation_feature_div, #pqv-important-information,"
              " #nutritionalInfoAndIngredients_feature_div")
# 전성분 칸 이름. 'Key Ingredients' 는 핵심 성분 소개라서 뺀다.
ING_LABEL_RE = re.compile(r"^(?:full |complete |all )?(?:(?:in)?active )?ingredients?(?: list)?\s*:?$", re.I)
INLINE_ING_RE = re.compile(r"(?<![A-Za-z] )(?<![A-Za-z])((?:full |complete )?(?:(?:in)?active )?ingredients?(?: list)?)\s*[:：]\s*",
                           re.I)
STOP_RE = re.compile(r"\n\s*\n|\b(?:Directions|How to use|Caution|Warnings?|Safety Information|Legal Disclaimer|"
                     r"Key Ingredients?|Free of|Size)\s*[:：]", re.I)
SKIP_IDS = re.compile(r"customer-reviews|cm-cr-|reviewsMedley|ask-btf|nile-inline|sims-|similarities|"
                      r"rhf|sp_detail|desktop-dp-sims|anonCarousel|HLCXComparisonWidget|navFooter")


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("‎", "").replace("‏", "")).strip()


class Amazon(SiteAdapter):
    site = "amazon"
    base_url = "https://www.amazon.com"
    hosts = ("amazon.com",)

    def parse_id(self, url_or_id: str) -> str:
        s = url_or_id.strip()
        if BARE_RE.match(s):
            return s.upper()
        m = ASIN_RE.search(s)
        if m:
            return m.group(1).upper()
        raise ValueError(f"아마존 상품번호(ASIN, /dp/ 뒤 10글자)를 찾을 수 없어요: {url_or_id}")

    def product_url(self, asin: str) -> str:
        return f"{self.base_url}/dp/{asin}"

    # ── 로그인 쿠키 ──────────────────────────────────
    # 리뷰 전문 목록(/product-reviews/)은 로그인한 사람에게만 보인다. 브라우저에서 수집용 계정으로 로그인한 뒤
    # 확장 "Get cookies.txt LOCALLY" 로 내보낸 cookies.txt 를 읽어 그 로그인 상태로 요청한다.
    # 파일 위치 (앞쪽 우선): --amazon-cookies 옵션(=환경변수 BEAUTYSCOPE_AMAZON_COOKIES),
    #   beautyscope.json 의 amazon.cookies_file, 기본 위치 ~/.config/beautyscope/amazon-cookies.txt
    # 쿠키 값은 로그에 쓰지 않는다. amazon.com 쿠키만 쓰고, amazon.com 주소에만 보낸다.
    DEFAULT_COOKIE_FILE = "~/.config/beautyscope/amazon-cookies.txt"
    COOKIE_ENV = "BEAUTYSCOPE_AMAZON_COOKIES"
    LOGIN_COOKIES = ("at-main", "sess-at-main", "x-main", "session-token")

    def cookie_file(self) -> str:
        """쓸 쿠키 파일 경로 (없으면 빈 글자). 옵션·설정으로 정했는데 파일이 없으면 오류로 알린다."""
        explicit = os.environ.get(self.COOKIE_ENV) or (self.config or {}).get("cookies_file") or ""
        if explicit:
            return os.path.expanduser(explicit)
        default = os.path.expanduser(self.DEFAULT_COOKIE_FILE)
        return default if os.path.isfile(default) else ""

    def _load_cookies(self) -> dict:
        if getattr(self, "_cookies", None) is not None:
            return self._cookies
        path = self.cookie_file()
        self._cookies = {}
        self.cookie_path = path
        if path:
            self._cookies = load_cookie_file(path, "amazon.com")
            has_login = any(k in self._cookies for k in self.LOGIN_COOKIES)
            log.info("아마존 쿠키 파일 %s: amazon.com 쿠키 %d개, 로그인 쿠키 %s.", path, len(self._cookies),
                     "있음" if has_login else "없음")
            if not has_login:
                log.warning("이 파일에는 로그인 쿠키(at-main, session-token 등)가 없어요. 로그인한 창에서 내보낸 파일인지 확인해 주세요.")
        return self._cookies

    @property
    def signed_in(self) -> bool:
        return bool(self._load_cookies())

    def _cookie_header(self) -> str:
        jar = dict(self._load_cookies())
        # 2026-12-13 맥(한국)에서 가격이 77941 로 나옴 = 아마존이 접속 위치를 보고 원화로 보여 준 것.
        # i18n-prefs 는 화면 오른쪽 위 '통화 선택'이 쓰는 설정 쿠키라, USD 로 달라고 요청한다.
        jar.update({"i18n-prefs": "USD", "lc-main": "en_US"})
        return "; ".join(f"{k}={v}" for k, v in jar.items())

    def _absorb_session_cookies(self) -> None:
        """사이트가 응답으로 새로 준 쿠키(로그인 토큰 갱신 등)를 이번 실행의 쿠키에 반영하고, 세션 쪽 사본은 비운다.
        그래야 Cookie 머리말이 하나로 유지된다. 파일은 고치지 않는다."""
        if not self._cookies:
            return
        jar_obj = getattr(getattr(self.http, "session", None), "cookies", None)
        if jar_obj is None:
            return
        try:
            jar = getattr(jar_obj, "jar", jar_obj)
            for c in list(jar):
                if domain_matches(getattr(c, "domain", ""), "amazon.com") and getattr(c, "value", None) is not None:
                    self._cookies[c.name] = c.value
            jar_obj.clear()
        except Exception:  # noqa: BLE001 - 쿠키 라이브러리 판이 달라도 수집은 계속
            log.debug("세션 쿠키 정리 건너뜀", exc_info=False)

    def _get(self, url: str):
        host = urlparse(url).hostname or ""
        if not domain_matches(host, "amazon.com"):
            raise ValueError(f"아마존 주소가 아니에요: {host}")
        r = self.http.get(url, referer=self.base_url + "/",
                          headers={"Accept-Language": "en-US,en;q=0.9", "Cookie": self._cookie_header()})
        self._absorb_session_cookies()
        return r

    # ── 검색 ─────────────────────────────────────────
    def search(self, keyword: str, limit: int = 20) -> list[Product]:
        r = self._get(f"{self.base_url}/s?k={quote(keyword)}")
        out = self.parse_search(r.text, limit)
        if not out:
            save_debug(self.site, "search", r.text)
        return out

    def parse_search(self, html: str, limit: int = 20) -> list[Product]:
        """검색 결과 카드 → 상품. 카드에는 h2 가 둘일 수 있다(2026-12 확인): 작은 첫째(a-size-mini)는 브랜드,
        둘째(a-text-normal)가 제품명. 예전처럼 h2 하나면 그것이 제품명. 광고 카드는 extra.sponsored 로 표시."""
        soup = BeautifulSoup(html, "html.parser")
        out = []
        for card in soup.select('div[data-component-type="s-search-result"][data-asin]'):
            asin = card.get("data-asin")
            if not asin:
                continue
            h2s = card.find_all("h2")
            title = next((h for h in h2s if "a-text-normal" in (h.get("class") or [])), h2s[-1] if h2s else None)
            brand = next((h for h in h2s if h is not title and "a-size-mini" in (h.get("class") or [])), None)
            aria = (title.get("aria-label") or "") if title else ""
            price = card.select_one(".a-price .a-offscreen")
            img = card.select_one("img.s-image")
            stars = card.select_one("i[class*=a-star] .a-icon-alt, span.a-icon-alt")
            p = Product(site=self.site, product_id=asin, url=self.product_url(asin), currency="USD",
                        name=_clean(title.get_text(" ")) if title else "",
                        brand=_clean(brand.get_text(" ")) if brand else "",
                        price=price_value(price.get_text()) if price else None,
                        rating=_stars(stars.get_text()) if stars else None,
                        image_url=img.get("src", "") if img else "")
            if aria.lower().startswith("sponsored") or card.select_one(".puis-sponsored-label-text"):
                p.extra["sponsored"] = True
            out.append(p)
            if len(out) >= limit:
                break
        return out

    # ── 상품 ─────────────────────────────────────────
    def product(self, product_id: str, details: bool = True) -> Product:
        asin = self.parse_id(product_id)
        r = self._get(self.product_url(asin))
        p = self.parse_product(asin, r.text)
        if not p.name:
            save_debug(self.site, "product", r.text)
        self._page = (asin, r.text)
        return p

    def parse_product(self, asin: str, html: str) -> Product:
        soup = BeautifulSoup(html, "html.parser")
        p = Product(site=self.site, product_id=asin, url=self.product_url(asin), currency="USD")
        t = soup.select_one("#productTitle")
        p.name = _clean(t.get_text()) if t else ""
        by = soup.select_one("#bylineInfo")
        if by:
            p.brand = re.sub(r"^(Visit the |Brand:\s*)|( Store)$", "", _clean(by.get_text())).strip()
        price = soup.select_one("#corePrice_feature_div .a-offscreen, #corePriceDisplay_desktop_feature_div .a-offscreen,"
                                " .a-price.priceToPay .a-offscreen, #priceblock_ourprice, .a-price .a-offscreen")
        price_text = _clean(price.get_text()) if price else ""
        p.price = price_value(price_text) if price else None
        p.currency = currency_of(price_text) or "USD"
        lp = soup.select_one(".basisPrice .a-offscreen, .a-price.a-text-price[data-a-strike] .a-offscreen")
        p.list_price = price_value(lp.get_text()) if lp else None
        p.extra["price_text"] = price_text
        if p.currency != "USD":
            log.warning("아마존이 가격을 %s (%s)로 보여 줬어요. 달러 가격이 아니에요.", p.currency, price_text)
        rt = soup.select_one("#acrPopover")
        p.rating = _stars(rt.get("title", "") or rt.get_text(" ")) if rt else None
        rc = soup.select_one("#acrCustomerReviewText")
        p.review_count = to_int(re.sub(r"[^\d,]", "", rc.get_text())) if rc else None
        crumbs = soup.select("#wayfinding-breadcrumbs_feature_div a")
        p.category = " > ".join(_clean(a.get_text()) for a in crumbs)

        gallery = self.gallery_images(html, soup)
        p.image_url = gallery[0] if gallery else ""
        p.detail_images = self.aplus_images(soup)

        info = self._important_info(soup)
        bullets = [_clean(li.get_text(" ")) for li in soup.select("#feature-bullets li, #featurebullets_feature_div li")]
        if not bullets:     # 아래쪽 칸이 늦게 불러와져 없을 때는 위쪽 '빠른 보기' 사본
            bullets = [_clean(li.get_text(" ")) for li in soup.select("#pqv-feature-bullets li")]
        bullets = [b for b in bullets if b and not b.lower().startswith("make sure this fits")]
        desc = soup.select_one("#productDescription") or soup.select_one("#pqv-description > div")
        facts = self._details(soup)
        ing = self.find_ingredients(soup, info, facts, bullets, _clean(desc.get_text(" ")) if desc else "")
        p.ingredients = ing.pop("ingredients", "")
        p.extra.update(ing)
        if p.ingredients:
            log.info("아마존 전성분: %s 에서 읽음.", p.extra.get("ingredients_source"))
        else:
            log.info("아마존 페이지 글에 전성분이 없어요(%s). 이미지에만 있을 수 있어요.", asin)
        items = {"About this item": "\n".join(bullets), "Product description": _clean(desc.get_text(" ")) if desc else ""}
        items.update({k: v for k, v in info.items()})
        items.update({k: v for k, v in facts.items() if k not in items})
        p.notice = [{"title": "Amazon product details", "items": {k: v for k, v in items.items() if v}}]
        p.extra.update({"asin": asin, "gallery_images": gallery,
                        "on_page_reviews": len(soup.select('[data-hook="review"]'))})
        p.extra.update(self.review_insights(soup))
        return p

    @staticmethod
    def review_insights(soup: BeautifulSoup) -> dict:
        """로그인 없이 상품 페이지에 보이는 리뷰 정보 (2026-12-13 맥에서 받은 페이지로 확인).

        - star_histogram: 별점별 비율(%)  예: {"5": 68, "4": 17, ...}
        - customers_say: 아마존이 리뷰 글로 만든 요약 (AI 요약이라고 페이지에 표시됨)
        - review_aspects: 항목별 언급 수(긍정/부정)와 요약, 리뷰 발췌문(리뷰 번호 포함)
        리뷰 전문 목록은 'Sign in to see customer reviews' 로 막혀 있다.
        """
        out: dict = {}
        hist = {}
        for a in soup.select('[aria-label*="percent of reviews have"]'):
            m = re.match(r"(\d+) percent of reviews have (\d) stars?", a.get("aria-label", ""))
            if m:
                hist.setdefault(m.group(2), int(m.group(1)))
        if hist:
            out["star_histogram"] = dict(sorted(hist.items(), reverse=True))
        box = soup.select_one('[data-cel-widget="cr-product-insights-detail-page"]') or soup
        summ = box.select_one('[data-testid="overall-summary"]')
        if summ:
            out["customers_say"] = _clean(summ.get_text(" "))
        aspects = []
        for sheet in box.select('[data-testid^="bottomsheet-content-"]'):
            name = sheet["data-testid"][len("bottomsheet-content-"):]
            row = {"aspect": name}
            ment = sheet.select_one('[data-testid="mentions-inline"]')
            m = re.search(r"(\d+) customers mention [^,]+, (\d+) positive, (\d+) negative", ment.get_text(" ") if ment else "")
            if m:
                row.update(mentions=int(m.group(1)), positive=int(m.group(2)), negative=int(m.group(3)))
            sm = sheet.select_one('[data-testid="aspect-summary"]')
            row["summary"] = _clean(sm.get_text(" ")) if sm else ""
            quotes = []
            for link in sheet.select('a[aria-label^="Read more"]'):
                rid = re.search(r"/(R[A-Z0-9]{8,20})", link.get("href", ""))
                holder = link.find_parent(lambda t: t.name == "div" and _clean(t.get_text(" ")).startswith(("\"", "“")))
                text = _clean(holder.get_text(" ")) if holder else ""
                text = re.sub(r"\s*Read more$", "", text).strip().strip('"“” ').strip()
                if text:
                    quotes.append({"review_id": rid.group(1) if rid else "", "text": text})
            row["quotes"] = quotes
            aspects.append(row)
        if aspects:
            out["review_aspects"] = aspects
        if "sign in to see customer reviews" in _clean(soup.get_text(" ")).lower():
            out["reviews_need_sign_in"] = True
        return out

    @staticmethod
    def gallery_images(html: str, soup: BeautifulSoup) -> list[str]:
        """갤러리 큰 사진. 'colorImages' 의 initial 목록이 이 상품(현재 옵션) 사진이다."""
        block = html
        m = re.search(r"'colorImages'\s*:\s*\{\s*'initial'\s*:\s*(\[.*?\])\s*\}", html, re.S)
        if m:
            block = m.group(1)
            try:
                items = json.loads(block)
                urls = [it.get("hiRes") or it.get("large") for it in items if isinstance(it, dict)]
                urls = [u for u in urls if u]
                if urls:
                    return dedupe(urls)
            except ValueError:
                pass
        urls = HIRES_RE.findall(block) or LARGE_RE.findall(block)
        if not urls:
            img = soup.select_one("#landingImage, #imgBlkFront")
            if img is not None:
                dyn = img.get("data-a-dynamic-image")
                if dyn:
                    try:
                        sizes = json.loads(dyn)
                        urls = [max(sizes, key=lambda u: sizes[u][0] * sizes[u][1])]
                    except (ValueError, TypeError, IndexError):
                        pass
                urls = urls or [img.get("data-old-hires") or img.get("src") or ""]
        return dedupe(u for u in urls if u)

    @staticmethod
    def aplus_images(soup: BeautifulSoup) -> list[str]:
        """'From the brand' 와 'Product description' 의 A+ 이미지 (화면 순서). 화면이 늦게 불러오는 이미지는 data-src."""
        out = []
        for box in soup.select("#aplusBrandStory_feature_div, #aplus_feature_div, #aplus, .aplus-v2"):
            for img in box.find_all("img"):
                u = img.get("data-src") or img.get("data-a-hires") or img.get("src") or ""
                if u.startswith("//"):
                    u = "https:" + u
                if not u.startswith("http") or any(x in u for x in PIXEL):
                    continue
                out.append(u)
        return dedupe(out)

    @staticmethod
    def _important_info(soup: BeautifulSoup) -> dict:
        """'Important information' 칸: Ingredients / Directions / Safety Information / Legal Disclaimer.

        2026-12-13 맥에서 받은 IOPE 페이지(수집기가 받은 그대로의 HTML)에는 아래쪽 #important-information 이 없었다.
        그 칸은 화면을 내리면 불러오고, 처음 HTML 에는 위쪽 '빠른 보기' 사본 #pqv-important-information
        (h2 제목 + h3 소제목 + p 글)만 있었다. 그래서 세 곳을 모두 본다. 먼저 찾은 칸의 글을 쓴다.
        """
        out: dict = {}
        for box in soup.select(INFO_BOXES):
            for h in box.find_all(["h3", "h4", "h5"]):
                title = _clean(h.get_text())
                if not title:
                    continue
                parts = []
                for sib in h.find_next_siblings():
                    if sib.name in ("h2", "h3", "h4", "h5"):
                        break
                    parts.append(sib.get_text("\n", strip=True))
                text = "\n".join(x for x in parts if x).strip()
                if text:
                    out.setdefault(title, text)
            if "Ingredients" not in out:      # 구조가 다를 때: 'Ingredients' 다음 글자
                txt = box.get_text("\n", strip=True)
                m = re.search(r"(?:^|\n)Ingredients\s*:?\s*\n(.+?)(?:\n(?:Directions|Safety Information|Legal Disclaimer|"
                              r"Indications|Warnings?)\b|$)", txt, re.S)
                if m:
                    out["Ingredients"] = m.group(1).strip()
        return out

    @staticmethod
    def _details(soup: BeautifulSoup) -> dict:
        """상단 표(Brand, Item Form …), 'Product details' 목록, 오른쪽에서 열리는 'Product specifications' 표
        (Features & Specs / Item details / Materials & Care …, 2026-12 페이지는 table.prodDetTable)."""
        out = {}
        for tr in soup.select("#productOverview_feature_div tr, #productDetails_techSpec_section_1 tr,"
                              " #productDetails_detailBullets_sections1 tr, table.prodDetTable tr"):
            cells = tr.find_all(["th", "td"])
            if len(cells) >= 2:
                k, v = _clean(cells[0].get_text(" ")), _clean(cells[-1].get_text(" "))
                if k and v and k != "Customer Reviews":
                    out.setdefault(k, v)
        for row in soup.select(".product-facts-detail"):
            left, right = row.select_one(".a-col-left"), row.select_one(".a-col-right")
            if left is not None and right is not None:
                k, v = _clean(left.get_text(" ")), _clean(right.get_text(" "))
                if k and v:
                    out.setdefault(k, v)
        for li in soup.select("#detailBullets_feature_div li"):
            spans = li.select("span.a-text-bold")
            if spans:
                k = _clean(spans[0].get_text()).rstrip(" :").strip()
                v = _clean(li.get_text(" ")).split(":", 1)[-1].strip()
                if k and v and "Customer Reviews" not in k:
                    out.setdefault(k, v)
        return out

    @classmethod
    def find_ingredients(cls, soup: BeautifulSoup, info: dict, facts: dict, bullets: list[str], desc: str) -> dict:
        """페이지 글에서 전성분을 찾는다. 돌려주는 값:
        ingredients(전성분 글), ingredients_source(찾은 곳), ingredient_highlights(전성분 앞 설명 줄),
        active_ingredients(미국 의약외품식 'Active Ingredients' 칸 글), ingredients_missing(글에 없을 때 True),
        ingredient_image_hints(글이 없을 때, 설명 그림 이름에 ingredient 가 들어간 A+ 이미지).

        찾는 곳 (앞쪽이 우선):
          1. 'Important information' 의 Ingredients (아래 칸 또는 위쪽 빠른 보기 사본)
          2. 상품 정보 표(Product specifications / Product details)의 Ingredients 줄
          3. 그 밖에 'Ingredients' 라고만 적힌 제목·칸 바로 다음 글 (리뷰 칸 제외)
          4. 'About this item'·상품 설명·A+ 글 속 'Ingredients: …'
        'Active Ingredients: Retinol' 처럼 판매자가 채운 짧은 칸은 전성분이 아니다(2026-12-13 IOPE 페이지).
        그래서 쉼표로 나뉜 성분이 5개 이상이고 대부분 짧은 이름일 때만 전성분으로 본다.
        선크림 같은 OTC 제품은 Active + Inactive 를 '[Active] …' '[Inactive] …' 두 줄로 붙인다.
        """
        cands: list[tuple[str, str, str]] = []          # (찾은 곳, 칸 이름, 글)
        for k, v in info.items():
            if ING_LABEL_RE.match(k):
                cands.append(("important information", k, v))
        for k, v in facts.items():
            if ING_LABEL_RE.match(k):
                cands.append(("product details", k, v))
        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "th", "b", "strong", "label", "span"]):
            label = _clean(el.get_text(" "))
            if len(label) > 40 or not ING_LABEL_RE.match(label) or el.find_parent(attrs={"id": SKIP_IDS}):
                continue
            if el.find_parent(attrs={"data-hook": "review"}):
                continue
            val = _value_after(el)
            if val:
                cands.append(("page", label.rstrip(" :"), val))
        texts = [("about this item", b) for b in bullets] + [("product description", desc)]
        for box in soup.select("#aplus_feature_div, #aplusBrandStory_feature_div"):
            for t in box.find_all(["p", "li", "span", "div"]):
                if t.find(["p", "li", "div"]):        # 가장 안쪽 글만
                    continue
                txt = t.get_text("\n", strip=True)
                if "ngredient" in txt:
                    texts.append(("A+ text", txt))
        for src, txt in texts:
            for m in INLINE_ING_RE.finditer(txt or ""):
                val = STOP_RE.split(txt[m.end():], 1)[0]
                cands.append((src, _clean(m.group(1)), val))

        out: dict = {}
        full = inactive = active = None
        for src, label, text in cands:
            low = label.lower()
            inci, notes = split_inci(text)
            if "inactive" in low:
                if inactive is None and looks_like_inci(inci):
                    inactive = (src, inci, notes)
            elif "active" in low:
                if active is None and _clean(text):
                    active = (src, _clean(text))
            elif full is None and looks_like_inci(inci):
                full = (src, inci, notes)
        if active:
            out["active_ingredients"] = active[1]
        if full:
            out.update(ingredients=full[1], ingredients_source=full[0])
            if full[2]:
                out["ingredient_highlights"] = full[2]
        elif inactive:
            body = " ".join(inactive[1].split("\n"))
            out.update(ingredients=(f"[Active] {active[1]}\n[Inactive] {body}" if active else body),
                       ingredients_source=inactive[0])
        else:
            out["ingredients_missing"] = True
            hints = []
            for img in soup.select("#aplus_feature_div img, #aplusBrandStory_feature_div img, #aplus img"):
                if "ngredient" in (img.get("alt") or ""):
                    u = img.get("data-src") or img.get("src") or ""
                    if u.startswith("http") and not any(x in u for x in PIXEL):
                        hints.append(u)
            if hints:
                out["ingredient_image_hints"] = dedupe(hints)
        return out

    # ── 리뷰 ────────────────────────────────────────
    # 쿠키 파일이 있으면: 리뷰 전문 목록 /product-reviews/<ASIN>/ 을 쪽(10개)마다 받는다.
    #   아마존은 필터 하나(정렬 × 별점)마다 10쪽(=100개)까지만 보여 준다고 알려져 있다(2024-11 이후, 맥에서 확인 전).
    #   그래서 정렬(최신순 recent / 유용한순 helpful)과 별점(five_star … one_star)을 나눠 여러 번 받고 리뷰 번호로 겹침을 뺀다.
    # 쿠키 파일이 없으면: 예전처럼 상품 페이지에 보이는 리뷰만(로그인 없이는 보통 0개).
    supports_review_sort = True
    REVIEW_PAGE_CAP = 10
    STARS = ("five_star", "four_star", "three_star", "two_star", "one_star")

    def review_plan(self, sort: str, max_reviews: int) -> list[tuple[str, int, list[tuple[str, str]]]]:
        """[(묶음 이름, 묶음 몫, [(sortBy, filterByStar), …])]. 묶음 안 필터는 몫이 찰 때까지 차례로 받는다.

        latest     최신순: 전체 → (더 필요하면) 별점별 최신순
        useful     유용한순: 전체 → 별점별 유용한순
        low_rating 낮은 평점: 1·2·3점 유용한순 → 1·2·3점 최신순
        balanced   (기본) 유용한순 40% · 낮은 평점(1-3점) 40% · 최신순 20%  (올리브영 균형 수집과 같은 비율)
        stars      별점마다 최신순·유용한순 전부 (가장 많이 받음, 최대 5×2×100)
        """
        n = max(0, int(max_reviews))
        recent_all = [("recent", "all_stars")] + [("recent", st) for st in self.STARS]
        helpful_all = [("helpful", "all_stars")] + [("helpful", st) for st in self.STARS]
        low = [("helpful", st) for st in self.STARS[2:][::-1]] + [("recent", st) for st in self.STARS[2:][::-1]]
        if sort == "latest":
            return [("최신순", n, recent_all)]
        if sort == "useful":
            return [("유용한순", n, helpful_all)]
        if sort == "low_rating":
            return [("낮은 평점", n, low)]
        if sort == "stars":
            return [("별점별 전부", n, [(sb, st) for st in self.STARS for sb in ("recent", "helpful")])]
        useful_n, low_n = round(n * 0.4), round(n * 0.4)
        groups = [("유용한순", useful_n, helpful_all), ("낮은 평점", low_n, low), ("최신순", n - useful_n - low_n, recent_all)]
        return [g for g in groups if g[1] > 0]

    def review_page_url(self, asin: str, sort_by: str, star: str, page: int) -> str:
        ref = "cm_cr_dp_d_show_all_btm" if page == 1 else f"cm_cr_arp_d_paging_btm_next_{page}"
        q = {"ie": "UTF8", "reviewerType": "all_reviews", "sortBy": sort_by, "filterByStar": star, "pageNumber": page}
        return f"{self.base_url}/product-reviews/{asin}/ref={ref}?{urlencode(q)}"

    def reviews(self, product_id: str, since: Optional[str] = None, max_reviews: int = 300,
                known_ids: Optional[set] = None, sort: str = "latest") -> list[Review]:
        asin = self.parse_id(product_id)
        self.last_review_stop = ""
        if not self.signed_in:
            return self._page_reviews(asin, since, max_reviews, known_ids)
        seen: set = set()
        out: list[Review] = []
        for label, quota, filters in self.review_plan(sort, max_reviews):
            group: list[Review] = []
            for sort_by, star in filters:
                want = min(quota - len(group), max_reviews - len(out) - len(group))
                if want <= 0:
                    break
                got = self._filter_reviews(asin, sort_by, star, want, seen, since, known_ids)
                group.extend(got)
                if self.last_review_stop == "known":     # 최신순이 이미 모은 리뷰에 닿음 → 이 묶음은 끝
                    self.last_review_stop = ""
                    if star == "all_stars":
                        break
                if star == "all_stars" and self._filter_done and (self._filter_total or 0) <= self.REVIEW_PAGE_CAP * 10:
                    break       # 전체 필터에서 끝 쪽까지 다 받음(100개 이하) → 별점별로 나눠 받아도 같은 리뷰뿐
            log.info("아마존 리뷰 %s: %d개", label, len(group))
            out.extend(group)
            if len(out) >= max_reviews:
                break
        out.sort(key=lambda r: r.date or "", reverse=True)
        log.info("아마존 리뷰 글 %d개 (로그인 쿠키 사용).", len(out))
        if not out and not self.last_review_stop:
            self.last_review_stop = "새 리뷰 없음"
        return out[:max_reviews]

    def _filter_reviews(self, asin: str, sort_by: str, star: str, want: int, seen: set,
                        since: Optional[str], known_ids: Optional[set]) -> list[Review]:
        """필터 하나(정렬 × 별점)를 쪽마다 받는다. 최신순이면 since 이전·이미 모은 리뷰에서 멈춘다."""
        chronological = sort_by == "recent"
        got: list[Review] = []
        total = None
        prev_ids: list = []
        self._filter_total, self._filter_done = None, False      # 이 필터의 리뷰 수, 끝 쪽까지 다 봤는지
        for page in range(1, self.REVIEW_PAGE_CAP + 1):
            r = self._get(self.review_page_url(asin, sort_by, star, page))
            self.check_sign_in(r.url, r.text)
            batch = self.parse_reviews(asin, r.text)
            if page == 1:
                total = self._filter_total = review_total(r.text)
                log.info("아마존 리뷰 %s/%s: 해당 리뷰 %s개", sort_by, star, total if total is not None else "?")
            if not batch:
                self._filter_done = True
                if page == 1 and (total or 0) > 0:
                    save_debug(self.site, f"reviews_{sort_by}_{star}", r.text)
                    log.warning("리뷰 목록 쪽에서 리뷰를 못 읽었어요(구조가 바뀌었을 수 있음). 받은 화면을 data/debug 에 저장했어요.")
                break
            ids = [rv.review_id for rv in batch]
            if ids == prev_ids:
                log.warning("아마존이 %d쪽에 앞 쪽과 같은 리뷰를 줬어요. 쪽 넘기기가 막힌 것 같아 이 필터는 여기서 멈춰요.", page)
                save_debug(self.site, f"reviews_repeat_{sort_by}_{star}_p{page}", r.text)
                break
            prev_ids = ids
            fresh = [rv for rv in batch if rv.review_id not in seen]     # 다른 필터에서 이미 받은 것은 건너뜀
            stop = False
            for rv in fresh:
                seen.add(rv.review_id)
                if known_ids and rv.review_id in known_ids:
                    if chronological:
                        stop = True
                        self.last_review_stop = "known"
                        break
                    continue
                if since and rv.date and rv.date < since:
                    if chronological:
                        stop = True
                        break
                    continue
                rv.raw = _with_filter(rv.raw, f"{sort_by}/{star}")
                got.append(rv)
                if len(got) >= want:
                    return got
            if stop:
                break
            if not has_next_page(r.text, page, total, len(batch)):
                self._filter_done = True
                break
        return got

    SIGN_IN_PATHS = ("/ap/signin", "/ap/cvf", "/ap/mfa", "/ap/challenge", "/ap/accountfixup")

    def check_sign_in(self, url: str, html: str) -> None:
        """로그인 화면(또는 추가 확인 화면)으로 넘겨졌으면 멈춘다. 쿠키가 만료됐거나 아마존이 새 위치 접속을 다시 확인하려는 것."""
        path = urlparse(url or "").path
        low = (html or "")[:60000].lower()
        title = re.search(r"<title[^>]*>(.*?)</title>", low, re.S)
        title = title.group(1).strip() if title else ""
        hit = (any(path.startswith(p) for p in self.SIGN_IN_PATHS) or title.startswith("amazon sign")
               or 'name="signin"' in low or 'id="ap_email"' in low or 'id="auth-mfa-otpcode"' in low)
        if not hit:
            return
        what = "추가 확인(인증 코드 등)" if any(x in path for x in ("/ap/cvf", "/ap/mfa", "/ap/challenge")) \
            or "auth-mfa-otpcode" in low else "다시 로그인"
        raise SignInRequired(
            f"아마존이 리뷰 목록 대신 {what} 화면을 보냈어요. 쿠키 파일({getattr(self, 'cookie_path', '') or '설정 안 됨'})의 "
            "로그인이 만료됐거나, 다른 곳(서버)에서 쓰여서 아마존이 다시 확인하려는 거예요. "
            "브라우저에서 수집용 계정으로 다시 로그인한 뒤 cookies.txt 를 새로 내보내 같은 자리에 덮어쓰고 다시 실행해 주세요. "
            "수집기는 로그인 화면을 대신 채우지 않아요.")

    def _page_reviews(self, asin: str, since: Optional[str], max_reviews: int,
                      known_ids: Optional[set]) -> list[Review]:
        """쿠키 없이: 상품 페이지에 나온 리뷰만."""
        page = getattr(self, "_page", None)
        html = page[1] if page and page[0] == asin else self._get(self.product_url(asin)).text
        batch = self.parse_reviews(asin, html)
        if not batch:
            path = save_debug(self.site, "reviews", html)
            low = html.lower()
            log.info("상품 페이지 글자에 리뷰가 없어요: 리뷰 표시(data-hook=review) %d곳, 리뷰 목록 칸 %s, 페이지 %d bytes. 저장: %s",
                     low.count('data-hook="review"'), "있음" if "cm-cr-dp-review-list" in low else "없음", len(html), path)
            if "sign in to see customer reviews" in low:
                # 2026-12-13 맥: 상품 페이지 리뷰 칸이 'Sign in to see customer reviews' 로 막혀 있었다.
                log.info("아마존이 리뷰 글을 로그인한 사람에게만 보여 줘요. 로그인 쿠키 파일(cookies.txt)을 정해 주면 "
                         "리뷰 목록을 받아요(README '아마존 리뷰: 로그인 쿠키'). 지금은 별점 분포·요약·항목별 발췌문만 product 결과에 있어요.")
                self.last_review_stop = "로그인 쿠키 파일이 없어 리뷰 목록을 못 받음"
        log.info("아마존 리뷰 글 %d개.", len(batch))
        batch.sort(key=lambda r: r.date or "", reverse=True)
        keep, _ = keep_newer(batch, since, None)
        if known_ids:       # 페이지 리뷰는 최신순이 아니라서 이미 있는 것만 뺀다
            keep = [r for r in keep if r.review_id not in known_ids]
        return keep[:max_reviews]

    def parse_reviews(self, asin: str, html: str) -> list[Review]:
        soup = BeautifulSoup(html, "html.parser")
        out = []
        for d in soup.select('[data-hook="review"]'):
            title_el = d.select_one('[data-hook="review-title"]')
            title = _clean(title_el.get_text(" ")) if title_el else ""
            star_el = d.select_one('[data-hook="review-star-rating"], [data-hook="cmps-review-star-rating"], i[class*=a-star]')
            rating = _stars(star_el.get_text(" ")) if star_el else None
            if title and rating is not None:            # 제목 앞에 붙는 "5.0 out of 5 stars" 떼기
                title = re.sub(r"^\d(?:\.\d)? out of 5 stars\s*", "", title)
            body_el = d.select_one('[data-hook="review-body"]')
            body = body_el.get_text("\n", strip=True) if body_el else ""
            body = re.sub(r"\n?Read more$", "", body).strip()
            text = f"{title}\n{body}".strip() if title else body
            if not text:
                continue
            date_el = d.select_one('[data-hook="review-date"]')
            date_txt = _clean(date_el.get_text()) if date_el else ""
            name_el = d.select_one(".a-profile-name")
            opt_el = d.select_one('[data-hook="format-strip"], [data-hook="format-strip-linkless"]')
            help_el = d.select_one('[data-hook="helpful-vote-statement"]')
            imgs = [i.get("data-src") or i.get("src") for i in d.select("img.review-image-tile, .review-image-tile-section img")]
            rid = d.get("id") or hashlib.md5(text.encode()).hexdigest()[:16]
            out.append(Review(
                site=self.site, product_id=asin, review_id=rid, text=text, date=_amazon_date(date_txt),
                rating=rating, author=_clean(name_el.get_text()) if name_el else "",
                option=_clean(opt_el.get_text(" ")) if opt_el else "",
                helpful=_helpful(help_el.get_text()) if help_el else None,
                raw=json.dumps({"date_text": date_txt, "verified": bool(d.select_one('[data-hook="avp-badge"]')),
                                "images": [u for u in imgs if u]}, ensure_ascii=False),
            ))
        return out


def review_total(html: str) -> Optional[int]:
    """리뷰 목록 쪽 위의 '1,234 total ratings, 312 with reviews' 에서 지금 필터에 맞는 리뷰 수(312)."""
    soup = BeautifulSoup(html or "", "html.parser")
    el = soup.select_one('[data-hook="cr-filter-info-review-rating-count"], [data-hook="cr-filter-info-review-count"]')
    txt = _clean(el.get_text(" ")) if el else ""
    m = re.search(r"([\d,]+)\s+with reviews?", txt) or re.search(r"([\d,]+)\s+(?:global |customer |matching )*reviews?", txt)
    return int(m.group(1).replace(",", "")) if m else None


def has_next_page(html: str, page: int, total: Optional[int], batch_len: int) -> bool:
    """다음 쪽이 있는지: '다음' 단추가 살아 있거나, 전체 수가 아직 남았거나, 이번 쪽이 꽉 찼을 때."""
    soup = BeautifulSoup(html or "", "html.parser")
    last = soup.select_one("ul.a-pagination li.a-last")
    if last is not None:
        return "a-disabled" not in (last.get("class") or [])
    if soup.select_one('[data-hook="show-more-button"]'):
        return True
    if total is not None:
        return page * 10 < total
    return batch_len >= 10


def _with_filter(raw: str, label: str) -> str:
    try:
        d = json.loads(raw) if raw else {}
    except ValueError:
        d = {}
    d["filter"] = label
    return json.dumps(d, ensure_ascii=False)


def looks_like_inci(text: str) -> bool:
    """전성분 목록처럼 보이는지: 쉼표로 나뉜 이름이 5개 이상이고, 6단어 넘는 긴 문장 조각이 20% 이하."""
    items = [x.strip() for x in _split_commas(" ".join((text or "").split("\n"))) if x.strip()]
    if len(items) < 5:
        return False
    long_ = sum(1 for x in items if len(x.split()) > 6 or len(x) > 80)
    return long_ <= len(items) * 0.2


def _split_commas(text: str) -> list[str]:
    """괄호 안 쉼표는 나누지 않는다 ('Water (Aqua, Eau), Glycerin' → 2개)."""
    out, depth, cur = [], 0, []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth:
            depth -= 1
        if ch == "," and depth == 0:
            out.append("".join(cur)); cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


def _value_after(el) -> str:
    """'Ingredients' 라고 적힌 칸의 값: 표의 옆 칸, 왼쪽·오른쪽 칸 줄의 오른쪽, 같은 목록 줄의 나머지, 아니면 다음 형제들."""
    if el.name == "th":
        td = el.find_next_sibling("td")
        return td.get_text("\n", strip=True) if td else ""
    left = el.find_parent(class_="a-col-left")
    if left is not None:
        right = left.find_next_sibling(class_="a-col-right")
        return right.get_text("\n", strip=True) if right else ""
    li = el.find_parent("li")
    if li is not None:
        rest = _clean(li.get_text(" "))
        lab = _clean(el.get_text(" "))
        return rest[len(lab):].lstrip(" :：") if rest.startswith(lab) else ""
    parts = []
    for sib in el.find_next_siblings():
        if sib.name in ("h1", "h2", "h3", "h4", "h5", "h6") or (sib.name in ("b", "strong", "span") and
                                                               len(_clean(sib.get_text())) < 40 and
                                                               re.match(r"^[A-Z][\w &]+:?$", _clean(sib.get_text()))):
            break
        parts.append(sib.get_text("\n", strip=True))
    text = "\n".join(x for x in parts if x).strip()
    if not text and el.next_sibling and isinstance(el.next_sibling, str):
        text = el.next_sibling.strip(" :：\n")
    return text


CURRENCY_SIGNS = (("KRW", "KRW"), ("₩", "KRW"), ("JPY", "JPY"), ("¥", "JPY"), ("€", "EUR"), ("£", "GBP"),
                  ("CA$", "CAD"), ("C$", "CAD"), ("A$", "AUD"), ("USD", "USD"), ("US$", "USD"), ("$", "USD"))


def currency_of(price_text: str) -> str:
    """가격 글자의 통화 표시 → 통화 코드 ('₩77,941' → KRW, '$59.00' → USD). 모르면 빈 글자."""
    t = (price_text or "").strip()
    for sign, code in CURRENCY_SIGNS:
        if sign in t:
            return code
    return ""


def _stars(s: str) -> Optional[float]:
    m = re.search(r"(\d(?:\.\d)?)\s*out of\s*5", s or "")
    return float(m.group(1)) if m else None


def _amazon_date(s: str) -> str:
    """'Reviewed in the United States on March 3, 2026' → 2026-03-03"""
    m = re.search(r"([A-Z][a-z]+ \d{1,2}, \d{4})", s or "")
    if m:
        try:
            return datetime.strptime(m.group(1), "%B %d, %Y").strftime("%Y-%m-%d")
        except ValueError:
            pass
    m = re.search(r"(\d{1,2} [A-Z][a-z]+ \d{4})", s or "")
    if m:
        try:
            return datetime.strptime(m.group(1), "%d %B %Y").strftime("%Y-%m-%d")
        except ValueError:
            pass
    return ""


def _helpful(s: str) -> Optional[int]:
    s = (s or "").strip().lower()
    if s.startswith("one person"):
        return 1
    m = re.search(r"([\d,]+)", s)
    return int(m.group(1).replace(",", "")) if m else None
