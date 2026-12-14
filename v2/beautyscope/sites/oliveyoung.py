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
UNIT_PRICE_RE = re.compile(r"\(?\s*[\d.]+\s*[a-zA-Z가-힣]*\s*당\s*[\d,]+\s*원\s*\)?")
PRICE_RE = re.compile(r"(\d{1,3}(?:,\d{3})+|\d{3,7})\s*원")


# 2026-12-13 사용자가 평소 크롬 개발자 도구에서 확인한 검색 목록 요청 (검색 페이지가 뜬 뒤 스크립트가 보냄).
# beautyscope.json 의 oliveyoung.search_api 로 덮어쓸 수 있고, false 로 두면 쓰지 않는다.
DEFAULT_SEARCH_API: dict = {
    "method": "POST",
    "url": "https://www.oliveyoung.co.kr/store/search/NewMainSearchApi.do",
    "headers": {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": "https://www.oliveyoung.co.kr",
    },
    "data": {
        "query": "{query}", "reQuery": "", "rt": "",
        "collection": "OLIVE_GOODS,OLIVE_PLAN,OLIVE_EVENT,OLIVE_BRAND,OLIVE_QUICK_LINK",
        "listnum": "{size}", "startCount": "{start}", "sort": "RANK/DESC",
        "goods_sort": "WEIGHT/DESC,RANK/DESC", "disPlayCateId": "", "cateId": "", "cateId2": "",
        "sale_below_price": "", "sale_over_price": "", "brandCheck": "", "benefitCheck": "",
        "attrCheck0": "", "attrCheck1": "", "attrCheck2": "", "attrCheck3": "", "attrCheck4": "",
        "typeChk": "thum", "onlyOneBrand": "", "quickYn": "N", "displayMediaTypes": "02",
    },
    "first_page": 1,
    "page_size": 24,
    "max_pages": 3,
}


# 2026-12-13 사용자가 평소 크롬 개발자 도구에서 확인한 리뷰 목록 요청 (리뷰 탭에서 '최신순' 으로 보낸 것).
# sortType: USEFUL_SCORE_DESC(유용한순), RATING_ASC(낮은 평점순), DATETIME_DESC(최신순).
# 첫 요청은 page=0, 그다음부터는 page 대신 cursorId(+ cursorScore/cursorCount)를 보낸다.
# size=50 까지 정식 지원(100은 거절), 비로그인 상태에서는 정렬 기준마다 최대 100개(50×2)까지 응답한다.
# beautyscope.json 의 oliveyoung.review_api 로 덮어쓸 수 있다.
DEFAULT_REVIEW_API: dict = {
    "method": "POST",
    "url": "https://m.oliveyoung.co.kr/review/api/v2/reviews/cursor",
    "headers": {
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://www.oliveyoung.co.kr",
    },
    "referer": "https://www.oliveyoung.co.kr/",
    "body": {"goodsNumber": "{goods_no}", "page": "{page}", "size": "{size}",
             "sortType": "{sort_type}", "reviewType": "ALL"},
    "paging": "cursor",
    "cursor_body": {"cursorId": "{cursor}", "cursorScore": "{cursor_score}", "cursorCount": "{cursor_count}"},
    "first_page": 0,
    "page_size": 50,
    "max_pages": 50,
}

REVIEW_SORT_TYPES: dict[str, str] = {
    "latest": "DATETIME_DESC",
    "useful": "USEFUL_SCORE_DESC",
    "low_rating": "RATING_ASC",
}


def _balanced_plan(max_reviews: int) -> list[tuple[str, str, int]]:
    """가치 있는 리뷰 비중을 높인 기본 조합: 유용한순 40% · 낮은 평점순 40% · 최신순 20%.

    올리브영 비로그인 한도(정렬별 최대 100개)를 고려해 기본 250개일 때 100 / 100 / 50 으로 나눈다.
    """
    if max_reviews <= 0:
        return []
    useful = min(100, round(max_reviews * 0.4))
    low = min(100, round(max_reviews * 0.4))
    latest = min(100, max(0, max_reviews - useful - low))
    if useful == 0 and low == 0 and latest == 0:
        useful = max_reviews
    return [(st, label, n) for st, label, n in (
        ("USEFUL_SCORE_DESC", "유용한순", useful),
        ("RATING_ASC", "낮은 평점순", low),
        ("DATETIME_DESC", "최신순", latest),
    ) if n > 0]

