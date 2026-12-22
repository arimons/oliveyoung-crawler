"""다이소몰 어댑터 테스트 (인터넷 없이). 실행: python -m unittest -v tests.test_daisomall

가짜 응답은 2026-12-22 실제 다이소몰 API 응답(리엔케이 선크림 1088116, 본셉 틴트 1055155)의 모양을 줄여 만든 것.
"""
import json
import os
import tempfile
import unittest

os.environ.setdefault("BEAUTYSCOPE_DATA", tempfile.mkdtemp())

from beautyscope.sites import ADAPTERS, site_for_url
from beautyscope.sites.daisomall import (DaisoMall, description_images, image_url, notice_ingredients, notice_table,
                                         parse_review, text_ingredient_blocks, text_ingredients)

INCI = ("정제수, 프로판다이올, 티타늄디옥사이드, 다이부틸아디페이트, 카프릴릭/카프릭트라이글리세라이드, "
        "1,2-헥산다이올, 나이아신아마이드, 아데노신, 향료")

OCR = ("에이징 집중 케어\n다시 쓰는 피부 시간,\n리엔케이\n\n용량 또는 중량 35mL\n제조국 대한민국\n\n전성분\n"
       + INCI + "\n\n기능성 화장품 미백·주름개선·자외선차단 3중 기능성\n\n사용할 때의 주의사항\n1. 화장품 사용 시…")

OCR_SHADES = ("제조국 한국\n\n전성분\n01 살몬 워터\n정제수, 글리세린, 프로판다이올, 티타늄디옥사이드, 페녹시에탄올\n\n"
              "04 레드 워터\n폴리글리세릴-10라우레이트, 정제수, 글리세린, 프로판다이올, 페녹시에탄올,\n적색202호\n\n"
              "사용할 때의 주의사항\n1. 화장품 사용 시…")

CMS = json.dumps({"format": "CMS_WRKSP_JSON_V1", "oprtNo": 58920, "compDataList": [
    {"compSeq": 1, "elemDataList": [{"elemTypeCd": "IMAGE", "elemData": {"srcNo": "1088116_01_00", "image": None}}]},
    {"compSeq": 2, "elemDataList": [{"elemTypeCd": "IMAGE", "elemData": {"srcNo": "1088116_01_01", "image": {
        "atchFileUrl": "/file/CMS/20261117/1088116_01_01aaa.jpg/dims/resize/850/quality/100"}}}]},
    {"compSeq": 3, "elemDataList": [{"elemTypeCd": "TITLE", "elemData": {"text": "핑크 톤 업"}},
                                    {"elemTypeCd": "IMAGE", "elemData": {"image": {
                                        "atchFileUrl": "/file/CMS/20261117/1088116_01_02bbb.jpg/dims/resize/850/quality/100"}}}]},
]}, ensure_ascii=False)

INFO = {"pdNo": "1088116", "pdNm": "리엔케이 핑크톤업래디언스선크림 35ml",
        "exhPdNm": "리엔케이 핑크 톤업 래디언스 선크림 35 ml SPF50+PA++++", "pdPrc": 5000, "revwCnt": 250, "revwAvg": "4.6",
        "brndCd": "00249", "pdBrcd": "0409910881165", "mclRank": 1, "mclRankCtgrNm": "선케어",
        "brnd": {"brndNm": "리엔케이", "engBrndNm": "re:nk"},
        "exhCtgr": [{"lctgrNm": "뷰티/위생", "mctgrNm": "선케어", "sctgrNm": "선크림"}],
        "ctts": [{"pdCttsTy": "01", "imgUrl": "/file/PD/20261117/main.jpg"},
                 {"pdCttsTy": "02", "imgUrl": "/file/PD/20261117/clip.mp4"}],
        "onldOpt": [{"onldPdNo": "1088116", "optCn": "혼합", "pdPrc": 5000}]}

