"""다이소몰(daisomall.co.kr) 어댑터.

확인된 사실 (2026-12-22, 클라우드에서 크롬 흉내 HTTP 로 직접 받아 봄. 브라우저·로그인·쿠키 없이 모두 받힘)
- 상품 주소: https://www.daisomall.co.kr/pd/pdr/SCR_PDR_0001?pdNo=1088116 (pdNo 는 숫자, 묶음 상품은 B2026… 처럼 글자가 앞에 붙음)
- 화면(Nuxt)은 데이터를 JSON 으로 따로 받는다. 모두 POST + JSON 본문 {"pdNo": ...}, 주소 앞부분 https://www.daisomall.co.kr/api
  · /pd/pdr/pdDtl/selPdDtlInfo   상품 기본: 이름(exhPdNm)·가격(pdPrc)·브랜드(brnd)·분류(exhCtgr)·평점(revwAvg)·리뷰 수(revwCnt)
                                 ·상품 사진(ctts)·옵션(onldOpt)·바코드(pdBrcd)
  · /pd/pdr/pdDtl/selPdDtlDesc   상세 설명. data.pdDtlDesc.pdDtlDc 가 두 가지 모양:
                                   (1) 예전 상품: HTML(<img src=...>) — 긴 이미지 한두 장인 경우가 많다
                                   (2) 새 상품: CMS JSON ("format": "CMS_WRKSP_JSON_V1") — compDataList[].elemDataList[] 의
                                       IMAGE 요소 elemData.image.atchFileUrl 이 화면 순서대로 잘린 이미지 조각
                                 data.pdDtlDesc.vsipPdDtl = 다이소몰이 상세 이미지를 글자로 읽어 둔 텍스트(OCR 로 보임).
                                 전성분·용량·사용기한·제조사가 이 글자 안에 들어 있는 상품이 많다(없는 상품도 있음).
  · /pd/pdr/pdDtl/selPdDtlNtfc   상품정보 제공고시 표. 화장품은 대부분 '상세페이지 참조' 로만 적혀 있다.
  · /pd/pds/revw/selRevwList     리뷰 목록. pageSize·currentPage·sortCond(RCM 추천순 · LAT 최신순 · HSTAR · RSTAR).
                                 로그인 없이 끝까지 넘어간다(250개 상품에서 50개씩 5쪽 모두 확인).
  · /pd/pds/revw/selRevwAttr     리뷰 요약: 평균, 항목별(피부타입·보습력·자극도…) 응답 비율.
- 검색: GET https://www.daisomall.co.kr/ssn/search/SearchGoods?searchTerm=…&cntPerPage=…&pageNum=…&sleStsCd=03
  resultSet.result[1].resultDocuments 가 상품 목록(pdNo, exhPdNm, pdPrc, brndNm '이름>코드>이름', avgStscVal, revwCnt …).
- 이미지 주소: https://cdn.daisomall.co.kr + 경로. 경로 끝의 '/dims/resize/850/quality/100' 은 화면용 줄인 크기인데
  CMS 조각에는 붙이면 404 가 난다 → 떼고 원본(850-1000px 폭)을 받는다.
- 색상 다른 틴트 같은 상품은 옵션이 아니라 상품번호가 따로다.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from ..models import Product, Review
from .base import SiteAdapter
from .common import balanced_plan, keep_newer, save_debug, strip_tags, to_int

log = logging.getLogger("beautyscope.daisomall")

CDN = "https://cdn.daisomall.co.kr"
API = "https://www.daisomall.co.kr/api"
SEARCH_API = "https://www.daisomall.co.kr/ssn/search/SearchGoods"

ID_RE = re.compile(r"^[A-Z]{0,2}\d{5,16}$")
DIMS_RE = re.compile(r"/dims/.*$")
IMG_SRC_RE = re.compile(r"""<img\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']""", re.I)

# 화면의 정렬 값 (사이트 화면의 정렬 메뉴: 추천순·최신순·별점높은순·별점낮은순)
REVIEW_SORTS = {"latest": "LAT", "useful": "RCM", "low_rating": "RSTAR", "high_rating": "HSTAR"}

# 전성분 머리말 (상세 이미지를 읽은 글자 안에서 찾는다)
INGREDIENT_HEAD_RE = re.compile(
    r"(?:\[\s*)?(?:전\s*성\s*분|모든\s*성분|화장품법에\s*따라\s*기재[^\n]{0,30}성분|ingredients?)(?:\s*\])?\s*[:：]?\s*",
    re.I)