# 2026-12-13 상품 상세 페이지의 자체 스크립트(정적 파일)에서 확인한 데이터 주소. 실제 응답은 맥에서 확인 전.
# 화면의 '상품설명' 칸: GET goods/api/v1/description?goodsNumber=… 응답 data 안에
#   descriptionTypeCode "20"(이미지) 이면 goodsDetailImages[{path, sort_seq, use_yn, alt_text}] 를
#   DETAIL_IMAGE_BASE + path 로 그리고, "10"(HTML) 이면 descriptionContents 의 HTML 을 그대로 그린다.
# '상품정보 제공고시' 칸(전성분 포함): POST goods/api/v1/article,
#   본문 {goodsNumber, liquorFlag, goodsOptionInfoList:[{standardCode, optionName}]},
#   응답 data.articleInfoList[{title, items:[{title, content(HTML)}]}].
# 둘 다 페이지와 같은 주소(www)로 보낸다. 안 맞으면 FALLBACK 주소(m)로 한 번 더 시도.
# beautyscope.json 의 oliveyoung.description_api / article_api 로 바꿀 수 있고, false 면 쓰지 않는다.
DEFAULT_DESCRIPTION_API: dict = {
    "method": "GET",
    "url": "https://www.oliveyoung.co.kr/goods/api/v1/description",
    "fallback_urls": ["https://m.oliveyoung.co.kr/goods/api/v1/description"],
    "params": {"goodsNumber": "{goods_no}"},
    "headers": {"Accept": "application/json, text/plain, */*"},
}
DEFAULT_ARTICLE_API: dict = {
    "method": "POST",
    "url": "https://www.oliveyoung.co.kr/goods/api/v1/article",
    "fallback_urls": ["https://m.oliveyoung.co.kr/goods/api/v1/article"],
    "headers": {"Accept": "application/json, text/plain, */*", "Content-Type": "application/json",
                "Origin": "https://www.oliveyoung.co.kr"},
}
DETAIL_IMAGE_BASE = "https://image.oliveyoung.co.kr/cfimages/cf-goods/uploads/images/details/"
DESCRIPTION_TYPES = {"10": "html", "20": "image"}
INGREDIENT_TITLE_RE = re.compile(r"(모든\s*성분|전\s*성분|성분)")

CURSOR_KEYS = ("nextCursorId", "nextCursor", "lastCursorId", "nextCursorValue")


def _next_cursor(payload: Any, got: list, current: Any) -> Any:
    """다음 묶음을 부를 커서 값. 응답에 next 커서가 있으면 그것, 없으면 받은 묶음의 마지막 리뷰 번호."""
    def walk(o: Any, depth: int = 0):
        if depth > 6:
            return None
        if isinstance(o, dict):
            for k in CURSOR_KEYS:
                v = o.get(k)
                if isinstance(v, (int, str)) and str(v).isdigit():
                    return int(v)
                if isinstance(v, dict) and str(v.get("cursorId", "")).isdigit():
                    return int(v["cursorId"])
            for v in o.values():
                if isinstance(v, (dict, list)):
                    found = walk(v, depth + 1)
                    if found is not None:
                        return found
        elif isinstance(o, list):
            for v in o[:3]:
                found = walk(v, depth + 1)
                if found is not None:
                    return found
        return None

    nxt = walk(payload)
    if nxt is None and got and str(got[-1].review_id).isdigit():
        nxt = int(got[-1].review_id)
    return None if nxt is None or nxt == current else nxt


