"""가짜 응답으로 확인하는 테스트 (인터넷 접속 없이). 실행: python -m unittest -v"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from beautyscope.blocking import BlockedError, DailyCapReached, RateLimitedError, looks_like_challenge
from beautyscope.http import Fetcher, FetchSettings
from beautyscope.jsonscan import extract_reviews, normalize_date
from beautyscope.models import Review
from beautyscope.sites.oliveyoung import OliveYoung
from beautyscope.store import Store


class FakeResp:
    def __init__(self, status=200, text="", url="https://x/", headers=None):
        self.status_code, self.text, self.url, self.headers = status, text, url, headers or {}


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self.responses.pop(0)


FAST = dict(min_interval=0, jitter=0, backoff_base=0.01)

# 테스트 중 차단 화면 저장 파일이 작업 폴더에 생기지 않게
import os as _os
_os.environ["BEAUTYSCOPE_DATA"] = tempfile.mkdtemp()


def tmp_store():
    d = tempfile.mkdtemp()
    return Store(Path(d) / "t.db")


class FetcherTests(unittest.TestCase):
    def test_ok_and_count(self):
        st = tmp_store()
        f = Fetcher("s", st, FetchSettings(**FAST), session=FakeSession([FakeResp(200, "<html>ok</html>")]))
        r = f.get("https://x/")
        self.assertEqual(r.status, 200)
        self.assertEqual(st.requests_today("s"), 1)

    def test_daily_cap(self):
        st = tmp_store()
        f = Fetcher("s", st, FetchSettings(daily_cap=2, **FAST),
                    session=FakeSession([FakeResp(200, "a"), FakeResp(200, "b"), FakeResp(200, "c")]))
        f.get("https://x/"); f.get("https://x/")
        with self.assertRaises(DailyCapReached):
            f.get("https://x/")

    def test_429_backoff_then_success(self):
        st = tmp_store()
        sess = FakeSession([FakeResp(429, "slow down"), FakeResp(200, "fine")])
        f = Fetcher("s", st, FetchSettings(**FAST), session=sess)
        self.assertEqual(f.get("https://x/").text, "fine")
        self.assertEqual(len(sess.calls), 2)

    def test_429_gives_up(self):
        st = tmp_store()
        f = Fetcher("s", st, FetchSettings(max_retries=1, **FAST),
                    session=FakeSession([FakeResp(429, "x"), FakeResp(429, "x")]))
        with self.assertRaises(RateLimitedError):
            f.get("https://x/")

    def test_challenge_sets_cooldown_and_blocks_next(self):
        st = tmp_store()
        page = "<html><title>Just a moment...</title><div id='cf-challenge'></div></html>"
        sess = FakeSession([FakeResp(403, page), FakeResp(200, "never")])
        f = Fetcher("s", st, FetchSettings(**FAST), session=sess)
        with self.assertRaises(BlockedError):
            f.get("https://x/")
        self.assertIsNotNone(st.cooldown("s"))
        with self.assertRaises(BlockedError):   # 쉬는 중이라 요청 자체를 보내지 않음
            f.get("https://x/")
        self.assertEqual(len(sess.calls), 1)

    def test_weak_marker_on_big_page_is_not_block(self):
        big = "<html>" + ("상품 " * 10000) + "<div class='g-recaptcha'></div></html>"
        self.assertIsNone(looks_like_challenge(200, big))
        self.assertIsNotNone(looks_like_challenge(200, "<html><div class='g-recaptcha'></div></html>"))


    def test_cloudflare_header_blocks_even_with_200(self):
        st = tmp_store()
        sess = FakeSession([FakeResp(200, "<html>tiny</html>", headers={"CF-Mitigated": "challenge"})])
        f = Fetcher("s", st, FetchSettings(**FAST), session=sess)
        with self.assertRaises(BlockedError):
            f.get("https://x/")

    def test_oliveyoung_wait_page_title(self):
        # 2026-12-12 클라우드 서버에서 실제로 받은 확인 화면의 제목과 스크립트 표시
        page = ("<html><head><title>잠시만 기다려 주세요 - 올리브영</title></head><body>" + "x" * 40000
                + "<script>window._cf_chl_opt={}</script></body></html>")
        self.assertIsNotNone(looks_like_challenge(200, page))
        self.assertIsNotNone(looks_like_challenge(200, page.replace("잠시만 기다려 주세요", "올리브영")))

    def test_cloudflare_beacon_on_normal_page_is_not_block(self):
        # 정상 페이지에 Cloudflare 가 끼워 넣는 감시 스크립트 (브라우저 화면에서 보임)
        normal = ("<html><head><title>선크림 검색 | 올리브영</title>"
                  "<script src='/cdn-cgi/challenge-platform/scripts/jsd/main.js'></script>"
                  "<script src='/cdn-cgi/challenge-platform/h/b/scripts/jsd/abc/main.js'></script></head><body>"
                  + "상품 " * 8000 + "</body></html>")
        self.assertIsNone(looks_like_challenge(200, normal))
        real = ("<html><head><title>잠시만 기다려 주세요 - 올리브영</title></head><body><script>"
                "window._cf_chl_opt={};</script><script src='/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1'>"
                "</script></body></html>")
        self.assertIsNotNone(looks_like_challenge(200, real.replace("잠시만 기다려 주세요", "올리브영")))

    def test_blocked_response_is_saved(self):
        d = tempfile.mkdtemp()
        with mock.patch.dict("os.environ", {"BEAUTYSCOPE_DATA": d}):
            st = tmp_store()
            f = Fetcher("s", st, FetchSettings(**FAST),
                        session=FakeSession([FakeResp(403, "<title>Just a moment...</title>")]))
            with self.assertRaises(BlockedError) as cm:
                f.get("https://x/")
        saved = list((Path(d) / "blocked_pages").glob("*.html"))
        self.assertEqual(len(saved), 1)
        self.assertIn(str(saved[0]), str(cm.exception))

    def test_thin_page(self):
        from beautyscope.blocking import thin_page_reason
        self.assertIsNotNone(thin_page_reason(200, "<html>" + "a" * 2400 + "</html>"))
        self.assertIsNotNone(thin_page_reason(200, "<html><meta http-equiv='refresh' content='0;url=/x'>" + "a" * 20000))
        self.assertIsNone(thin_page_reason(200, "<html>" + "a" * 20000 + "</html>"))


class StoreTests(unittest.TestCase):
    def test_review_dedupe(self):
        st = tmp_store()
        rv = [Review(site="s", product_id="p", review_id="1", text="좋아요", date="2026-12-01"),
              Review(site="s", product_id="p", review_id="2", text="별로", date="2026-12-02")]
        self.assertEqual(st.add_reviews(rv), 2)
        self.assertEqual(st.add_reviews(rv), 0)
        self.assertEqual(st.latest_review_date("s", "p"), "2026-12-02")


class JsonScanTests(unittest.TestCase):
    def test_extract_nested(self):
        payload = {"status": "SUCCESS", "data": {"totalCount": 3, "list": [
            {"reviewId": 11, "content": "촉촉하고 좋아요 재구매 의사 있어요", "createdDateTime": "2026.12.12",
             "reviewScore": 5, "memberNickName": "abc", "goodsOptionName": "50ml", "recommendCount": 3,
             "profileDto": {"skinType": "건성", "skinTone": "쿨톤"}},
            {"reviewId": 12, "content": "향이 너무 강해서 아쉬웠어요", "createdDateTime": "2026.12.10",
             "reviewScore": 2},
        ]}}
        revs = extract_reviews("oliveyoung", "A1", payload)
        self.assertEqual(len(revs), 2)
        self.assertEqual(revs[0].date, "2026-12-12")
        self.assertEqual(revs[0].rating, 5)
        self.assertEqual(revs[1].review_id, "12")

    def test_dates(self):
        self.assertEqual(normalize_date("2026.12.01"), "2026-12-01")
        self.assertEqual(normalize_date(1765497600000)[:4], "2025")


SEARCH_HTML = """
<ul class="cate_prd_list">
 <li><div class="prd_info">
   <a href="https://www.oliveyoung.co.kr/store/goods/getGoodsDetail.do?goodsNo=A000000184228&dispCatNo=1"
      class="prd_thumb" data-ref-goodsno="A000000184228"><img src="https://img/1.jpg"></a>
   <div class="prd_name"><a href="#"><span class="tx_brand">라운드랩</span><p class="tx_name">자작나무 수분 선크림 50ml</p></a></div>
   <p class="prd_price"><span class="tx_org"><span class="tx_num">25,000</span>원</span>
      <span class="tx_cur"><span class="tx_num">17,900</span>원</span></p>
 </div></li>
 <li><div class="prd_info">
   <a href="/store/goods/getGoodsDetail.do?goodsNo=A000000999999"><img src="https://img/2.jpg"></a>
   <span class="tx_brand">아누아</span><p class="tx_name">어성초 선크림</p>
   <span class="tx_cur"><span class="tx_num">19,000</span>원</span>
 </div></li>