# 전성분 다음에 흔히 오는 칸 이름: 여기서 끊는다
NEXT_SECTION_RE = re.compile(
    r"^\s*(?:\[?\s*)?(기능성|용법|사용\s*방법|사용할\s*때의?\s*주의|주의\s*사항|품질\s*보증|소비자\s*상담|제조(?:업자|국|사)|"
    r"책임\s*판매|사용\s*기한|용량|내용물의|제품\s*주요\s*사양|보관)", re.M)
NOT_GIVEN = ("상세페이지 참조", "상세 페이지 참조", "상세설명 참조", "상세페이지참조", "")


def image_url(path: str) -> str:
    """경로 → 원본 이미지 주소 (/dims/… 크기 줄이기 꼬리는 뗀다)."""
    p = (path or "").strip()
    if not p:
        return ""
    if p.startswith("//"):
        p = "https:" + p
    elif not p.startswith("http"):
        p = CDN + ("" if p.startswith("/") else "/") + p
    return DIMS_RE.sub("", p)


def description_images(dc: str) -> tuple[str, list[str], str]:
    """상세 설명(pdDtlDc) → (종류 'cms'·'html'·'none', 이미지 주소들(화면 순서), 글자 요소).

    CMS 모양은 이미지 칸 중 image 가 비어 있는 자리(빈 칸)는 건너뛴다. 제목·본문 같은 글자 요소가 있으면 모아 둔다."""
    dc = dc or ""
    if "CMS_WRKSP_JSON_V1" in dc:
        try:
            doc = json.loads(dc)
        except ValueError:
            doc = None
        if isinstance(doc, dict):
            urls, texts = [], []
            for comp in doc.get("compDataList") or []:
                for el in (comp or {}).get("elemDataList") or []:
                    data = (el or {}).get("elemData") or {}
                    img = data.get("image") if isinstance(data, dict) else None
                    if isinstance(img, dict) and img.get("atchFileUrl"):
                        urls.append(image_url(img["atchFileUrl"]))
                    for key in ("text", "title", "desc", "lawText"):
                        v = data.get(key) if isinstance(data, dict) else None
                        if isinstance(v, str) and v.strip():
                            texts.append(strip_tags(v))
                    for key in ("items", "rows"):
                        for it in (data.get(key) if isinstance(data, dict) else None) or []:
                            if isinstance(it, str) and it.strip():
                                texts.append(it.strip())
                            elif isinstance(it, dict):
                                cells = [str(v).strip() for v in it.values() if isinstance(v, str) and v.strip()]
                                if cells:
                                    texts.append(" : ".join(cells))
            return "cms", _dedupe(urls), "\n".join(texts)
    srcs = [image_url(s.replace("&amp;", "&")) for s in IMG_SRC_RE.findall(dc)]
    if srcs:
        return "html", _dedupe(srcs), strip_tags(re.sub(r"<img\b[^>]*>", " ", dc, flags=re.I))
    return "none", [], strip_tags(dc)


def _dedupe(seq: list[str]) -> list[str]:
    seen, out = set(), []
    for s in seq:
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def notice_table(rows: Any) -> list[dict]:
    """selPdDtlNtfc 응답 → [{"title": 고시 종류, "items": {항목: 내용}}]."""
    tables: dict[str, dict] = {}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        title = str(r.get("ntfcNm") or "상품정보 제공고시")
        name = re.sub(r"^\s*\d+\.\s*", "", str(r.get("ntfcIemNm") or "")).strip()
        if name:
            tables.setdefault(title, {})[name] = strip_tags(str(r.get("ntfcIemCn") or ""))
    return [{"title": t, "items": items} for t, items in tables.items()]


def notice_ingredients(notice: list[dict]) -> str:
    """고시 표의 '모든 성분' 칸. '상세페이지 참조' 같은 안내만 있으면 빈 글자."""
    for t in notice or []:
        for k, v in (t.get("items") or {}).items():
            if "성분" in k and v.strip() not in NOT_GIVEN and v.count(",") >= 3:
                return v.strip()
    return ""