def _next_cursor_fields(payload: Any) -> tuple[Any, Any]:
    """유용한순·낮은 평점순 페이징에 필요한 nextCursorScore, nextCursorCount 를 뽑는다."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, dict):
        return data.get("nextCursorScore"), data.get("nextCursorCount")
    return None, None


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


def _strings(obj: Any, depth: int = 0):
    """JSON 안의 모든 글자 값을 꺼낸다 (HTML 조각을 JSON 에 담아 보내는 경우용)."""
    if depth > 12:
        return
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v, depth + 1)


RSC_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[\s*\d+\s*,\s*("(?:[^"\\]|\\.)*")\s*\]\)')


def rsc_text(html: str) -> str:
    """새 디자인(Next.js) 페이지가 self.__next_f.push([1,"..."]) 로 심어 둔 데이터를 풀어서 이어 붙인다."""
    parts = []
    for m in RSC_PUSH_RE.finditer(html or ""):
        try:
            parts.append(json.loads(m.group(1)))
        except Exception:
            continue
    return "".join(parts)


def _json_value(text: str, key: str) -> Any:
    """'"key": 값' 하나를 읽는다 (글자, 숫자, true/false)."""
    m = re.search(r'"%s"\s*:\s*("(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?|true|false|null)' % re.escape(key), text)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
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


def _fill(template: Any, values: dict, keep_types: bool = False) -> Any:
    """{name} 자리를 값으로 채운다. keep_types=True 면 "{page}" 처럼 자리 하나뿐인 값은 숫자 그대로 넣는다 (JSON 본문용)."""
    if keep_types and isinstance(template, str):
        m = re.fullmatch(r"\{(\w+)\}", template)
        if m and m.group(1) in values:
            return values[m.group(1)]
    if isinstance(template, str):
        out = template
        for k, v in values.items():
            out = out.replace("{" + k + "}", str(v))
        return out
    if isinstance(template, dict):
        return {k: _fill(v, values, keep_types) for k, v in template.items()}
    if isinstance(template, list):
        return [_fill(v, values, keep_types) for v in template]
    return template


def html_text(fragment: str) -> str:
    """고시 표 칸처럼 HTML 조각으로 오는 글자를 줄바꿈을 살려 평문으로."""
    if not fragment:
        return ""
    soup = BeautifulSoup(str(fragment), "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for blk in soup.find_all(["p", "div", "li", "tr"]):
        blk.append("\n")
    text = soup.get_text()
    lines = [re.sub(r"[ \t\u00a0]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _abs_image_url(src: str) -> str:
    src = (src or "").strip()
    if not src:
        return ""
    if src.startswith("//"):
        return "https:" + src
    if src.startswith("http"):
        return src
    return urljoin("https://image.oliveyoung.co.kr/", src)


def description_images(payload: Any) -> tuple[str, list[str], str]:
    """description 응답에서 (종류, 상세 이미지 주소 목록 화면 순서, 설명 글자) 를 뽑는다."""
    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return "", [], ""
    kind = DESCRIPTION_TYPES.get(str(data.get("descriptionTypeCode") or ""), str(data.get("descriptionTypeCode") or ""))
    urls: list[str] = []
    imgs = data.get("goodsDetailImages") or []
    if isinstance(imgs, list) and imgs and kind != "html":
        def seq(e: dict) -> float:
            try:
                return float(e.get("sort_seq", e.get("sortSeq", 0)) or 0)
            except (TypeError, ValueError):
                return 0.0
        for e in sorted((e for e in imgs if isinstance(e, dict)), key=seq):
            if str(e.get("use_yn", e.get("useYn", "Y"))).upper() == "N":
                continue
            path = str(e.get("path") or "")
            if not path:
                continue
            urls.append(path if path.startswith("http") else DETAIL_IMAGE_BASE + path.lstrip("/"))
    html = str(data.get("descriptionContents") or "")
    text = ""
    if html and (kind == "html" or not urls):
        soup = BeautifulSoup(html, "html.parser")
        for img in soup.find_all("img"):
            u = _abs_image_url(img.get("data-src") or img.get("src") or "")
            if u and "/thumbnails/" not in u:
                urls.append(u)
        text = html_text(html)
    seen: set[str] = set()
    out = [u for u in urls if not (u in seen or seen.add(u))]
    return kind or ("image" if out else ""), out, text


def article_notice(payload: Any) -> list[dict]:
    """article 응답을 [{"title": 표 제목, "items": {항목: 내용}}] 로."""
    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
    tables = data.get("articleInfoList") if isinstance(data, dict) else None
    out = []
    for t in tables or []:
        if not isinstance(t, dict):
            continue
        items: dict[str, str] = {}
        for it in t.get("items") or []:
            if not isinstance(it, dict):
                continue
            k = str(it.get("title") or "").strip()
            if not k:
                continue
            v = html_text(it.get("content") or "")
            items[k] = (items[k] + "\n" + v) if k in items else v
        if items:
            out.append({"title": str(t.get("title") or "").strip(), "items": items})
    return out


def notice_ingredients(notice: list[dict]) -> str:
    """고시 표에서 '화장품법에 따라 기재해야 하는 모든 성분' 칸. 표가 여럿(기획세트 구성품 등)이면 표 제목을 붙여 이어 쓴다."""
    parts = []
    for t in notice:
        for k, v in (t.get("items") or {}).items():
            if INGREDIENT_TITLE_RE.search(k.replace(" ", "")) and v:
                parts.append((t.get("title") or "", v))
                break
    if len(parts) == 1:
        return parts[0][1]
    return "\n\n".join(f"[{title}]\n{v}" if title else v for title, v in parts)


def page_options(html: str, gid: str) -> tuple[list[dict], Optional[bool]]:
    """상세 페이지에 심어 둔 데이터에서 옵션(standardCode, optionName)과 주류 여부. 고시 요청 본문에 쓴다."""
    rsc = rsc_text(html) or html or ""
    options: list[dict] = []
    for m in re.finditer(r'"options"\s*:\s*\[', rsc):
        try:
            arr, _ = json.JSONDecoder().raw_decode(rsc, m.end() - 1)
        except Exception:
            continue
        if not isinstance(arr, list):
            continue
        for o in arr:
            if isinstance(o, dict) and o.get("standardCode") is not None and str(o.get("goodsNumber") or gid) == gid:
                options.append({"standardCode": str(o.get("standardCode") or ""),
                                "optionName": str(o.get("optionName") or "")})
        if options:
            break
    at = rsc.find(f'"goodsNumber":"{gid}"')
    liquor = _json_value(rsc[max(0, at - 3000): at + 15000] if at >= 0 else rsc, "liquorFlag")
    return options, (liquor if isinstance(liquor, bool) else None)


class OliveYoung(SiteAdapter):
    site = "oliveyoung"
    base_url = "https://www.oliveyoung.co.kr"
    hosts = ("oliveyoung.co.kr",)
    home_path = "/store/main/main.do"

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
    def search_url(self, keyword: str) -> str:
        from urllib.parse import quote
        return f"{self.base_url}/store/search/getSearchMain.do?query={quote(keyword)}&giftYn=N"

    def search(self, keyword: str, limit: int = 20) -> list[Product]:
        """키워드 검색.

        2026-12 확인: 검색 페이지(getSearchMain.do)는 틀만 보내고, 상품 목록은 페이지가 뜬 뒤
        스크립트가 따로 불러와 빈 칸(id="ajaxList")에 채운다. 그래서
        1) 검색 목록 주소(NewMainSearchApi.do, 기본값 DEFAULT_SEARCH_API)로 바로 받는다 (브라우저 없음, 가장 가벼움).
           beautyscope.json 의 search_api 로 바꿀 수 있고, false 면 2) 로 간다
        2) 없으면 브라우저로 페이지를 한 번 그려서 읽고, 목록을 불러온 주소를 힌트 파일로 남긴다
        3) 브라우저도 못 쓰면 빈 목록과 함께 이유를 self.notice 에 남긴다
        """
        self.notice = None
        cat = f"search:{keyword}"
        api = self.config.get("search_api", DEFAULT_SEARCH_API)
        if api:
            return self._search_http(keyword, api, limit, cat)
        r = self.http.get(self.search_url(keyword), referer=self.base_url + "/store/main/main.do")
        items = self.parse_cards(r.text, category=cat)
        if items:
            return items[:limit]
        if not self.results_load_later(r.text):
            return []
        if not self.allow_browser:
            self.notice = ("검색 결과는 페이지가 뜬 뒤 따로 불러와져요. `discover --search 선크림` 으로 그 주소를 찾아 "
                           "beautyscope.json 의 oliveyoung.search_api 에 적거나, 브라우저 사용을 허용하세요.")
            log.warning(self.notice)
            return []
        return self._search_browser(keyword, limit, cat)

    @staticmethod
    def results_load_later(html: str) -> bool:
        """목록 칸이 비어 있고 나중에 채워지는 페이지인지 (검색 페이지의 id="ajaxList")."""
        return bool(re.search(r'id=["\']ajaxList["\'][^>]*>\s*</div>', html or ""))

    def _search_http(self, keyword: str, api: dict, limit: int, cat: str) -> list[Product]:
        out: list[Product] = []
        seen: set[str] = set()
        method = api.get("method", "GET").upper()
        size = int(api.get("page_size", 24))
        page = int(api.get("first_page", 1))
        for _ in range(int(api.get("max_pages", 5))):
            vals = {"query": keyword, "page": page, "size": size,
                    "start": (page - int(api.get("first_page", 1))) * size}
            r = self.http.request(method, _fill(api["url"], vals), params=_fill(api.get("params"), vals),
                                  data=_fill(api.get("data"), vals) if method != "GET" else None,
                                  json_body=_fill(api.get("body"), vals, True) if method != "GET" else None,
                                  headers=api.get("headers"), referer=self.search_url(keyword),
                                  expect_html=False)
            batch = [p for p in self.products_from_response(r.text, cat) if p.product_id not in seen]
            if not batch:
                if not out:
                    self._save_list_response(r.text, "search_api")
                break
            for p in batch:
                seen.add(p.product_id)
                out.append(p)
            if len(out) >= limit or len(batch) < size:   # 다 모았거나 마지막 페이지
                break
            page += 1
        return out[:limit]

    def _save_list_response(self, text: str, label: str = "search_api") -> None:
        """목록 주소에서 하나도 못 읽었을 때, 받은 응답을 그대로 남긴다 (요청을 더 보내지 않고 고칠 수 있게)."""
        import os
        d = Path(os.environ.get("BEAUTYSCOPE_DATA", "data")) / "debug"
        what = {"review": "리뷰 목록", "description": "상품설명(상세 이미지)", "article": "상품정보 고시"}.get(
            label.split("_")[0], "상품 목록")
        try:
            d.mkdir(parents=True, exist_ok=True)
            path = d / f"{time.strftime('%Y%m%d_%H%M%S')}_oliveyoung_{label}.txt"
            path.write_text(text or "", encoding="utf-8")
            log.warning("%s 응답을 읽지 못했어요. 받은 응답을 %s 에 저장했어요. 이 파일을 보내 주면 읽는 방법을 맞출 수 있어요.",
                        what, path)
        except OSError:
            log.warning("%s 응답을 읽지 못했어요.", what)

    def products_from_response(self, text: str, category: str = "") -> list[Product]:
        """목록 응답 하나에서 상품 읽기: HTML 조각이면 카드로, JSON 이면 안쪽 상품/HTML 조각을 찾아서."""
        t = (text or "").lstrip()
        if t.startswith(("{", "[")):
            try:
                obj = json.loads(t)
            except Exception:
                obj = None
            if obj is not None:
                items = self._products_from_obj(obj, category)
                if items:
                    return items
                frags = [v for v in _strings(obj) if "goodsNo" in v or "goodsno" in v.lower()]
                return self.parse_cards("\n".join(frags), category) if frags else []
        return self.parse_cards(text, category)

    def _search_browser(self, keyword: str, limit: int, cat: str) -> list[Product]:
        from ..browser import BrowserSession
        log.info("검색 결과가 나중에 채워지는 페이지라 브라우저로 한 번 그려서 읽습니다.")
        with BrowserSession(capture_text=True) as b:
            self.store.count_request(self.site)
            b.goto(self.search_url(keyword), wait=4)
            try:
                b.page.wait_for_selector("#ajaxList li, #ajaxList [data-ref-goodsno]", timeout=10000)
            except Exception:
                pass
            b.check_blocked()
            items = self.parse_cards(b.rendered_html(), category=cat)
            hint = self._best_list_call(b.captured, cat)
        if hint:
            path = Path(self.store.path).parent / "oliveyoung_search_api_hint.json"
            path.write_text(json.dumps({"keyword": keyword, **hint}, ensure_ascii=False, indent=2), encoding="utf-8")
            log.info("검색 목록을 불러온 주소 후보를 %s 에 남겼어요. 확인 후 search_api 에 옮기면 다음부터 브라우저 없이 검색돼요.", path)
        return items[:limit]

    def _best_list_call(self, captured, cat: str) -> Optional[dict]:
        best, best_n = None, 0
        for c in captured:
            text = c.payload if isinstance(c.payload, str) else json.dumps(c.payload, ensure_ascii=False)
            n = len(self.products_from_response(text, cat))
            if n > best_n:
                best, best_n = {"method": c.method, "url": c.url, "post_data": c.post_data, "products": n}, n
        return best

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

        for sc in soup.find_all("script"):
            body = (sc.string or "").strip()
            if sc.get("id") == "__NEXT_DATA__" or "json" in (sc.get("type") or ""):
                try:
                    obj = json.loads(body)
                except Exception:
                    continue
                for p in self._products_from_obj(obj, category):
                    if p.product_id not in found:
                        found[p.product_id] = p
                        order.append(p.product_id)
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

    def _products_from_obj(self, obj: Any, category: str = "") -> list[Product]:
        """JSON 안에서 상품번호와 이름을 함께 가진 덩어리를 모두 찾아 상품으로 만든다."""
        found: dict[str, Product] = {}

        def walk(o: Any, depth: int = 0) -> None:
            if depth > 15:
                return
            if isinstance(o, dict):
                if "GOODS_NO" in o and "GOODS_NM" in o:
                    p = self._product_from_search_row(o, category)
                    if p and p.product_id not in found:
                        found[p.product_id] = p
                    return
                gid = str(o.get("goodsNo") or o.get("goodsNumber") or "")
                name = _first(o, NAME_KEYS)
                if BARE_ID_RE.match(gid) and name and gid not in found:
                    price = _int(_first(o, PRICE_KEYS))
                    org = _int(_first(o, LIST_PRICE_KEYS))
                    found[gid] = Product(
                        site=self.site, product_id=gid, url=self.product_url(gid), name=str(name),
                        brand=str(_first(o, BRAND_KEYS) or ""), price=price,
                        list_price=org if org and org != price else None, currency="KRW",
                        image_url=str(_first(o, IMAGE_KEYS) or ""), category=category,
                    )
                for v in o.values():
                    walk(v, depth + 1)
            elif isinstance(o, list):
                for v in o:
                    walk(v, depth + 1)

        walk(obj)
        return list(found.values())

    IMAGE_BASE = "https://image.oliveyoung.co.kr/cfimages/cf-goods/uploads/images/thumbnails/"

    def _product_from_search_row(self, o: dict, category: str = "") -> Optional[Product]:
        """검색 목록 주소(NewMainSearchApi.do)의 상품 한 줄. 2026-12-13 실제 응답으로 확인한 이름들:
        GOODS_NO 상품번호, GOODS_NM 상품명, ONL_BRND_NM 브랜드, SALE_PRC 판매가,
        SUP_PRC 정가(상세 화면의 취소선 가격과 같음: 달바 퍼플 톤업 51,000), NORM_PRC 따로 보관,
        GOODS_EVAL_SCR_VAL 10점 만점 평점(9.6 → 5점 만점 4.8), PRMUM_GDAS_TOT_CNT 리뷰 수,
        IMG_PATH_NM 썸네일 경로, STD_*_CAT_NM 표준 카테고리."""
        gid = str(o.get("GOODS_NO") or "")
        if not BARE_ID_RE.match(gid) or not o.get("GOODS_NM"):
            return None
        price = _int(o.get("SALE_PRC"))
        org = _int(o.get("SUP_PRC")) or _int(o.get("NORM_PRC"))
        score = o.get("GOODS_EVAL_SCR_VAL")
        try:
            rating = round(float(score) / 2, 2) if score not in (None, "") else None
        except (TypeError, ValueError):
            rating = None
        reviews = _int(o.get("PRMUM_GDAS_TOT_CNT"))
        one_line = _int(o.get("ONE_LINE_GDAS_TOT_CNT"))
        img = str(o.get("IMG_PATH_NM") or "")
        std_cat = " > ".join(str(o[k]) for k in ("STD_LRG_CAT_NM", "STD_MID_CAT_NM", "STD_SML_CAT_NM") if o.get(k))
        extra = {k: v for k, v in {
            "norm_price": _int(o.get("NORM_PRC")), "min_sale_price": _int(o.get("MIN_SALE_PRC")),
            "eval_score_10": score, "one_line_review_count": one_line,
            "standard_category": std_cat, "display_category": o.get("DISP_CAT_NM"),
            "barcode": o.get("MAST_LGC_GOODS_NO"), "brand_en": o.get("ONL_BRND_NM_EN"),
            "brand_code": o.get("ONL_BRND_CD"), "best": o.get("BEST_GOODS_YN") == "Y",
            "sold_out": o.get("GOODS_SOUT_INFO") not in (None, "", "N"),
        }.items() if v not in (None, "")}
        return Product(
            site=self.site, product_id=gid, url=self.product_url(gid), name=str(o["GOODS_NM"]).strip(),
            brand=str(o.get("ONL_BRND_NM") or ""), price=price,
            list_price=org if org and org != price else None, currency="KRW",
            rating=rating, review_count=reviews,
            image_url=(self.IMAGE_BASE + img) if img and not img.startswith("http") else img,
            category=category or std_cat, extra=extra,
        )

    # ── 상품 상세 ──────────────────────────────────────
    def product(self, product_id: str, details: bool = True) -> Product:
        gid = self.parse_id(product_id)
        url = self.product_url(gid)
        r = self.http.get(url, referer=self.base_url + "/store/main/main.do")
        p = self.parse_product(gid, r.text)
        options, liquor = page_options(r.text, gid)
        if options:
            p.extra["options"] = options
        if liquor is not None:
            p.extra["liquor_flag"] = liquor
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
        if details:
            self.fill_details(p)
            if p.rating is None or p.review_count is None:
                self.fill_rating(p)        # 기본 조회(details=False)는 요청 한 번으로 둔다
        return p

    def fill_rating(self, p: Product) -> None:
        """상세 HTML 에는 평점·리뷰 수가 없다(나중에 불러옴). 검색 API 는 주므로 상품명으로 한 번 검색해
        같은 상품번호의 값을 채운다. 예전에는 검색 결과가 DB에 합쳐지며 우연히 채워졌지만,
        2026-12-14 부터 검색 결과를 DB에 넣지 않아 여기서 직접 채운다. 못 찾으면 비워 둔다."""
        name = re.sub(r"\[[^\]]*\]", " ", p.name or "")       # [기획]·[어워즈] 같은 머리표는 빼고 찾는다
        query = " ".join(name.split()[:6])
        if not query:
            return
        try:
            hits = self.search(query, limit=24)
        except Exception as e:  # noqa: BLE001 - 평점을 못 채워도 수집은 계속한다
            log.info("평점을 채우려던 검색이 실패했어요: %s", e)
            return
        hit = next((h for h in hits if h.product_id == p.product_id), None)
        if hit:
            p.rating = p.rating if p.rating is not None else hit.rating
            p.review_count = p.review_count if p.review_count is not None else hit.review_count
        else:
            log.info("검색 결과에서 같은 상품번호를 못 찾아 평점을 비워 둬요 (%s).", p.product_id)

    # ── 상세 설명 이미지 + 상품정보 고시(전성분) ────────────────
    def _api_json(self, api: dict, gid: str, body: Any = None, label: str = "") -> Any:
        """설정된 주소로 JSON 을 받아 온다. JSON 이 아니거나 404 면 예비 주소로 한 번 더. 실패하면 None."""
        method = api.get("method", "GET").upper()
        vals = {"goods_no": gid}
        urls = [api["url"], *(api.get("fallback_urls") or [])]
        last_text = ""
        for i, u in enumerate(urls):
            r = self.http.request(method, _fill(u, vals), params=_fill(api.get("params"), vals),
                                  json_body=body if method != "GET" else None,
                                  headers=api.get("headers"),
                                  referer=api.get("referer") or self.product_url(gid),
                                  expect_html=False)
            last_text = r.text
            if r.status < 400:
                try:
                    return r.json()
                except Exception:
                    pass
            log.warning("%s 응답이 JSON 이 아니에요 (HTTP %s, %s)%s", label, r.status, _fill(u, vals),
                        ", 예비 주소로 한 번 더 시도" if i + 1 < len(urls) else "")
        self._save_list_response(last_text, label)
        return None

    def fill_details(self, p: Product) -> Product:
        gid = p.product_id
        api = self.config.get("description_api", DEFAULT_DESCRIPTION_API)
        if api:
            payload = self._api_json(api, gid, label="description_api")
            if payload is not None:
                kind, urls, text = description_images(payload)
                p.detail_images = urls
                p.extra["description_type"] = kind
                if text:
                    p.extra["description_text"] = text[:20000]
                if not urls:
                    log.warning("상품설명 응답은 받았지만 이미지 주소를 못 찾았어요. 응답을 debug 폴더에 저장합니다.")
                    self._save_list_response(json.dumps(payload, ensure_ascii=False), "description_api")
        api = self.config.get("article_api", DEFAULT_ARTICLE_API)
        if api:
            body = {"goodsNumber": gid, "liquorFlag": bool(p.extra.get("liquor_flag", False)),
                    "goodsOptionInfoList": p.extra.get("options") or []}
            payload = self._api_json(api, gid, body=body, label="article_api")
            if payload is not None:
                p.notice = article_notice(payload)
                p.ingredients = notice_ingredients(p.notice) or p.ingredients
                if not p.notice:
                    log.warning("상품정보 고시 응답은 받았지만 표를 못 읽었어요. 응답을 debug 폴더에 저장합니다.")
                    self._save_list_response(json.dumps(payload, ensure_ascii=False), "article_api")
        return p

    def parse_product(self, gid: str, html: str) -> Product:
        soup = BeautifulSoup(html, "html.parser")
        p = Product(site=self.site, product_id=gid, url=self.product_url(gid), currency="KRW")

        def meta(prop: str) -> str:
            t = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
            return (t.get("content") or "").strip() if t else ""

        # 0) 새 디자인 상세 페이지의 화면 칸 표시(data-qa-name). 2026-12 확인, 클래스 이름과 달리 잘 안 바뀐다
        def qa(name: str) -> str:
            t = soup.select_one(f'[data-qa-name="{name}"]')
            return t.get_text(" ", strip=True) if t else ""

        p.name = qa("text-product-title")
        p.price = _int(qa("text-product-discount-price"))
        org = _int(qa("text-product-original-price"))
        if org and org != p.price:
            p.list_price = org

        # 0-1) 같은 페이지에 심어 둔 상품 데이터(self.__next_f). 여기서는 salePrice 가 '정가', finalPrice 가 '판매가'
        rsc = rsc_text(html)
        at = rsc.find(f'"goodsNumber":"{gid}"')
        if at >= 0:
            win = rsc[max(0, at - 3000): at + 15000]
            p.name = p.name or str(_json_value(win, "goodsName") or "")
            p.brand = p.brand or str(_json_value(win, "onlineBrandName") or "")
            final = _int(_json_value(win, "finalPrice"))
            sale = _int(_json_value(win, "salePrice"))
            p.price = p.price or final or sale
            if p.list_price is None and sale and p.price and sale > p.price:
                p.list_price = sale
            cats = [_json_value(win, k) for k in ("upperCategoryName", "middleCategoryName", "lowerCategoryName")]
            if any(cats):
                p.category = " > ".join(str(c) for c in cats if c)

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
            area_text = area.get_text(" ", strip=True) if area is not None else ""
            area_text = UNIT_PRICE_RE.sub(" ", area_text)   # "(10ml당 3,390원)" 같은 단위 가격은 빼고
            prices = [_int(x) for x in PRICE_RE.findall(area_text)]
            prices = [x for x in prices if x]
            if prices:
                p.price = min(prices)
                p.list_price = max(prices) if max(prices) != min(prices) else None
        if not p.category:
            crumbs = [a.get_text(strip=True) for a in soup.select("main a[href*='dispCatNo'], .loc_history a")]
            p.category = " > ".join(dict.fromkeys(c for c in crumbs if c))[:200]
        return p

    supports_review_sort = True

    # ── 리뷰 ──────────────────────────────────────────
    def reviews(self, product_id: str, since: Optional[str] = None, max_reviews: int = 250,
                known_ids: Optional[set] = None, sort: str = "latest") -> list[Review]:
        gid = self.parse_id(product_id)
        api = self.config.get("review_api", DEFAULT_REVIEW_API)
        if api:
            return self._reviews_http(gid, api, since, max_reviews, known_ids, sort=sort)
        if not self.allow_browser:
            raise RuntimeError(
                "리뷰 데이터 주소(review_api)를 꺼 두었어요. beautyscope.json 에서 review_api 를 지우거나 브라우저 사용을 허용하세요."
            )
        out = self._reviews_browser(gid, since, max_reviews)
        return [r for r in out if not known_ids or r.review_id not in known_ids]

    def _reviews_http(self, gid: str, api: dict, since: Optional[str], max_reviews: int,
                      known_ids: Optional[set] = None, sort: str = "latest") -> list[Review]:
        if sort == "balanced":
            out: list[Review] = []
            seen: set[str] = set()
            parts: list[str] = []
            for sort_type, label, quota in _balanced_plan(max_reviews):
                chronological = sort_type == "DATETIME_DESC"
                bucket = self._reviews_http_once(
                    gid, api, since=since, max_reviews=quota, known_ids=known_ids,
                    sort_type=sort_type, chronological=chronological, global_seen=seen,
                )
                out.extend(bucket)
                parts.append(f"{label} {len(bucket)}")
            self.last_review_stop = " · ".join(parts)
            return out[:max_reviews]
        sort_type = REVIEW_SORT_TYPES.get(sort, "DATETIME_DESC")
        return self._reviews_http_once(
            gid, api, since=since, max_reviews=max_reviews, known_ids=known_ids,
            sort_type=sort_type, chronological=(sort_type == "DATETIME_DESC"),
        )

    def _reviews_http_once(self, gid: str, api: dict, *, since: Optional[str], max_reviews: int,
                           known_ids: Optional[set], sort_type: str, chronological: bool,
                           global_seen: Optional[set[str]] = None) -> list[Review]:
        out: list[Review] = []
        seen: set[str] = set()
        page = int(api.get("first_page", 1))
        size = int(api.get("page_size", 50))
        method = api.get("method", "GET").upper()
        by_cursor = api.get("paging") == "cursor"
        cursor: Any = None
        cursor_score: Any = None
        cursor_count: Any = None
        max_pages = int(api.get("max_pages", 200))
        # 왜 멈췄는지 남겨 둔다(웹 화면 작업 결과와 명령줄 끝 줄에 보인다)
        self.last_review_stop = f"요청 횟수 한도(max_pages {max_pages}번 × {size}개)에 닿음"
        for _ in range(max_pages):
            remain = max_reviews - len(seen)
            if remain <= 0:
                self.last_review_stop = f"요청한 최대 {max_reviews}개에 닿음"
                break
            req_size = min(size, remain)
            vals = {"goods_no": gid, "page": page, "size": req_size, "sort_type": sort_type,
                    "cursor": cursor, "cursor_score": cursor_score, "cursor_count": cursor_count}
            url = _fill(api["url"], vals)
            body = _fill(api.get("body"), vals, True) if method != "GET" else None
            if by_cursor and cursor is not None and isinstance(body, dict):
                body.pop("page", None)
                body.update(_fill(api.get("cursor_body") or {"cursorId": "{cursor}"}, vals, True))
            r = self.http.request(method, url, params=_fill(api.get("params"), vals),
                                  data=_fill(api.get("data"), vals) if method != "GET" and api.get("data") else None,
                                  json_body=body,
                                  headers=api.get("headers"),
                                  referer=api.get("referer") or self.product_url(gid) + "&tab=review",
                                  expect_html=False)
            try:
                payload = r.json()
            except Exception:
                log.warning("리뷰 응답이 JSON 이 아니에요 (HTTP %s). 설정을 확인하세요.", r.status)
                if not out:
                    self._save_list_response(r.text, "review_api")
                self.last_review_stop = f"리뷰 응답을 읽지 못함 (HTTP {r.status})"
                break
            got = extract_reviews(self.site, gid, payload)
            batch = [rv for rv in got if rv.review_id not in seen]
            data = payload.get("data") if isinstance(payload, dict) else None
            if not batch:
                if isinstance(data, dict) and data.get("loginRequired"):
                    log.info("올리브영 비로그인 리뷰 한도(%d개)에 닿아 멈춰요.", len(seen))
                    self.last_review_stop = f"비로그인 한도({len(seen)}개)에 닿음 · 100개 초과는 올리브영 로그인 필요"
                elif not seen:
                    self._save_list_response(r.text, "review_api")
                    self.last_review_stop = "리뷰를 하나도 읽지 못함"
                elif got:
                    # 다음 묶음을 달라고 했는데 이미 받은 리뷰만 다시 왔다: 커서가 먹히지 않은 것
                    log.warning("사이트가 이미 받은 리뷰를 다시 보내서 멈춰요(%d개째). 응답을 저장해 둘게요.", len(seen))
                    self._save_list_response(r.text, "review_api_repeat")
                    self.last_review_stop = f"사이트가 {len(seen)}개 뒤로 같은 리뷰를 다시 보냄"
                else:
                    self.last_review_stop = "사이트가 더 주지 않음(끝)"
                break
            reached_known = False
            for rv in batch:
                seen.add(rv.review_id)
                if known_ids and rv.review_id in known_ids:
                    if chronological:
                        reached_known = True   # 최신순이라 여기부터 아래는 이미 모은 리뷰
                        break
                    continue                   # 유용한순·낮은 평점순은 이미 모은 것만 건너뛴다
                if global_seen is not None and rv.review_id in global_seen:
                    continue
                if since and rv.date and rv.date < since:
                    continue
                if global_seen is not None:
                    global_seen.add(rv.review_id)
                out.append(rv)
            if reached_known:
                log.info("이미 저장된 리뷰에 닿아서 멈춰요.")
                self.last_review_stop = "이미 저장된 리뷰에 닿음"
                break
            if len(out) >= max_reviews or len(seen) >= max_reviews:
                self.last_review_stop = f"요청한 최대 {max_reviews}개에 닿음"
                break
            dates = [rv.date for rv in batch if rv.date]
            if chronological and since and dates and min(dates) < since:
                self.last_review_stop = f"{since} 이전 리뷰에 닿음"
                break
            if len(got) < req_size or (isinstance(data, dict) and data.get("hasNext") is False):
                self.last_review_stop = "마지막 묶음까지 받음"
                break
            if by_cursor:
                nxt = _next_cursor(payload, got, cursor)
                if nxt is None:
                    log.warning("다음 리뷰 묶음을 부를 커서 값을 못 찾아 여기서 멈춰요.")
                    self._save_list_response(r.text, "review_api_cursor")
                    self.last_review_stop = "다음 묶음 위치(커서)를 못 찾음"
                    break
                cursor = nxt
                cursor_score, cursor_count = _next_cursor_fields(payload)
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
    def discover_search(self, keyword: str, out_dir: str = "data") -> dict:
        """검색 페이지를 브라우저로 한 번 열고, 상품 목록을 불러오는 주소를 찾아 보고서로 남긴다."""
        from ..browser import BrowserSession
        report: dict = {"keyword": keyword, "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"), "responses": []}
        cat = f"search:{keyword}"
        with BrowserSession(capture_text=True) as b:
            self.store.count_request(self.site)
            b.goto(self.search_url(keyword), wait=4)
            try:
                b.page.wait_for_selector("#ajaxList li, #ajaxList [data-ref-goodsno]", timeout=10000)
            except Exception:
                pass
            b.check_blocked()
            report["products_on_screen"] = len(self.parse_cards(b.rendered_html(), cat))
            for c in b.captured:
                text = c.payload if isinstance(c.payload, str) else json.dumps(c.payload, ensure_ascii=False)
                items = self.products_from_response(text, cat)
                report["responses"].append({
                    "method": c.method, "status": c.status, "url": c.url, "post_data": c.post_data,
                    "kind": "html" if isinstance(c.payload, str) else "json", "bytes": len(text),
                    "products": len(items), "first_product": items[0].name[:40] if items else None,
                })
        report["responses"].sort(key=lambda x: -x["products"])
        best = next((x for x in report["responses"] if x["products"]), None)
        report["best_search_candidate"] = {k: best[k] for k in ("method", "url", "post_data")} if best else None
        out = Path(out_dir) / "discover_oliveyoung_search.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        report["report_path"] = str(out)
        return report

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