NTFC = [{"ntfcNm": "화장품", "ntfcIemNm": "1. 내용물의 용량 또는 중량", "ntfcIemCn": "상세페이지 참조"},
        {"ntfcNm": "화장품", "ntfcIemNm": "6. 제조국", "ntfcIemCn": "한국"},
        {"ntfcNm": "화장품", "ntfcIemNm": "7. [화장품법]에 따라 기재·표시하여야 하는 모든 성분", "ntfcIemCn": "상세페이지 참조"}]


def review_row(no, day, text="촉촉해요<br>또 살게요", star=5, total=3, se="01"):
    return {"revwMngNo": no, "revwCn": text, "revwRgDtm": day, "stscVal": star, "mbEid": "cho*****", "totalCnt": total,
            "optCn": "", "revwSeCd": se, "rcm01Cnt": 1, "rcm02Cnt": None, "rcm03Cnt": 2,
            "attrs": [{"revwIemNm": "피부타입", "chocAns": "중성"}, {"revwIemNm": "보습력", "chocAns": "촉촉해요"}]}


class FakeResp:
    def __init__(self, payload, status=200):
        self.status, self.text = status, json.dumps(payload, ensure_ascii=False)

    def json(self):
        return json.loads(self.text)


class FakeHttp:
    """다이소몰 API 경로별로 미리 정한 응답. 리뷰는 (정렬, 쪽) 별로."""

    def __init__(self, reviews=None):
        self.calls = []
        self.reviews = reviews or {}

    def request(self, method, url, json_body=None, **kw):
        self.calls.append((method, url, json_body))
        if url.endswith("/selPdDtlInfo"):
            return FakeResp({"success": True, "data": INFO})
        if url.endswith("/selPdDtlDesc"):
            return FakeResp({"success": True, "data": {"pdDtlNoti": [], "pdDtlDesc": {"pdDtlDc": CMS, "vsipPdDtl": OCR}}})
        if url.endswith("/selPdDtlNtfc"):
            return FakeResp({"success": True, "data": NTFC})
        if url.endswith("/selRevwList"):
            rows = self.reviews.get((json_body["sortCond"], json_body["currentPage"]), [])
            return FakeResp({"success": True, "data": {"pdRevwList": rows, "pdData": [{"pdTy": "01"}]}})
        return FakeResp({"success": False, "message": "모름"}, 404)

    def get(self, url, params=None, **kw):
        self.calls.append(("GET", url, params))
        docs = [{"pdNo": "1088116", "exhPdNm": "리엔케이 핑크 톤업 래디언스 선크림 35 ml", "pdPrc": "5000",
                 "brndNm": "리엔케이>00249>리엔케이", "avgStscVal": "4.6", "revwCnt": "249",
                 "pdImgUrl": "/file/PD/20261117/main.jpg", "exhLargeCtgrNm": "뷰티/위생", "exhMiddleCtgrNm": "선케어",
                 "exhSmallCtgrNm": "선크림", "soldOutYn": "N"},
                {"pdNo": "1088116", "exhPdNm": "중복", "pdPrc": "5000"}]
        return FakeResp({"resultSet": {"errorCode": 0, "result": [{"groupResult": []},
                                                                  {"totalSize": 2, "resultDocuments": docs}]}})


def adapter(http):
    ad = DaisoMall.__new__(DaisoMall)
    ad.http, ad.store, ad.config, ad.allow_browser = http, None, {"review_page_size": 10}, False
    return ad


class DaisoRoutingTest(unittest.TestCase):
    def test_registered_and_routed(self):
        self.assertIn("daisomall", ADAPTERS)
        self.assertEqual(site_for_url("https://www.daisomall.co.kr/pd/pdr/SCR_PDR_0001?pdNo=1088116"), "daisomall")
        self.assertEqual(site_for_url("https://m.daisomall.co.kr/pd/pdl/SCR_PDL_0001?pdNo=1088116"), "daisomall")

    def test_parse_id(self):
        ad = adapter(None)
        self.assertEqual(ad.parse_id("https://www.daisomall.co.kr/pd/pdr/SCR_PDR_0001?pdNo=1088116"), "1088116")
        self.assertEqual(ad.parse_id("B202605202071"), "B202605202071")
        self.assertEqual(ad.parse_id(" 1088116 "), "1088116")
        with self.assertRaises(ValueError):
            ad.parse_id("https://www.daisomall.co.kr/ds/dst/SCR_DST_0015?searchTerm=선크림")
        with self.assertRaises(ValueError):
            ad.parse_id("선크림")