def text_ingredient_blocks(text: str) -> dict[str, str]:
    """상세 이미지를 읽은 글자에서 전성분 부분만 → {표시 이름: 전성분}.

    보통은 머리말('전성분') 뒤 쉼표 많은 덩어리 하나({"": …}). 틴트처럼 색상별로
    '01 살몬 워터' 줄 + 전성분 줄이 이어지면 색상 이름마다 따로 담는다. 다음 칸 이름(주의사항 등) 전까지 본다."""
    best: dict[str, str] = {}
    for m in INGREDIENT_HEAD_RE.finditer(text or ""):
        rest = text[m.end():m.end() + 20000]
        cut = NEXT_SECTION_RE.search(rest)
        if cut and cut.start() > 0:
            rest = rest[:cut.start()]
        blocks: dict[str, list[str]] = {}
        label, prev = "", ""
        for line in (l.strip() for l in rest.split("\n")):
            if not line:
                continue
            if line.count(",") >= 4 or (prev.endswith(",") and label in blocks):
                blocks.setdefault(label, []).append(line)     # 전성분 줄 (앞 줄이 쉼표로 끝나면 이어지는 줄)
            elif len(line) <= 40:
                label = line                                   # 짧은 줄 = 색상/구성 이름 ('01 살몬 워터')
            elif blocks:
                break                                          # 긴 설명 줄이 나오면 전성분 끝
            prev = line
        found = {k: " ".join(v).strip().rstrip(".") for k, v in blocks.items()}
        if sum(v.count(",") for v in found.values()) > sum(v.count(",") for v in best.values()):
            best = found
    if len(best) == 1:
        return {"": next(iter(best.values()))}
    return best


def _norm(s: str) -> str:
    return re.sub(r"[\s\[\]()_\-·]", "", s or "").lower()


def text_ingredients(text: str, product_name: str = "") -> str:
    """전성분 하나. 색상별로 나뉘어 있으면 상품 이름에 든 색상의 것, 못 고르면 첫 번째."""
    blocks = text_ingredient_blocks(text)
    if not blocks:
        return ""
    if len(blocks) > 1 and product_name:
        name = _norm(product_name)
        for label, inci in blocks.items():
            if label and _norm(label) in name:
                return inci
    return next(iter(blocks.values()))