</ul>"""

DETAIL_RENDERED = """<html><head><title>바이오힐 보 프로바이오덤 크림 | 올리브영</title></head><body><main>
<nav><a href="/store/display/getMCategoryList.do?dispCatNo=100">스킨케어</a><a href="?dispCatNo=101">크림</a></nav>
<div><h3>[NEW] 바이오힐 보 프로바이오덤 크림 50ml</h3><div><span>33,000원</span><strong>25,400 원</strong></div></div>
<div>평점 4.9 리뷰 51,037건</div></main></body></html>"""


NEXT_DATA_LIST = """<html><body><div id="__next"></div>
<script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"result":{"goodsList":[
 {"goodsNo":"A000000184228","goodsName":"자작나무 수분 선크림","brandName":"라운드랩","finalPrice":17900,"normalPrice":25000},
 {"goodsNo":"A000000999999","goodsName":"어성초 선크림","brandName":"아누아","finalPrice":19000}
]}}}}</script></body></html>"""

ESCAPED_LIST = r"""<html><script>self.__next_f.push([1,"{\"goodsNo\":\"A000000111111\",\"goodsName\":\"수분 크림\",\"brandName\":\"브랜드A\",\"salePrice\":12000}"])</script></html>"""

DATA_ATTR_LIST = """<ul><li class="item" data-goodsno="A000000222222"><span class="tx_brand">브랜드B</span>
<p class="tx_name">진정 토너</p><span class="tx_cur"><span class="tx_num">15,000</span>원</span></li></ul>"""



# 2026-12-12 맥에서 받은 실제 페이지 구조를 줄여서 옮긴 것
SEARCH_SHELL = """<html><head><title>선크림 검색 | 올리브영</title>
<script src="https://static.oliveyoung.co.kr/pc-static-root/js/netfunnel/netfunnel.js"></script></head><body>
<form name="search" id="search" action="/store/search/getSearchMain.do"><input type="hidden" name="query" value="선크림"/></form>
<!-- 컬럼형 리스트 -->
<div id="ajaxList">
	</div>