class DaisoParseTest(unittest.TestCase):
    def test_image_url_drops_resize_tail(self):
        self.assertEqual(image_url("/file/CMS/20261117/a.jpg/dims/resize/850/quality/100"),
                         "https://cdn.daisomall.co.kr/file/CMS/20261117/a.jpg")
        self.assertEqual(image_url("https://cdn.daisomall.co.kr/file/PD/b.png/dims/resize/850"),
                         "https://cdn.daisomall.co.kr/file/PD/b.png")
        self.assertEqual(image_url(""), "")

    def test_cms_description_in_order_and_skips_empty_slots(self):
        kind, urls, text = description_images(CMS)
        self.assertEqual(kind, "cms")
        self.assertEqual(urls, ["https://cdn.daisomall.co.kr/file/CMS/20261117/1088116_01_01aaa.jpg",
                                "https://cdn.daisomall.co.kr/file/CMS/20261117/1088116_01_02bbb.jpg"])
        self.assertIn("핑크 톤 업", text)

    def test_html_description(self):
        html = ('<p><img src="https://cdn.daisomall.co.kr/file/PD/20260224/x_01_01.jpg/dims/resize/850/quality/100" alt="">'
                '<img src="https://cdn.daisomall.co.kr/file/PD/20260224/x_01_02.jpg"></p>')
        kind, urls, _ = description_images(html)
        self.assertEqual(kind, "html")
        self.assertEqual([u.rsplit("/", 1)[-1] for u in urls], ["x_01_01.jpg", "x_01_02.jpg"])

    def test_notice_and_reference_only_ingredients(self):
        notice = notice_table(NTFC)
        self.assertEqual(notice[0]["title"], "화장품")
        self.assertEqual(notice[0]["items"]["제조국"], "한국")
        self.assertEqual(notice_ingredients(notice), "")      # '상세페이지 참조' 는 전성분이 아니다
        notice[0]["items"]["[화장품법]에 따라 기재·표시하여야 하는 모든 성분"] = INCI
        self.assertEqual(notice_ingredients(notice), INCI)

    def test_ingredients_from_ocr_text(self):
        self.assertEqual(text_ingredients(OCR), INCI)
        self.assertEqual(text_ingredients("성분 이야기 없음, 그냥 설명"), "")

    def test_ingredients_by_shade(self):
        blocks = text_ingredient_blocks(OCR_SHADES)
        self.assertEqual(list(blocks), ["01 살몬 워터", "04 레드 워터"])
        self.assertTrue(blocks["04 레드 워터"].endswith("페녹시에탄올, 적색202호"))   # 줄이 넘어간 전성분도 잇는다
        self.assertTrue(text_ingredients(OCR_SHADES, "[04 레드워터] 본셉 워터 베일 틴트").startswith("폴리글리세릴"))
        self.assertTrue(text_ingredients(OCR_SHADES, "본셉 워터 베일 틴트").startswith("정제수"))

    def test_review_row(self):
        r = parse_review("1088116", review_row(12535109, "2026-11-25"))
        self.assertEqual(r.review_id, "12535109")
        self.assertEqual(r.text, "촉촉해요\n또 살게요")
        self.assertEqual(r.skin_info, "피부타입: 중성 · 보습력: 촉촉해요")
        self.assertEqual((r.rating, r.helpful, r.date), (5.0, 3, "2026-11-25"))
        self.assertIsNone(parse_review("1088116", review_row(1, "2026-11-25", text="", se="04")))   # 별점만