class DaisoMall(SiteAdapter):
    site = "daisomall"
    base_url = "https://www.daisomall.co.kr"
    hosts = ("daisomall.co.kr",)
    home_path = "/"
    supports_review_sort = True

    # ── 주소 ──────────────────────────────────────────
    def parse_id(self, url_or_id: str) -> str:
        s = (url_or_id or "").strip()
        if "://" in s:
            q = parse_qs(urlparse(s).query)
            pid = (q.get("pdNo") or q.get("pdno") or [""])[0].strip()
            if pid:
                return pid
            raise ValueError(f"다이소몰 주소에서 상품번호(pdNo)를 찾을 수 없어요: {url_or_id}")
        if ID_RE.match(s):
            return s
        raise ValueError(f"다이소몰 상품번호가 아니에요 (예: 1088116): {url_or_id}")

    def product_url(self, pid: str) -> str:
        return f"{self.base_url}/pd/pdr/SCR_PDR_0001?pdNo={pid}"

    def _post(self, path: str, body: dict, label: str) -> Any:
        """다이소몰 API 한 번. 성공하면 data 칸, 아니면 None (응답은 debug 폴더에)."""
        r = self.http.request("POST", API + path, json_body=body, expect_html=False,
                              referer=self.product_url(body.get("pdNo", "")) if body.get("pdNo") else self.base_url + "/",
                              headers={"Accept": "application/json, text/plain, */*", "Origin": self.base_url})
        try:
            payload = r.json()
        except ValueError:
            save_debug(self.site, label, r.text)
            log.warning("%s 응답이 JSON 이 아니에요 (HTTP %s)", label, r.status)
            return None
        if r.status >= 400 or not isinstance(payload, dict) or payload.get("success") is False:
            save_debug(self.site, label, r.text)
            log.warning("%s 응답이 실패로 왔어요 (HTTP %s): %s", label, r.status,
                        (payload.get("message") if isinstance(payload, dict) else "") or "")
            return None
        return payload.get("data")

    # ── 검색 ─────────────────────────────────────────
    def search(self, keyword: str, limit: int = 20) -> list[Product]:
        out: list[Product] = []
        seen: set[str] = set()
        per = max(1, min(int(self.config.get("search_page_size", 60)), 60))
        for page in range(1, 20):
            params = {"searchTerm": keyword, "searchQuery": "Q1", "searchSort": "", "cntPerPage": str(per),
                      "pageNum": str(page), "userId": "", "sleStsCd": "03"}
            r = self.http.get(SEARCH_API, params=params, expect_html=False, referer=self.base_url + "/",
                              headers={"Accept": "application/json, text/plain, */*"})
            try:
                docs = r.json()["resultSet"]["result"][1]["resultDocuments"] or []
            except (ValueError, KeyError, IndexError, TypeError):
                save_debug(self.site, "search", r.text)
                break
            for d in docs:
                p = self.parse_search_item(d)
                if p and p.product_id not in seen:
                    seen.add(p.product_id)
                    out.append(p)
                    if len(out) >= limit:
                        return out
            if len(docs) < per:
                break
        return out

    def parse_search_item(self, d: dict) -> Optional[Product]:
        pid = str(d.get("pdNo") or "").strip()
        name = str(d.get("exhPdNm") or d.get("pdNm") or "").strip()
        if not pid or not name:
            return None
        brand = str(d.get("brndNm") or "").split(">")[0].strip()
        cat = " > ".join(str(d[k]) for k in ("exhLargeCtgrNm", "exhMiddleCtgrNm", "exhSmallCtgrNm") if d.get(k))
        extra = {k: v for k, v in {
            "sold_out": d.get("soldOutYn") == "Y" or None, "new": d.get("newPdYn") == "Y" or None,
            "keywords": d.get("keywdCn"), "order_qty": to_int(d.get("totOrQy")), "online_only": d.get("onlyOnlYn") == "Y" or None,
        }.items() if v not in (None, "")}
        rating = d.get("avgStscVal") or d.get("revwStsc")
        try:
            rating = float(rating) if rating not in (None, "") else None
        except (TypeError, ValueError):
            rating = None
        return Product(site=self.site, product_id=pid, url=self.product_url(pid), name=name, brand=brand,
                       price=to_int(d.get("pdPrc")), currency="KRW", rating=rating, review_count=to_int(d.get("revwCnt")),
                       image_url=image_url(str(d.get("pdImgUrl") or "")), category=cat, extra=extra)

    # ── 상품 ─────────────────────────────────────────
    def product(self, product_id: str, details: bool = True) -> Product:
        pid = self.parse_id(product_id)
        info = self._post("/pd/pdr/pdDtl/selPdDtlInfo", {"pdNo": pid}, "product_info")
        if not isinstance(info, dict) or not (info.get("exhPdNm") or info.get("pdNm")):
            raise RuntimeError(f"다이소몰에서 상품 {pid} 정보를 못 받았어요 (판매 종료이거나 번호가 틀렸을 수 있어요).")
        p = self.parse_info(pid, info)
        if details:
            self.fill_details(p)
        return p

    def parse_info(self, pid: str, d: dict) -> Product:
        brnd = d.get("brnd") if isinstance(d.get("brnd"), dict) else {}
        cat = ((d.get("exhCtgr") or [{}])[0]) or {}
        category = " > ".join(str(cat[k]) for k in ("lctgrNm", "mctgrNm", "sctgrNm") if cat.get(k))
        rating = d.get("revwAvg")
        try:
            rating = float(rating) if rating not in (None, "") else None
        except (TypeError, ValueError):
            rating = None
        photos, videos = [], []
        for c in d.get("ctts") or []:
            u = image_url(str((c or {}).get("imgUrl") or ""))
            if not u:
                continue
            (videos if str(c.get("pdCttsTy")) == "02" or u.lower().endswith(".mp4") else photos).append(u)
        options = [{k: v for k, v in {"option_no": o.get("onldPdNo"), "name": o.get("optCn") or o.get("exhPdNm"),
                                       "price": o.get("pdPrc"), "stock": o.get("stckQy"), "sold_out": o.get("soldout")}.items()
                    if v not in (None, "")} for o in d.get("onldOpt") or [] if isinstance(o, dict)]
        extra = {k: v for k, v in {
            "brand_en": brnd.get("engBrndNm"), "brand_code": d.get("brndCd") or brnd.get("brndCd"),
            "brand_desc": (brnd.get("brndDc") or "").strip() or None, "barcode": d.get("pdBrcd"),
            "stock": d.get("stckQy"), "best": d.get("bestYn") == "Y" or None, "new": d.get("newPdYn") == "Y" or None,
            "wish_count": d.get("zzimCnt"), "category_rank": (f"{d.get('mclRankCtgrNm')} {d.get('mclRank')}위"
                                                               if d.get("mclRank") and d.get("mclRankCtgrNm") else None),
            "gallery_images": photos or None, "videos": videos or None,
            "options": options if len(options) > 1 else None,
            "emblems": [e.get("emblmNm") for e in d.get("emblm") or [] if isinstance(e, dict) and e.get("emblmNm")] or None,
            "system_name": d.get("pdNm") if d.get("pdNm") and d.get("pdNm") != d.get("exhPdNm") else None,
        }.items() if v not in (None, "", [], {})}
        return Product(site=self.site, product_id=pid, url=self.product_url(pid),
                       name=str(d.get("exhPdNm") or d.get("pdNm") or "").strip(),
                       brand=str(brnd.get("brndNm") or d.get("brndNm") or "").strip(),
                       price=to_int(d.get("pdPrc")), currency="KRW", rating=rating,
                       review_count=to_int(d.get("revwCnt")), image_url=photos[0] if photos else image_url(str(d.get("imgUrl") or "")),
                       category=category, extra=extra)

    def fill_details(self, p: Product) -> Product:
        """상세 설명 이미지 조각 + 다이소몰이 이미지를 읽어 둔 글자 + 상품정보 고시 → 전성분."""
        desc = self._post("/pd/pdr/pdDtl/selPdDtlDesc", {"pdNo": p.product_id}, "description_api")
        ocr = ""
        if isinstance(desc, dict):
            dd = desc.get("pdDtlDesc") or {}
            kind, urls, text = description_images(dd.get("pdDtlDc") or "")
            p.detail_images = urls
            p.extra["description_type"] = kind
            ocr = strip_tags(dd.get("vsipPdDtl") or "")
            if ocr:
                # 다이소몰이 상세 이미지를 글자로 읽어 둔 것. 사람이 쓴 글이 아니라 오타·빠진 줄이 있을 수 있다
                p.extra["description_text"] = ocr[:20000]
                p.extra["description_text_source"] = "다이소몰이 상세 이미지를 읽은 글자(OCR)"
            elif text:
                p.extra["description_text"] = text[:20000]
            if not urls:
                log.warning("상세 설명은 받았지만 이미지 주소를 못 찾았어요.")
                save_debug(self.site, "description_api", json.dumps(desc, ensure_ascii=False))
        rows = self._post("/pd/pdr/pdDtl/selPdDtlNtfc", {"pdNo": p.product_id}, "notice_api")
        p.notice = notice_table(rows)
        ing = notice_ingredients(p.notice)
        if ing:
            p.ingredients, p.extra["ingredients_source"] = ing, "상품정보 제공고시"
        else:
            blocks = text_ingredient_blocks(ocr)
            ing = text_ingredients(ocr, p.name)
            if ing:
                p.ingredients, p.extra["ingredients_source"] = ing, "상세 이미지 글자(다이소몰 OCR)"
            if len(blocks) > 1:
                # 한 상세 페이지에 여러 색상·구성의 전성분이 같이 실린 경우: 모두 남기고, 고른 것을 적어 둔다
                p.extra["ingredients_by_variant"] = blocks
                p.extra["ingredients_variant"] = next((k for k, v in blocks.items() if v == ing), "")
        if not p.ingredients:
            p.extra["ingredients_missing"] = ("고시 표는 '상세페이지 참조'이고, 다이소몰이 읽어 둔 글자에도 전성분이 없어요. "
                                              "상세 이미지 AI 분석으로 채울 수 있어요.")
        return p

    # ── 리뷰 ─────────────────────────────────────────
    def reviews(self, product_id: str, since: Optional[str] = None, max_reviews: int = 300,
                known_ids: Optional[set] = None, sort: str = "latest") -> list[Review]:
        """sort: latest · useful(추천순) · low_rating · high_rating · balanced(추천 40 · 낮은 별점 40 · 최신 20)."""
        pid = self.parse_id(product_id)
        self._star_ids: set[str] = set()
        if sort != "balanced":
            out = self._reviews_once(pid, REVIEW_SORTS.get(sort, "LAT"), since, known_ids, max_reviews, set())
            if self._star_ids:
                self.last_review_stop = f"별점만 남긴 리뷰 {len(self._star_ids)}개는 글이 없어 뺌"
            return out
        out: list[Review] = []
        seen: set[str] = set()
        parts = []
        for k, label, quota in balanced_plan(max_reviews):
            bucket = self._reviews_once(pid, REVIEW_SORTS[k], since, known_ids, quota, seen)
            out += bucket
            parts.append(f"{label} {len(bucket)}")
        if self._star_ids:
            parts.append(f"별점만 남긴 리뷰 {len(self._star_ids)}개는 글이 없어 뺌")
        self.last_review_stop = " · ".join(parts)
        return out[:max_reviews]

    def _reviews_once(self, pid: str, sort_cond: str, since: Optional[str], known_ids: Optional[set],
                      quota: int, seen: set) -> list[Review]:
        chronological = sort_cond == "LAT"
        if not hasattr(self, "_star_ids"):
            self._star_ids = set()
        size = max(10, min(int(self.config.get("review_page_size", 50)), 100))
        max_pages = int(self.config.get("review_max_pages", 40))
        known = set(known_ids or ())
        out: list[Review] = []
        total = None
        for page in range(1, max_pages + 1):
            if len(out) >= quota:
                break
            body = {"pdNo": pid, "pageSize": size, "currentPage": page, "filter": "ALL", "sortCond": sort_cond,
                    "useCommonPaging": False, "cttsOnlyYn": "N", "onldPdNoList": []}
            data = self._post("/pd/pds/revw/selRevwList", body, "reviews")
            rows = (data or {}).get("pdRevwList") if isinstance(data, dict) else None
            if not rows:
                break
            if total is None:
                total = to_int(rows[0].get("totalCnt"))
                if page == 1 and not seen and not out:
                    log.info("다이소몰 리뷰 전체 %s개", total)
            batch = [r for r in (parse_review(pid, x) for x in rows) if r]
            # 별점만 남긴 리뷰(revwSeCd 04, 글 없음)는 리뷰 수(totalCnt)에는 들어가지만 글이 없어 뺀다
            ids = {rv.review_id for rv in batch}
            self._star_ids.update(str(x.get("revwMngNo")) for x in rows if str(x.get("revwMngNo")) not in ids)
            if chronological:
                keep, reached = keep_newer(batch, since, known_ids)
            else:
                keep, reached = [rv for rv in batch if rv.review_id not in known], False
            keep = [rv for rv in keep if rv.review_id not in seen][:quota - len(out)]
            seen.update(rv.review_id for rv in keep)   # 실제로 담은 것만 '받음'으로 (못 담은 것은 다음 정렬에서 받게)
            out += keep
            if reached or len(rows) < size or (total is not None and page * size >= total):
                break
            if chronological and since and batch and batch[-1].date and batch[-1].date < since:
                break
        return out

    def review_summary(self, product_id: str) -> dict:
        """리뷰 요약: 평균 별점, 항목별(피부타입·보습력…) 응답 비율. 요청 한 번."""
        pid = self.parse_id(product_id)
        data = self._post("/pd/pds/revw/selRevwAttr", {"pdNo": pid}, "review_summary") or {}
        out = {"average": None, "attributes": []}
        rv = data.get("pdRevw") if isinstance(data, dict) else None
        if isinstance(rv, dict):
            out["average"] = rv.get("revwAvg")
        for a in (data.get("pdRevwAttr") if isinstance(data, dict) else None) or []:
            answers = {a.get(f"revwAttrNm{i}"): a.get(f"perc{i}") for i in range(1, 6) if a.get(f"revwAttrNm{i}")}
            if answers:
                out["attributes"].append({"item": a.get("revwIemNm"), "question": a.get("qsnCn"), "percent": answers})
        return out


def parse_review(pid: str, r: dict) -> Optional[Review]:
    rid = r.get("revwMngNo")
    text = strip_tags(str(r.get("revwCn") or ""))
    if rid is None or not text:
        return None
    skin = " · ".join(f"{a.get('revwIemNm')}: {a.get('chocAns')}" for a in r.get("attrs") or []
                      if isinstance(a, dict) and a.get("revwIemNm") and a.get("chocAns"))
    helpful = sum(to_int(r.get(f"rcm0{i}Cnt")) or 0 for i in (1, 2, 3))
    try:
        rating = float(r.get("stscVal")) if r.get("stscVal") not in (None, "") else None
    except (TypeError, ValueError):
        rating = None
    return Review(site="daisomall", product_id=pid, review_id=str(rid), text=text,
                  date=str(r.get("revwRgDtm") or "")[:10], rating=rating, author=str(r.get("mbEid") or ""),
                  skin_info=skin, option=str(r.get("optCn") or ""), helpful=helpful,
                  raw=json.dumps(r, ensure_ascii=False))