<script>var data = {goodsNo : $(this).attr("data-ref-goodsNo")};</script>
""" + ("<!-- filler -->" * 2000) + "</body></html>"

DETAIL_NEW = r"""<html><head><title>달바 퍼플 톤업 선크림 | 올리브영</title>
<meta property="og:image" content="https://image.oliveyoung.co.kr/x.png"/></head><body>
<div class="GoodsDetailInfo_title-area__unu7g" data-qa-name="text-product-title"><h3 class="GoodsDetailInfo_title__Vl_IP">달바 퍼플 톤업 선크림 50ml+50ml</h3></div>
<div class="GoodsDetailInfo_price-area__RE0Gc"><s data-qa-name="text-product-original-price"><span>51,000</span><span>원</span></s>
<em><span>33</span><span>%</span></em><button><span data-qa-name="text-product-discount-price"><span>33,900</span><span>원 </span></span></button>
<p class="GoodsDetailInfo_price-day__XCEBl">(<!-- -->10<!-- -->ml<!-- -->당 <span>3,390</span><span>원</span>)</p></div>
<script>self.__next_f.push([1,"{\"goodsNumber\":\"A000001004727\",\"goodsName\":\"달바 퍼플 톤업 선크림 50ml+50ml\",\"standardCategory\":{\"upperCategoryName\":\"기초화장품\",\"middleCategoryName\":\"선케어\",\"lowerCategoryName\":\"선블록\"},\"onlineBrandName\":\"달바\",\"salePrice\":51000,\"finalPrice\":33900,\"unitInfo\":{\"price\":3390,\"priceUnit\":\"10\"}}"])</script>
</body></html>"""

QUEUE_MAIN = ("<html><head><title>올리브영</title><script src='/js/netfunnel/netfunnel.js'></script>"
              "<script>NetFunnel_Action({}, function(){ location.replace('main/main.do?oy=0'); });</script>"
              + "a" * 1800 + "</head></html>")

class OliveYoungParseTests(unittest.TestCase):
    def test_new_detail_page_prices(self):
        oy = OliveYoung(Fetcher("oliveyoung", tmp_store(), FetchSettings(**FAST), session=FakeSession([])), tmp_store())
        p = oy.parse_product("A000001004727", DETAIL_NEW)
        self.assertEqual((p.price, p.list_price), (33900, 51000))   # 10ml당 3,390원 을 가격으로 잡지 않음
        self.assertEqual(p.brand, "달바")
        self.assertEqual(p.category, "기초화장품 > 선케어 > 선블록")
        self.assertTrue(p.name.startswith("달바 퍼플"))
        # 화면 표시(data-qa-name)가 없어도 심어 둔 데이터로 같은 값
        import re as _re
        bare = _re.sub(r'data-qa-name="[^"]+"', "", DETAIL_NEW)
        q = oy.parse_product("A000001004727", bare)
        self.assertEqual((q.price, q.list_price, q.brand), (33900, 51000, "달바"))

    def test_search_results_load_later(self):
        st = tmp_store()
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=FakeSession([FakeResp(200, SEARCH_SHELL)])),
                        st, {"search_api": False}, allow_browser=False)
        self.assertEqual(oy.search("선크림"), [])
        self.assertIn("discover --search", oy.notice)

    def test_search_api_html_fragment_and_json(self):
        st = tmp_store()
        api = {"url": "https://www.oliveyoung.co.kr/store/search/list.do", "method": "POST",
               "data": {"query": "{query}", "startCount": "{start}", "listnum": "{size}"}, "page_size": 2, "max_pages": 3}
        json_page = json.dumps({"html": SEARCH_HTML.replace("A000000184228", "A000000333333").replace("A000000999999", "A000000444444")})
        sess = FakeSession([FakeResp(200, SEARCH_HTML), FakeResp(200, json_page), FakeResp(200, "<div></div>")])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, {"search_api": api})
        items = oy.search("선크림", limit=10)
        self.assertEqual([i.product_id for i in items], ["A000000184228", "A000000999999", "A000000333333", "A000000444444"])
        self.assertEqual(sess.calls[1][2]["data"], {"query": "선크림", "startCount": "2", "listnum": "2"})

    def test_default_search_api_is_the_list_request(self):
        # 2026-12-13 사용자가 크롬 개발자 도구에서 확인한 NewMainSearchApi.do (POST, 폼 값)
        st = tmp_store()
        body = json.dumps({"data": {"goodsList": [
            {"goodsNo": "A000000184228", "goodsNm": "라운드랩 선크림", "brandNm": "라운드랩", "finalPrice": 17900, "normPrc": 25000},
            {"goodsNo": "A000000999999", "goodsNm": "토리든 선세럼", "brandNm": "토리든", "finalPrice": 15000}]}})
        sess = FakeSession([FakeResp(200, body)])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        items = oy.search("선크림", limit=10)
        self.assertEqual([(i.product_id, i.brand, i.price, i.list_price) for i in items],
                         [("A000000184228", "라운드랩", 17900, 25000), ("A000000999999", "토리든", 15000, None)])
        method, url, kw = sess.calls[0]
        self.assertEqual((method, url), ("POST", "https://www.oliveyoung.co.kr/store/search/NewMainSearchApi.do"))
        self.assertEqual((kw["data"]["query"], kw["data"]["startCount"], kw["data"]["listnum"]), ("선크림", "0", "24"))
        self.assertEqual(kw["headers"]["X-Requested-With"], "XMLHttpRequest")
        self.assertEqual(len(sess.calls), 1)   # 24개보다 적게 왔으면 다음 페이지를 묻지 않음

    def test_real_search_api_response_shape(self):
        # 2026-12-13 맥에서 받은 NewMainSearchApi.do 실제 응답 (상품 3개로 줄임): Data[].Result[] 안에 대문자 이름
        st = tmp_store()
        body = (Path(__file__).parent / "oy_search_api_sample.json").read_text(encoding="utf-8")
        sess = FakeSession([FakeResp(200, body)])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        items = oy.search("선크림", limit=5)
        self.assertEqual([i.product_id for i in items], ["A000000202359", "A000001005206", "A000001004727"])
        dalba = items[2]
        self.assertEqual((dalba.brand, dalba.price, dalba.list_price), ("달바", 33900, 51000))   # 상세 화면과 같은 값
        self.assertEqual((dalba.rating, dalba.review_count), (4.9, 16119))                      # 10점 만점 9.8 → 4.9
        self.assertTrue(dalba.image_url.endswith("/thumbnails/10/0000/0100/A00000100472712ko.png?l=ko"))
        self.assertEqual(dalba.extra["standard_category"], "기초화장품 > 선케어 > 선블록")
        self.assertTrue(dalba.name.startswith("[26년 어워즈"))

    def test_default_review_api_is_the_cursor_request(self):
        # 2026-12-13 확인된 커서 API: page 0 부터 size=50 으로 요청하고, 다음 묶음은 cursorId/cursorScore/cursorCount
        st = tmp_store()
        def page(ids):
            return json.dumps({"data": {"list": [{"reviewId": i, "content": f"리뷰 내용입니다 번호 {i} 좋아요",
                                                   "createdDateTime": "2026-12-10", "reviewScore": 5} for i in ids]}})
        sess = FakeSession([FakeResp(200, page(range(50))), FakeResp(200, page(range(50, 53)))])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        revs = oy.reviews("A000001004727", max_reviews=80)
        self.assertEqual(len(revs), 53)
        self.assertEqual(len(sess.calls), 2)   # 두 번째 페이지가 요청 개수(30)보다 적어서 멈춤
        method, url, kw = sess.calls[0]
        self.assertEqual((method, url), ("POST", "https://m.oliveyoung.co.kr/review/api/v2/reviews/cursor"))
        self.assertEqual(kw["json"], {"goodsNumber": "A000001004727", "page": 0, "size": 50,
                                      "sortType": "DATETIME_DESC", "reviewType": "ALL"})
        # 두 번째부터는 page 대신 직전 묶음 마지막 리뷰 번호를 cursorId 로, 남은 개수(30)만큼 요청
        self.assertEqual(sess.calls[1][2]["json"], {"goodsNumber": "A000001004727", "size": 30, "sortType": "DATETIME_DESC",
                                                    "reviewType": "ALL", "cursorId": 49, "cursorScore": None, "cursorCount": None})
        self.assertEqual(kw["headers"]["Referer"], "https://www.oliveyoung.co.kr/")

    def test_review_cursor_from_response(self):
        st = tmp_store()
        def page(ids, nxt, score=None):
            return json.dumps({"data": {"list": [{"reviewId": i, "content": f"리뷰 내용입니다 번호 {i} 좋아요",
                                                   "createdDateTime": "2026-12-10", "reviewScore": 5} for i in ids],
                                        "nextCursorId": nxt, "nextCursorScore": score}})
        sess = FakeSession([FakeResp(200, page(range(100, 150), 72507464, 8910.0)),
                            FakeResp(200, page(range(150, 200), 72507183, 6200.0)),
                            FakeResp(200, page(range(200, 205), None, None))])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        self.assertEqual(len(oy.reviews("A000001004727", max_reviews=120, sort="useful")), 105)
        self.assertEqual([c[2]["json"].get("cursorId") for c in sess.calls], [None, 72507464, 72507183])
        self.assertEqual([c[2]["json"].get("cursorScore") for c in sess.calls], [None, 8910.0, 6200.0])
        self.assertEqual([c[2]["json"].get("sortType") for c in sess.calls], ["USEFUL_SCORE_DESC"] * 3)

    def test_review_stop_reason(self):
        # 300개를 달라고 했는데 사이트가 다음 묶음 대신 같은 리뷰를 다시 보내면 멈추고, 이유를 남긴다
        st = tmp_store()
        def page(ids):
            return json.dumps({"data": {"list": [{"reviewId": i, "content": f"리뷰 내용입니다 번호 {i} 좋아요",
                                                   "createdDateTime": "2026-12-10", "reviewScore": 5} for i in ids]}})
        sess = FakeSession([FakeResp(200, page(range(900, 850, -1))), FakeResp(200, page(range(850, 800, -1))),
                            FakeResp(200, page(range(900, 850, -1)))])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        self.assertEqual(len(oy.reviews("A000001004727", max_reviews=300)), 100)
        self.assertIn("같은 리뷰를 다시", oy.last_review_stop)
        sess = FakeSession([FakeResp(200, page(range(900, 885, -1)))])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        self.assertEqual(len(oy.reviews("A000001004727", max_reviews=15)), 15)
        self.assertIn("최대 15개", oy.last_review_stop)
        # 비로그인 한도(loginRequired: true)가 내려오면 그 이유를 남긴다
        login_req = json.dumps({"status": "SUCCESS", "code": 200, "data": {"goodsReviewList": [], "hasNext": False, "loginRequired": True}})
        sess = FakeSession([FakeResp(200, page(range(900, 850, -1))), FakeResp(200, login_req)])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        self.assertEqual(len(oy.reviews("A000001004727", max_reviews=300)), 50)
        self.assertIn("비로그인 한도", oy.last_review_stop)

    def test_balanced_review_collection_plan_and_dedup(self):
        # 균형 수집(기본 250개): 유용한순 100(50x2) + 낮은 평점순 100(50x2) + 최신순 50(50x1) = 5회 호출
        st = tmp_store()
        def page(ids, score=None):
            return json.dumps({"data": {
                "list": [{"reviewId": i, "content": f"리뷰 내용입니다 번호 {i} 좋아요",
                          "createdDateTime": "2026-12-10", "reviewScore": 5} for i in ids],
                "nextCursorId": ids[-1] if ids else None, "nextCursorScore": score, "hasNext": True,
            }})
        sess = FakeSession([
            FakeResp(200, page(list(range(1000, 1050)), 900.0)),   # useful p1 (50)
            FakeResp(200, page(list(range(1050, 1100)), 800.0)),   # useful p2 (50)
            FakeResp(200, page(list(range(2000, 2050)), 1.0)),     # low p1 (50)
            FakeResp(200, page(list(range(2050, 2100)), 2.0)),     # low p2 (50)
            # latest p1 (50): 앞의 5개는 useful 과 중복
            FakeResp(200, page(list(range(1000, 1005)) + list(range(3000, 3045)))),
        ])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        revs = oy.reviews("A000001004727", max_reviews=250, sort="balanced")
        self.assertEqual(len(revs), 245)  # 중복 5개 제외
        self.assertEqual(len(sess.calls), 5)
        self.assertEqual([c[2]["json"]["sortType"] for c in sess.calls],
                         ["USEFUL_SCORE_DESC", "USEFUL_SCORE_DESC", "RATING_ASC", "RATING_ASC", "DATETIME_DESC"])
        self.assertEqual([c[2]["json"]["size"] for c in sess.calls], [50, 50, 50, 50, 50])
        self.assertEqual(sess.calls[1][2]["json"]["cursorScore"], 900.0)
        self.assertEqual(sess.calls[3][2]["json"]["cursorScore"], 1.0)
        self.assertIn("유용한순 100", oy.last_review_stop)
        self.assertIn("낮은 평점순 100", oy.last_review_stop)
        self.assertIn("최신순 45", oy.last_review_stop)

    def test_rerun_stops_at_saved_reviews(self):
        # 다시 돌리면 이미 저장된 리뷰에 닿는 순간 멈춘다. 그 위에 새로 달린 것만 가져온다
        st = tmp_store()
        def page(ids):
            return json.dumps({"data": {"list": [{"reviewId": i, "content": f"리뷰 내용입니다 번호 {i} 좋아요",
                                                   "createdDateTime": "2026-12-13", "reviewScore": 5} for i in ids]}})
        # 최신순: 새 리뷰 3개(503-501) 다음에 이미 저장된 500 부터
        sess = FakeSession([FakeResp(200, page([503, 502, 501, 500, 499, 498, 497, 496, 495, 494])),
                            FakeResp(200, page(range(493, 483, -1)))])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        known = {str(i) for i in range(460, 501)}
        revs = oy.reviews("A000001004727", since="2026-12-13", max_reviews=40, known_ids=known)
        self.assertEqual([r.review_id for r in revs], ["503", "502", "501"])
        self.assertEqual(len(sess.calls), 1)   # 저장된 리뷰에 닿아서 다음 묶음은 부르지 않음

    def test_same_day_reviews_newest_first(self):
        from beautyscope.models import Review
        st = tmp_store()
        st.add_reviews([Review("oliveyoung", "A000001004727", str(i), f"리뷰 {i}", "2026-12-13", 5.0) for i in (72507183, 72507464, 72507001)]
                       + [Review("oliveyoung", "A000001004727", "72506000", "어제 리뷰", "2026-12-12", 4.0)])
        self.assertEqual([r["review_id"] for r in st.reviews("oliveyoung", "A000001004727")],
                         ["72507464", "72507183", "72507001", "72506000"])

    def test_review_api_unreadable_response_is_saved(self):
        st = tmp_store()
        sess = FakeSession([FakeResp(200, '{"모르는": "리뷰 모양"}')])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        self.assertEqual(oy.reviews("A000001004727"), [])
        saved = sorted((Path(_os.environ["BEAUTYSCOPE_DATA"]) / "debug").glob("*_oliveyoung_review_api.txt"))
        self.assertTrue(saved and "리뷰 모양" in saved[-1].read_text(encoding="utf-8"))

    def test_search_api_unreadable_response_is_saved(self):
        st = tmp_store()
        sess = FakeSession([FakeResp(200, '{"result": "모르는 모양"}')])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        self.assertEqual(oy.search("선크림"), [])
        saved = sorted((Path(_os.environ["BEAUTYSCOPE_DATA"]) / "debug").glob("*_oliveyoung_search_api.txt"))
        self.assertTrue(saved and "모르는 모양" in saved[-1].read_text(encoding="utf-8"))

    def test_list_from_embedded_json(self):
        oy = OliveYoung(Fetcher("oliveyoung", tmp_store(), FetchSettings(**FAST), session=FakeSession([])), tmp_store())
        items = oy.parse_cards(NEXT_DATA_LIST)
        self.assertEqual([i.product_id for i in items], ["A000000184228", "A000000999999"])
        self.assertEqual((items[0].brand, items[0].price, items[0].list_price), ("라운드랩", 17900, 25000))
        items = oy.parse_cards(ESCAPED_LIST)
        self.assertEqual((items[0].product_id, items[0].name, items[0].price), ("A000000111111", "수분 크림", 12000))
        items = oy.parse_cards(DATA_ATTR_LIST)
        self.assertEqual((items[0].product_id, items[0].name, items[0].price), ("A000000222222", "진정 토너", 15000))

    def setUp(self):
        st = tmp_store()
        self.oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=FakeSession([])), st)

    def test_parse_id(self):
        self.assertEqual(self.oy.parse_id("https://www.oliveyoung.co.kr/store/goods/getGoodsDetail.do?goodsNo=A000001004778&t=1"), "A000001004778")
        self.assertEqual(self.oy.parse_id("A000001004778"), "A000001004778")

    def test_cards(self):
        items = self.oy.parse_cards(SEARCH_HTML)
        self.assertEqual([p.product_id for p in items], ["A000000184228", "A000000999999"])
        self.assertEqual(items[0].brand, "라운드랩")
        self.assertEqual(items[0].price, 17900)
        self.assertEqual(items[0].list_price, 25000)
        self.assertEqual(items[1].price, 19000)

    def test_detail_rendered(self):
        p = self.oy.parse_product("A000001004778", DETAIL_RENDERED)
        self.assertIn("프로바이오덤", p.name)
        self.assertEqual(p.price, 25400)
        self.assertEqual(p.list_price, 33000)
        self.assertEqual(p.rating, 4.9)
        self.assertEqual(p.review_count, 51037)

    def test_detail_jsonld(self):
        html = '<script type="application/ld+json">' + json.dumps({"@type": "Product", "name": "테스트 크림",
               "brand": {"name": "브랜드"}, "offers": {"price": "12000"},
               "aggregateRating": {"ratingValue": "4.7", "reviewCount": "120"}}) + "</script>"
        p = self.oy.parse_product("A1", html)
        self.assertEqual((p.name, p.brand, p.price, p.rating, p.review_count), ("테스트 크림", "브랜드", 12000, 4.7, 120))

    def test_reviews_via_config_api(self):
        st = tmp_store()
        pages = [
            json.dumps({"data": {"list": [{"reviewId": i, "content": f"리뷰 내용입니다 번호 {i} 좋아요",
                                            "createdDateTime": f"2026.12.{12 - i:02d}", "reviewScore": 5}
                                           for i in range(0, 3)]}}),
            json.dumps({"data": {"list": [{"reviewId": i, "content": f"리뷰 내용입니다 번호 {i} 좋아요",
                                            "createdDateTime": f"2026.12.{12 - i:02d}", "reviewScore": 4}
                                           for i in range(3, 6)]}}),
        ]
        sess = FakeSession([FakeResp(200, t) for t in pages])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st,
                        {"review_api": {"url": "https://api/review/{goods_no}", "params": {"page": "{page}", "size": "{size}"},
                                        "page_size": 3}})
        revs = oy.reviews("A000000000001", since="2026-12-08")
        self.assertEqual([r.date for r in revs], ["2026-12-12", "2026-12-11", "2026-12-10", "2026-12-09", "2026-12-08"])
        self.assertEqual(sess.calls[1][2]["params"], {"page": "2", "size": "3"})



# ── 상세 설명 이미지 · 상품정보 고시(전성분) ─────────────────────
DETAIL_WITH_OPTIONS = DETAIL_NEW.replace(
    r'\"unitInfo\":{\"price\":3390,\"priceUnit\":\"10\"}}',
    r'\"unitInfo\":{\"price\":3390,\"priceUnit\":\"10\"},\"liquorFlag\":false,\"options\":[{\"goodsNumber\":\"A000001004727\",\"optionNumber\":\"001\",\"standardCode\":\"8800368604184\",\"optionName\":\"\",\"sortSeq\":1}]}')

DESC_IMAGE = {"data": {"descriptionTypeCode": "20", "descriptionContents": "", "goodsDetailImages": [
    {"path": "10/0000/0020/A00000020/B.jpg", "use_yn": "Y", "alt_text": "", "sort_seq": 2},
    {"path": "10/0000/0020/A00000020/A.jpg", "use_yn": "Y", "alt_text": "", "sort_seq": 1},
    {"path": "10/0000/0020/A00000020/hidden.jpg", "use_yn": "N", "alt_text": "", "sort_seq": 3},
]}}
DESC_HTML = {"data": {"descriptionTypeCode": "10", "goodsDetailImages": [], "descriptionContents":
    '<div><p>촉촉한 <b>선크림</b></p><img src="//image.oliveyoung.co.kr/uploads/images/editor/QuickUpload/a1.jpg">'
    '<img class="s-lazy" data-src="https://image.oliveyoung.co.kr/uploads/images/editor/QuickUpload/a2.jpg" src="/blank.gif">'
    '<img src="https://image.oliveyoung.co.kr/uploads/images/thumbnails/t.jpg"></div>'}}
ARTICLE = {"data": {"articleInfoList": [{"title": "화장품", "items": [
    {"title": "내용물의 용량 또는 중량", "content": "50ml+50ml"},
    {"title": "사용방법", "content": "적당량을 덜어<br>골고루 펴 바릅니다"},
    {"title": "화장품법에 따라 기재해야 하는 모든 성분",
     "content": "정제수, 부틸렌글라이콜, 1,2-헥산다이올, 나이아신아마이드(2%), 향료(리날룰, 리모넨)"},
]}], "certifications": []}}
ARTICLE_SET = {"data": {"articleInfoList": [
    {"title": "본품", "items": [{"title": "화장품법에 따라 기재해야 하는 모든 성분", "content": "정제수, 글리세린"}]},
    {"title": "증정품", "items": [{"title": "화장품법에 따라 기재해야 하는 모든 성분", "content": "정제수, 알로에베라잎즙"}]},
]}}


class DetailTests(unittest.TestCase):
    def test_description_image_type(self):
        from beautyscope.sites.oliveyoung import DETAIL_IMAGE_BASE, description_images
        kind, urls, _ = description_images(DESC_IMAGE)
        self.assertEqual(kind, "image")
        self.assertEqual(urls, [DETAIL_IMAGE_BASE + "10/0000/0020/A00000020/A.jpg",
                                DETAIL_IMAGE_BASE + "10/0000/0020/A00000020/B.jpg"])   # 화면 순서, 숨긴 이미지 제외

    def test_description_html_type(self):
        from beautyscope.sites.oliveyoung import description_images
        kind, urls, text = description_images(DESC_HTML)
        self.assertEqual(kind, "html")
        self.assertEqual(urls, ["https://image.oliveyoung.co.kr/uploads/images/editor/QuickUpload/a1.jpg",
                                "https://image.oliveyoung.co.kr/uploads/images/editor/QuickUpload/a2.jpg"])
        self.assertIn("촉촉한 선크림", text)

    def test_article_notice_and_ingredients(self):
        from beautyscope.sites.oliveyoung import article_notice, notice_ingredients
        n = article_notice(ARTICLE)
        self.assertEqual(n[0]["items"]["사용방법"], "적당량을 덜어\n골고루 펴 바릅니다")
        self.assertTrue(notice_ingredients(n).startswith("정제수, 부틸렌글라이콜"))
        both = notice_ingredients(article_notice(ARTICLE_SET))
        self.assertEqual(both, "[본품]\n정제수, 글리세린\n\n[증정품]\n정제수, 알로에베라잎즙")

    def test_split_ingredients(self):
        from beautyscope.analyze import split_ingredients
        rows = split_ingredients("정제수, 부틸렌글라이콜, 1,2-헥산다이올, 나이아신아마이드(2%), 향료(리날룰, 리모넨)")
        self.assertEqual([r["ingredient"] for r in rows],
                         ["정제수", "부틸렌글라이콜", "1,2-헥산다이올", "나이아신아마이드(2%)", "향료(리날룰, 리모넨)"])
        rows = split_ingredients("[본품]\n정제수, 글리세린\n\n[증정품]\n정제수, 알로에베라잎즙")
        self.assertEqual([(r["section"], r["order"], r["ingredient"]) for r in rows],
                         [("본품", 1, "정제수"), ("본품", 2, "글리세린"), ("증정품", 1, "정제수"), ("증정품", 2, "알로에베라잎즙")])

    def test_product_fills_images_and_notice(self):
        from beautyscope.sites.oliveyoung import page_options
        self.assertEqual(page_options(DETAIL_WITH_OPTIONS, "A000001004727"),
                         ([{"standardCode": "8800368604184", "optionName": ""}], False))
        st = tmp_store()
        sess = FakeSession([FakeResp(200, DETAIL_WITH_OPTIONS), FakeResp(200, json.dumps(DESC_IMAGE)),
                            FakeResp(200, json.dumps(ARTICLE))])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        p = oy.product("A000001004727")
        self.assertEqual(len(p.detail_images), 2)
        self.assertIn("나이아신아마이드(2%)", p.ingredients)
        m, url, kw = sess.calls[1]
        self.assertEqual((m, url, kw["params"]), ("GET", "https://www.oliveyoung.co.kr/goods/api/v1/description",
                                                  {"goodsNumber": "A000001004727"}))
        m, url, kw = sess.calls[2]
        self.assertEqual((m, url), ("POST", "https://www.oliveyoung.co.kr/goods/api/v1/article"))
        self.assertEqual(kw["json"], {"goodsNumber": "A000001004727", "liquorFlag": False,
                                      "goodsOptionInfoList": [{"standardCode": "8800368604184", "optionName": ""}]})
        # 저장 후 검색 목록에서 같은 상품을 다시 저장해도 상세 정보는 남는다
        st.upsert_product(p)
        from beautyscope.models import Product
        st.upsert_product(Product(site="oliveyoung", product_id="A000001004727", url="u", name="검색 이름", price=30000))
        row = st.get_product("oliveyoung", "A000001004727")
        self.assertEqual((row["name"], len(row["detail_images"]), row["notice"][0]["title"]), ("검색 이름", 2, "화장품"))
        self.assertIn("1,2-헥산다이올", row["ingredients"])

    def test_basic_product_is_one_request(self):
        st = tmp_store()
        sess = FakeSession([FakeResp(200, DETAIL_WITH_OPTIONS)])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        p = oy.product("A000001004727", details=False)
        self.assertEqual((len(sess.calls), p.detail_images), (1, []))

    def test_description_falls_back_to_mobile_host_and_saves_bad_response(self):
        st = tmp_store()
        sess = FakeSession([FakeResp(200, DETAIL_WITH_OPTIONS), FakeResp(404, "<html>not found</html>"),
                            FakeResp(200, json.dumps(DESC_IMAGE)), FakeResp(200, "<html>oops</html>"),
                            FakeResp(200, "still not json")])
        oy = OliveYoung(Fetcher("oliveyoung", st, FetchSettings(**FAST), session=sess), st, allow_browser=False)
        p = oy.product("A000001004727")
        self.assertEqual(sess.calls[2][1], "https://m.oliveyoung.co.kr/goods/api/v1/description")
        self.assertEqual(len(p.detail_images), 2)
        self.assertEqual(p.notice, [])
        saved = list((Path(_os.environ["BEAUTYSCOPE_DATA"]) / "debug").glob("*article_api*"))
        self.assertTrue(saved)

    def test_old_db_gets_new_columns(self):
        import sqlite3
        d = tempfile.mkdtemp()
        db = sqlite3.connect(f"{d}/old.db")
        db.execute("CREATE TABLE products (site TEXT NOT NULL, product_id TEXT NOT NULL, url TEXT, name TEXT, brand TEXT, "
                   "price INTEGER, list_price INTEGER, currency TEXT, rating REAL, review_count INTEGER, image_url TEXT, "
                   "category TEXT, ingredients TEXT, extra TEXT, updated_at TEXT, PRIMARY KEY (site, product_id))")
        db.commit(); db.close()
        st = Store(f"{d}/old.db")
        from beautyscope.models import Product
        st.upsert_product(Product(site="s", product_id="1", url="u", detail_images=["a"], notice=[{"title": "t", "items": {}}]))
        self.assertEqual(st.get_product("s", "1")["detail_images"], ["a"])

    def test_export_writes_product_and_ingredients(self):
        from beautyscope import analyze
        from beautyscope.models import Product
        st = tmp_store()
        st.upsert_product(Product(site="oliveyoung", product_id="A1", url="u", name="크림",
                                  ingredients="정제수, 글리세린, 1,2-헥산다이올"))
        files = analyze.export(st, "oliveyoung", "A1", tempfile.mkdtemp())
        ing = [f for f in files if f.endswith("_ingredients.csv")][0]
        lines = Path(ing).read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(lines, ["section,order,ingredient", ",1,정제수", ",2,글리세린", ",3,\"1,2-헥산다이올\""])
        self.assertTrue(any(f.endswith("_product.json") for f in files))


class ImageTests(unittest.TestCase):
    def _png(self, w, h, color):
        from io import BytesIO
        from PIL import Image
        b = BytesIO()
        Image.new("RGB", (w, h), color).save(b, "PNG")
        return b.getvalue()

    def test_plan_parts(self):
        from beautyscope.images import plan_parts
        # 조각 경계에서 나눔
        self.assertEqual(plan_parts([3000, 3000], 5000), [[(0, 0, 3000)], [(1, 0, 3000)]])
        self.assertEqual(plan_parts([2000, 2000, 2000], 5000), [[(0, 0, 2000), (1, 0, 2000)], [(2, 0, 2000)]])
        # 한 조각이 최대 높이보다 길면 잘라서 나눔
        self.assertEqual(plan_parts([12000], 5000), [[(0, 0, 5000)], [(0, 5000, 10000)], [(0, 10000, 12000)]])

    def test_download_and_merge(self):
        from PIL import Image
        from beautyscope import images

        class BinResp(FakeResp):
            def __init__(self, content, ctype="image/png", status=200):
                super().__init__(status, "", "https://img/", {"Content-Type": ctype})
                self.content = content

        st = tmp_store()
        sess = FakeSession([BinResp(self._png(800, 1200, "red")), BinResp(self._png(860, 1500, "blue")),
                            BinResp(b"", "text/html", 404)])
        f = Fetcher("oliveyoung_img", st, FetchSettings(**FAST), session=sess)
        root = Path(tempfile.mkdtemp())
        prod = {"product_id": "A1", "name": "크림", "detail_images": ["https://img/1.jpg", "https://img/2.jpg", "https://img/3.jpg"]}
        m = images.collect(f, "oliveyoung", prod, root, max_height=2000)
        self.assertEqual([r["status"] for r in m["pieces"]], ["ok", "ok", "HTTP 404"])
        self.assertEqual(m["merged"], ["A1_part1.jpg", "A1_part2.jpg"])
        a = Image.open(root / "oliveyoung" / "A1" / "A1_part1.jpg")
        b = Image.open(root / "oliveyoung" / "A1" / "A1_part2.jpg")
        self.assertEqual((a.size, b.size), ((800, 1200), (860, 1500)))
        self.assertTrue((root / "oliveyoung" / "A1" / "images.json").exists())
        # 다시 돌리면 받은 조각은 다시 받지 않는다 (실패한 3번만 다시 요청)
        sess.responses = [BinResp(self._png(860, 300, "green"))]
        m = images.collect(f, "oliveyoung", prod, root, max_height=65000)
        self.assertEqual([r["status"] for r in m["pieces"]], ["cached", "cached", "ok"])
        self.assertEqual(len(sess.calls), 4)
        one = Image.open(root / "oliveyoung" / "A1" / "A1_part1.jpg")
        self.assertEqual(one.size, (860, 3000))
        self.assertFalse((root / "oliveyoung" / "A1" / "A1_part2.jpg").exists())


class CliTests(unittest.TestCase):
    def test_probe_with_fake_site(self):
        from beautyscope import cli
        pages = [FakeResp(200, "<html>" + "main " * 5000 + "</html>"),
                 FakeResp(200, SEARCH_HTML),
                 FakeResp(200, SEARCH_HTML),
                 FakeResp(200, DETAIL_RENDERED)]
        sess = FakeSession(pages)
        d = tempfile.mkdtemp()
        real = cli.make_adapter
        with mock.patch.object(cli, "make_adapter", lambda a, s=None, session=None: real(a, FetchSettings(**FAST), sess)):
            code = cli.main(["--db", f"{d}/t.db", "--config", f"{d}/none.json", "probe", "--out", f"{d}/r.json"])
        rep = json.loads(Path(f"{d}/r.json").read_text())
        self.assertEqual(code, 0)
        self.assertEqual(rep["verdict"], "ok")
        self.assertEqual(rep["modes"]["chrome"]["steps"][3]["product"]["price"], 25400)

    def test_probe_marks_small_main_and_empty_search_as_suspect(self):
        # 2026-12-12 맥에서 받은 결과와 같은 모양: 메인 200 이지만 2.5KB, 검색 200 이지만 상품 0개
        from beautyscope import cli
        pages = [FakeResp(200, "<html><title>올리브영</title>" + "a" * 2400 + "</html>"),
                 FakeResp(200, SEARCH_HTML),
                 FakeResp(200, "<html><title>검색</title>" + "b" * 30000 + "</html>"),
                 FakeResp(200, DETAIL_RENDERED)]
        sess = FakeSession(pages)
        d = tempfile.mkdtemp()
        real = cli.make_adapter
        with mock.patch.object(cli, "make_adapter", lambda a, s=None, session=None: real(a, FetchSettings(**FAST), sess)):
            code = cli.main(["--db", f"{d}/t.db", "--config", f"{d}/none.json", "probe", "--out", f"{d}/r.json",
                             "--save-raw", "--raw-dir", f"{d}/raw"])
        rep = json.loads(Path(f"{d}/r.json").read_text())
        steps = {s["step"]: s for s in rep["modes"]["chrome"]["steps"]}
        self.assertEqual(code, 1)
        self.assertEqual(rep["verdict"], "suspect")
        self.assertEqual(steps["main"]["result"], "suspect")
        self.assertEqual(steps["ranking"]["products_parsed"], 2)
        self.assertEqual(steps["search"]["result"], "suspect")
        self.assertEqual(steps["product"]["result"], "ok")   # 랭킹 첫 상품으로 상세 확인
        self.assertTrue(Path(steps["search"]["raw_file"]).read_text().startswith("<html><title>검색"))

    def test_probe_queue_main_and_search_needing_setup(self):
        from beautyscope import cli
        pages = [FakeResp(200, QUEUE_MAIN), FakeResp(200, SEARCH_HTML), FakeResp(200, SEARCH_SHELL), FakeResp(200, DETAIL_NEW)]
        sess = FakeSession(pages)
        d = tempfile.mkdtemp()
        Path(f"{d}/none.json").write_text('{"oliveyoung": {"search_api": false}}')   # 검색 목록 주소를 끈 경우
        real = cli.make_adapter
        with mock.patch.object(cli, "make_adapter", lambda a, s=None, session=None: real(a, FetchSettings(**FAST), sess)):
            code = cli.main(["--db", f"{d}/t.db", "--config", f"{d}/none.json", "probe", "--out", f"{d}/r.json"])
        rep = json.loads(Path(f"{d}/r.json").read_text())
        steps = {s["step"]: s for s in rep["modes"]["chrome"]["steps"]}
        self.assertEqual(code, 0)
        self.assertIn("대기열", steps["main"]["note"])
        self.assertEqual(steps["search"]["result"], "setup")
        self.assertEqual(steps["ranking"]["products_parsed"], 2)
        self.assertEqual(steps["product"]["result"], "ok")

    def test_probe_compare_plain_blocked_keeps_chrome_verdict(self):
        # 2026-12-13 apsim-01: 크롬 흉내는 모두 ok, 비교용 평범한 접속만 403 확인 화면 → 최종 결과는 ok
        from beautyscope import cli
        pages = [FakeResp(200, "<html>" + "main " * 5000 + "</html>"), FakeResp(200, SEARCH_HTML),
                 FakeResp(200, SEARCH_HTML), FakeResp(200, DETAIL_RENDERED),
                 FakeResp(403, "<title>Just a moment...</title>")]
        sess = FakeSession(pages)
        d = tempfile.mkdtemp()
        real = cli.make_adapter
        with mock.patch.object(cli, "make_adapter", lambda a, s=None, session=None: real(a, FetchSettings(**FAST), sess)):
            code = cli.main(["--db", f"{d}/t.db", "--config", f"{d}/none.json", "probe", "--compare", "--out", f"{d}/r.json"])
        rep = json.loads(Path(f"{d}/r.json").read_text())
        self.assertEqual(code, 0)
        self.assertEqual(rep["verdict"], "ok")
        self.assertEqual(rep["compare_plain"], "blocked")
        self.assertEqual(len(sess.calls), 5)
        # 비교용 접속의 차단 때문에 실제 수집이 쉬는 상태가 되면 안 됨
        from beautyscope.store import Store
        self.assertIsNone(Store(f"{d}/t.db").cooldown("oliveyoung"))

    def test_probe_stops_on_challenge(self):
        from beautyscope import cli
        sess = FakeSession([FakeResp(403, "<title>Just a moment...</title>"), FakeResp(200, "never")])
        d = tempfile.mkdtemp()
        real = cli.make_adapter
        with mock.patch.object(cli, "make_adapter", lambda a, s=None, session=None: real(a, FetchSettings(**FAST), sess)):
            code = cli.main(["--db", f"{d}/t.db", "--config", f"{d}/none.json", "probe", "--out", f"{d}/r.json"])
        self.assertEqual(code, 2)
        self.assertEqual(len(sess.calls), 1)


if __name__ == "__main__":
    unittest.main()


class ShellProductGuardTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from beautyscope.store import Store
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(str(Path(self.tmp.name) / "t.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def ad(self, make):
        store, asked = self.store, []

        class Ad:
            site = "ulta"
            def __init__(self): self.store = store
            def parse_id(self, t): return "pimprod1"
            def product(self, target, details=True):
                asked.append(target)
                return make(target)

        return Ad(), asked

    def test_shell_does_not_overwrite_saved_product(self):
        from beautyscope import ops
        from beautyscope.models import Product
        self.store.upsert_product(Product(site="ulta", product_id="pimprod1", url="u", name="Serum", price=21.0, rating=4.0))
        ad, _ = self.ad(lambda t: Product(site="ulta", product_id="pimprod1", url="u", name="We can't load this page"))
        with self.assertRaises(RuntimeError):
            ops.save_product(ad, "pimprod1")
        self.assertEqual(self.store.get_product("ulta", "pimprod1")["name"], "Serum")
        ad, _ = self.ad(lambda t: Product(site="ulta", product_id="pimprod1", url="u", name="Serum v2", price=22.0))
        ops.save_product(ad, "pimprod1")
        self.assertEqual(self.store.get_product("ulta", "pimprod1")["name"], "Serum v2")

    def test_recollect_by_id_uses_saved_url(self):
        from beautyscope import ops
        from beautyscope.models import Product
        full = "https://www.ulta.com/p/serum-pimprod1?sku=9"
        self.store.upsert_product(Product(site="ulta", product_id="pimprod1", url=full, name="Serum", price=21.0))
        ad, asked = self.ad(lambda t: Product(site="ulta", product_id="pimprod1", url=t, name="Serum", price=21.0))
        ops.save_product(ad, "pimprod1")
        self.assertEqual(asked, [full])