class DaisoAdapterTest(unittest.TestCase):
    def test_search(self):
        items = adapter(FakeHttp()).search("선크림", limit=5)
        self.assertEqual(len(items), 1)                        # 같은 번호는 한 번만
        p = items[0]
        self.assertEqual((p.brand, p.price, p.rating, p.review_count, p.currency), ("리엔케이", 5000, 4.6, 249, "KRW"))
        self.assertEqual(p.category, "뷰티/위생 > 선케어 > 선크림")
        self.assertTrue(p.image_url.startswith("https://cdn.daisomall.co.kr/file/PD/"))

    def test_product_with_details(self):
        http = FakeHttp()
        p = adapter(http).product("https://www.daisomall.co.kr/pd/pdr/SCR_PDR_0001?pdNo=1088116")
        self.assertEqual([c[1].rsplit("/", 1)[-1] for c in http.calls], ["selPdDtlInfo", "selPdDtlDesc", "selPdDtlNtfc"])
        self.assertTrue(all(c[0] == "POST" and c[2] == {"pdNo": "1088116"} for c in http.calls))
        self.assertEqual(p.name, "리엔케이 핑크 톤업 래디언스 선크림 35 ml SPF50+PA++++")
        self.assertEqual((p.brand, p.price, p.rating, p.review_count), ("리엔케이", 5000, 4.6, 250))
        self.assertEqual(len(p.detail_images), 2)
        self.assertEqual(p.ingredients, INCI)
        self.assertEqual(p.extra["ingredients_source"], "상세 이미지 글자(다이소몰 OCR)")
        self.assertEqual(p.extra["description_type"], "cms")
        self.assertIn("전성분", p.extra["description_text"])
        self.assertEqual(p.extra["gallery_images"], ["https://cdn.daisomall.co.kr/file/PD/20261117/main.jpg"])
        self.assertEqual(p.extra["videos"], ["https://cdn.daisomall.co.kr/file/PD/20261117/clip.mp4"])
        self.assertEqual(p.extra["category_rank"], "선케어 1위")
        self.assertNotIn("ingredients_missing", p.extra)

    def test_product_basic_is_one_request(self):
        http = FakeHttp()
        p = adapter(http).product("1088116", details=False)
        self.assertEqual(len(http.calls), 1)
        self.assertEqual(p.detail_images, [])

    def test_latest_reviews_stop_at_known_and_skip_star_only(self):
        rows1 = [review_row(30 - i, f"2026-12-{20 - i:02d}", total=13) for i in range(9)]
        rows1.append(review_row(99, "2026-12-01", text="", se="04", total=13))
        rows2 = [review_row(20 - i, f"2026-11-{20 - i:02d}", total=13) for i in range(3)]
        ad = adapter(FakeHttp({("LAT", 1): rows1, ("LAT", 2): rows2}))
        out = ad.reviews("1088116", known_ids={"19"}, sort="latest")
        self.assertEqual(len(out), 10)                          # 1쪽 9개 + 2쪽 첫 1개, 저장된 19번에서 멈춤
        self.assertEqual(out[-1].review_id, "20")
        self.assertIn("별점만 남긴 리뷰 1개", ad.last_review_stop)

    def test_balanced_uses_sorts_without_duplicates(self):
        same = [review_row(i, "2026-12-10", total=5) for i in range(1, 6)]
        ad = adapter(FakeHttp({("RCM", 1): same, ("RSTAR", 1): list(reversed(same)), ("LAT", 1): same}))
        out = ad.reviews("1088116", max_reviews=5, sort="balanced")
        self.assertEqual(sorted(r.review_id for r in out), ["1", "2", "3", "4", "5"])
        self.assertIn("도움순 2", ad.last_review_stop)
        sorts = [c[2]["sortCond"] for c in ad.http.calls]
        self.assertEqual(sorts, ["RCM", "RSTAR", "LAT"])


if __name__ == "__main__":
    unittest.main()
