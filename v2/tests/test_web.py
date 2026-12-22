"""웹 화면 · 작업 줄 · AI 분석 · 보고서. 네트워크와 실제 AI 서버 없이 돈다."""
import json
import tempfile
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
    HAS_WEB = True
except ImportError:  # 웹 패키지를 안 깐 곳에서는 웹 테스트만 건너뛴다
    HAS_WEB = False

from PIL import Image

from beautyscope import ai, report
from beautyscope.jobs import JobQueue, Runner
from beautyscope.models import Product, Review
from beautyscope.store import Store


def seed(tmp: Path) -> str:
    db = str(tmp / "data" / "t.db")
    s = Store(db)
    s.upsert_product(Product(site="oliveyoung", product_id="A0001", url="https://www.oliveyoung.co.kr/x",
                             name="테스트 선크림", brand="달바", price=25000, currency="KRW", rating=4.8,
                             review_count=1200, ingredients="정제수, 나이아신아마이드, 글리세린",
                             detail_images=["https://x/1.jpg", "https://x/2.jpg"],
                             notice=[{"title": "고시", "items": {"용량": "50ml", "모든 성분": "정제수"}}]))
    s.upsert_product(Product(site="sephora", product_id="P99", url="https://www.sephora.com/p", name="Serum",
                             brand="IOPE", price=95, currency="USD"))
    s.add_reviews([Review(site="oliveyoung", product_id="A0001", review_id=str(i), text=f"좋아요 {i}",
                          date=f"2026-12-{i + 1:02d}", rating=5 if i % 2 else 4) for i in range(5)])
    folder = tmp / "data" / "images" / "oliveyoung" / "A0001"
    (folder / "pieces").mkdir(parents=True)
    for i in range(2):
        Image.new("RGB", (800, 1200), (240, 240 - i * 40, 240)).save(folder / "pieces" / f"{i:03d}.jpg")
    Image.new("RGB", (800, 2400)).save(folder / "A0001_part1.jpg")
    (folder / "images.json").write_text(json.dumps({
        "pieces": [{"index": i, "url": "", "file": f"pieces/{i:03d}.jpg", "status": "ok"} for i in range(2)],
        "merged": ["A0001_part1.jpg"], "gallery": []}), encoding="utf-8")
    return db


class FakeChat:
    def __init__(self):
        self.calls = []

    def __call__(self, messages, max_tokens=4000):
        self.calls.append(messages)
        return "<think>생각</think>## 요약\n- 보습 3~5일 지속\n- **핵심 성분**: 나이아신아마이드"


class JobsAndAI(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = seed(self.tmp)
        self.cfgp = self.tmp / "cfg.json"
        self.cfgp.write_text(json.dumps({"ai": {"base_url": "http://ai/v1", "model": "m"}}), encoding="utf-8")
        self.q = JobQueue(self.db)

    def test_queue_claim_cancel_and_interrupted(self):
        a = self.q.add("collect", "oliveyoung", "A0001", {})
        b = self.q.add("analyze", "oliveyoung", "A0001", {"kind": "image"})
        self.assertEqual(self.q.claim("ai")["id"], b)
        self.q.cancel(a)
        self.assertEqual(self.q.get(a)["status"], "cancelled")
        self.assertIsNone(self.q.claim("net"))
        self.assertEqual(self.q.reset_interrupted(), 1)
        self.assertEqual(self.q.get(b)["status"], "failed")

    def test_image_and_review_analysis_saved(self):
        chat = FakeChat()
        r = Runner(self.q, self.db, str(self.cfgp), ai_chat=chat)
        for kind in ("image", "review"):
            jid = self.q.add("analyze", "oliveyoung", "A0001", {"kind": kind})
            r.run(self.q.claim("ai"))
            job = self.q.get(jid)
            self.assertEqual(job["status"], "done", job)
        img = self.q.latest_analysis("oliveyoung", "A0001", "image")
        self.assertNotIn("<think>", img["result"])
        self.assertIn("3-5일", img["result"])
        self.assertGreater(img["meta"]["chunks"], 0)
        # 이미지가 실제로 실려 갔는지
        sent = chat.calls[0][-1]["content"]
        self.assertTrue(any(part.get("type") == "image_url" for part in sent))
        rev = self.q.latest_analysis("oliveyoung", "A0001", "review")
        self.assertEqual(rev["meta"]["reviews_used"], 5)

    def test_rerun_compares_inputs(self):
        # 다시 분석할 때 지난번 재료와 비교한다: 같으면 바뀐 것 없음, 리뷰·전성분·지시문·모델이 바뀌면 그 이름
        r = Runner(self.q, self.db, str(self.cfgp), ai_chat=FakeChat())
        for kind in ("image", "review"):
            self.q.add("analyze", "oliveyoung", "A0001", {"kind": kind})
            r.run(self.q.claim("ai"))
        s = Store(self.db)
        folder = self.tmp / "data" / "images" / "oliveyoung" / "A0001"
        img = self.q.latest_analysis("oliveyoung", "A0001", "image")
        rev = self.q.latest_analysis("oliveyoung", "A0001", "review")
        now_img = ai.image_inputs(s.get_product("oliveyoung", "A0001"), folder)
        self.assertEqual(ai.input_changes("image", img, now_img, ai.DEFAULT_IMAGE_PROMPT, "m"), ([], True))
        self.assertEqual(ai.input_changes("review", rev, ai.review_inputs(s.reviews("oliveyoung", "A0001")),
                                          ai.DEFAULT_REVIEW_PROMPT, "m"), ([], True))
        s.add_reviews([Review(site="oliveyoung", product_id="A0001", review_id="99", text="새 리뷰", date="2026-12-14")])
        ch, _ = ai.input_changes("review", rev, ai.review_inputs(s.reviews("oliveyoung", "A0001")), "다른 지시문", "m2")
        self.assertEqual(ch, ["리뷰 5→6개", "지시문", "모델 m→m2"])
        p = s.get_product("oliveyoung", "A0001"); p["ingredients"] = "정제수, 글리세린"
        self.assertEqual(ai.input_changes("image", img, ai.image_inputs(p, folder), ai.DEFAULT_IMAGE_PROMPT, "m")[0],
                         ["상품 정보·전성분"])
        old = {"meta": {"files": 2}, "prompt": ai.DEFAULT_IMAGE_PROMPT, "model": "m"}    # 지문 없는 예전 결과
        self.assertEqual(ai.input_changes("image", old, now_img, ai.DEFAULT_IMAGE_PROMPT, "m"), ([], False))

    def test_analysis_fails_kindly_without_product(self):
        r = Runner(self.q, self.db, str(self.cfgp), ai_chat=FakeChat())
        jid = self.q.add("analyze", "oliveyoung", "NOPE", {"kind": "review"})
        r.run(self.q.claim("ai"))
        self.assertEqual(self.q.get(jid)["status"], "failed")

    def test_report_markdown(self):
        s = Store(self.db)
        from beautyscope import analyze
        md = report.build_markdown(s.get_product("oliveyoung", "A0001"), analyze.stats(s, "oliveyoung", "A0001"),
                                   {"result": "이미지 결과", "model": "m", "created_at": "2026-12-13 10:00:00", "meta": {}},
                                   None)
        self.assertTrue(md.startswith("# "))
        self.assertIn("나이아신아마이드", md)
        self.assertIn("이미지 결과", md)
        self.assertNotIn("~", md)
        html = report.md_to_html(md)
        self.assertIn("<h2>", html)

    def test_ai_config_env_override(self):
        import os
        os.environ["BEAUTYSCOPE_AI_MODEL"] = "other"
        try:
            self.assertEqual(ai.ai_config({"ai": {"base_url": "http://x/v1/", "model": "m"}}).model, "other")
        finally:
            del os.environ["BEAUTYSCOPE_AI_MODEL"]
        self.assertEqual(ai.ai_config({"ai": {"base_url": "http://x/v1/"}}).base_url, "http://x/v1")
        self.assertFalse(ai.ai_config({}).ready)


@unittest.skipUnless(HAS_WEB, "fastapi 없음")
class WebPages(unittest.TestCase):
    def setUp(self):
        from beautyscope.web import create_app
        self.tmp = Path(tempfile.mkdtemp())
        self.db = seed(self.tmp)
        self.cfg = self.tmp / "cfg.json"
        self.cfg.write_text("{}", encoding="utf-8")
        self.app = create_app(self.db, str(self.cfg), start_workers=False)
        self.c = TestClient(self.app)

    def test_pages_render(self):
        for path in ("/collect", "/products", "/products/oliveyoung/A0001", "/products/oliveyoung/A0001?tab=reviews",
                     "/products/oliveyoung/A0001?tab=ingredients", "/products/oliveyoung/A0001?tab=notice",
                     "/products/oliveyoung/A0001?tab=gallery", "/products/sephora/P99",
                     "/analysis", "/analysis?sel=oliveyoung:A0001", "/report/oliveyoung/A0001",
                     "/jobs?lane=net", "/jobs?lane=ai", "/api/jobs", "/api/status"):
            r = self.c.get(path)
            self.assertEqual(r.status_code, 200, path)
        page = self.c.get("/products/oliveyoung/A0001").text
        self.assertIn("A0001_part1.jpg", page)
        self.assertIn("25,000원", page)
        self.assertIn("AI 서버 주소가 아직", self.c.get("/analysis").text)

    def test_root_redirects_and_prefix(self):
        r = self.c.get("/", follow_redirects=False)
        self.assertEqual(r.headers["location"], "/collect")
        r = self.c.get("/", headers={"X-Forwarded-Prefix": "/tools/collector"}, follow_redirects=False)
        self.assertEqual(r.headers["location"], "/tools/collector/collect")
        page = self.c.get("/collect", headers={"X-Forwarded-Prefix": "/tools/collector"}).text
        self.assertIn('href="/tools/collector/products"', page)
        self.assertIn("← 일정관리", page)
        self.assertIn('href="/manual/collector"', page)   # SM이 내주는 사용 매뉴얼
        self.assertNotIn("/manual/collector", self.c.get("/collect").text)   # 단독 실행 때는 링크가 없다
        # 이상한 접두사는 무시
        r = self.c.get("/", headers={"X-Forwarded-Prefix": "//evil.example"}, follow_redirects=False)
        self.assertEqual(r.headers["location"], "/collect")

    def test_collect_form_queues_jobs(self):
        self.c.post("/collect", data={"targets": "https://www.sephora.com/product/x-P12345\nA0002\nhttps://unknown.example/x\n",
                                      "site": "oliveyoung", "images": "1", "review_max": "50", "review_sort": "useful"},
                    headers={"X-SM-User": "chang"})
        jobs = JobQueue(self.db).recent(10)
        self.assertEqual(sorted(j["site"] for j in jobs), ["oliveyoung", "sephora"])
        self.assertTrue(all(j["params"]["images"] and not j["params"]["reviews"] for j in jobs))
        self.assertTrue(all(j["params"]["review_sort"] == "useful" for j in jobs))
        self.assertEqual(jobs[0]["created_by"], "chang")
        self.c.post("/search", data={"site": "oliveyoung", "keyword": "선크림", "limit": "10"})
        self.assertEqual(JobQueue(self.db).recent(1)[0]["kind"], "search")

    def test_edited_prompt_is_used_once(self):
        # 누가 고친 지시문은 그 분석 한 번에만 쓰고, 다음 사람의 화면은 기본 지시문으로 연다
        self.c.post("/analysis/oliveyoung/A0001", data={"kind": "image", "prompt_image": "내 지시문"})
        q = JobQueue(self.db)
        self.assertEqual(q.recent(1)[0]["params"], {"kind": "image", "prompt": "내 지시문"})
        self.assertEqual(q.setting("prompt_image"), "")
        html = self.c.get("/analysis?sel=oliveyoung:A0001").text
        self.assertNotIn("내 지시문", html)
        self.assertIn("PPT 슬라이드 칸", html)                          # 기본 지시문

    def test_rerun_info_and_asked_note(self):
        # 처음에는 되물을 것이 없고, 요청하면 안내 문구와 대기 중 표시, 결과가 있으면 지난 결과 시각과 바뀐 것을 싣는다
        import html as htmlmod
        def rerun(page):
            m = __import__("re").search(r'data-rerun="([^"]*)"', page)
            return json.loads(htmlmod.unescape(m.group(1)))
        self.assertEqual(rerun(self.c.get("/analysis?sel=oliveyoung:A0001").text), {})
        res = self.c.post("/analysis/oliveyoung/A0001", data={"kind": "image"}, follow_redirects=False)
        self.assertIn("asked=image", res.headers["location"])
        page = self.c.get(res.headers["location"]).text
        self.assertIn("이미지 분석을 요청했어요", page)
        self.assertEqual(rerun(page), {"image": {"pending": True}})
        q = JobQueue(self.db)
        q.cancel(q.recent(1)[0]["id"])
        s = Store(self.db)
        folder = self.tmp / "data" / "images" / "oliveyoung" / "A0001"
        q.add_analysis("oliveyoung", "A0001", "review", "", ai.DEFAULT_REVIEW_PROMPT, "결과",
                       {"inputs": ai.review_inputs(s.reviews("oliveyoung", "A0001"))})
        q.add_analysis("oliveyoung", "A0001", "image", "", ai.DEFAULT_IMAGE_PROMPT, "결과",
                       {"inputs": ai.image_inputs(s.get_product("oliveyoung", "A0001"), folder)})
        info = rerun(self.c.get("/analysis?sel=oliveyoung:A0001").text)
        self.assertEqual(info["image"]["changes"], [])
        self.assertFalse(info["image"]["pending"])
        s.add_reviews([Review(site="oliveyoung", product_id="A0001", review_id="99", text="새 리뷰", date="2026-12-14")])
        info = rerun(self.c.get("/analysis?sel=oliveyoung:A0001").text)
        self.assertEqual(info["review"]["changes"], ["리뷰 5→6개"])
        self.assertIn('id="rerun-dialog"', self.c.get("/analysis?sel=oliveyoung:A0001").text)

    def test_search_only_product_invites_collect(self):
        html = self.c.get("/products/sephora/P99").text                   # 검색으로만 담긴 상품(이미지·리뷰 없음)
        self.assertIn("검색 결과로만 담긴 상품", html)
        self.assertIn(">수집하기</button>", html)
        html = self.c.get("/products/oliveyoung/A0001").text              # 수집된 상품
        self.assertNotIn("검색 결과로만 담긴 상품", html)
        self.assertIn(">다시 수집</button>", html)

    def test_search_results_page_and_pick_collect(self):
        q = JobQueue(self.db)
        jid = q.add("search", "amazon", "serum", {"limit": 2})
        rows = [{"site": "amazon", "product_id": "B000NEW001", "url": "https://www.amazon.com/dp/B000NEW001",
                 "name": "New Serum", "brand": "Brand", "price": 30.0, "currency": "USD", "rating": 4.5,
                 "review_count": 120, "image_url": "", "sponsored": True}]
        q.finish(jid, "done", "완료", rows)
        html = self.c.get(f"/search/{jid}").text
        self.assertIn("New Serum", html)
        self.assertIn("광고", html)
        self.assertIsNone(Store(self.db).get_product("amazon", "B000NEW001"))    # 검색 결과는 DB에 넣지 않는다
        self.c.post(f"/search/{jid}/collect", data={"pick": ["https://www.amazon.com/dp/B000NEW001", "https://evil/x"],
                                                     "images": "1"}, headers={"X-SM-User": "%ED%99%8D%EA%B8%B8%EB%8F%99"})
        jobs = [j for j in q.recent(5, ("collect",))]
        self.assertEqual([j["target"] for j in jobs], ["https://www.amazon.com/dp/B000NEW001"])   # 결과에 없던 주소는 무시
        self.assertEqual(jobs[0]["created_by"], "홍길동")

    def test_requester_only_for_admin(self):
        JobQueue(self.db).add("collect", "oliveyoung", "A0001", {}, "홍길동")
        self.assertNotIn("홍길동", self.c.get("/jobs?lane=net").text)
        self.assertIn("홍길동", self.c.get("/jobs?lane=net", headers={"X-SM-Admin": "1"}).text)
        self.assertNotIn("수집 요청: 홍길동", self.c.get("/products/oliveyoung/A0001").text)
        self.assertIn("수집 요청: 홍길동", self.c.get("/products/oliveyoung/A0001", headers={"X-SM-Admin": "1"}).text)
        self.assertNotIn("created_by", self.c.get("/api/jobs").json()["jobs"][0])
        self.assertEqual(self.c.get("/api/jobs", headers={"X-SM-Admin": "1"}).json()["jobs"][0]["created_by"], "홍길동")

    def test_rating_stored_with_two_decimals(self):
        s = Store(self.db)
        s.upsert_product(Product(site="sephora", product_id="P77", url="https://x/77", name="S", rating=4.781456953642384))
        self.assertEqual(s.get_product("sephora", "P77")["rating"], 4.78)

    def test_review_tab_shows_site_rating(self):
        html = self.c.get("/products/oliveyoung/A0001?tab=reviews").text
        self.assertIn('class="review-score num">4.8<', html)                     # 사이트 평점(저장 리뷰 평균 아님)
        self.assertIn("표본", html)

    def test_one_image_tab_without_detail_wording_for_western_sites(self):
        html = self.c.get("/products/oliveyoung/A0001").text
        self.assertIn("이미지 · 영상 1", html)
        self.assertIn('alt="상세 페이지 1"', html)
        self.assertIn(">상품 정보<", html)
        self.assertNotIn("정보 고시", html)
        self.assertNotIn("사진 · 영상", html)
        html = self.c.get("/products/sephora/P99?tab=gallery").text           # 예전 탭 주소도 이미지 탭으로
        self.assertIn("받아 둔 이미지가 없어요", html)
        self.assertNotIn("상세 이미지", html)

    def test_ingredients_tab(self):
        html = self.c.get("/products/oliveyoung/A0001?tab=ingredients&ing=나이아신").text
        self.assertIn('class="inci-list"', html)
        self.assertIn('class="hit"><span class="n">2</span><span class="v">나이아신아마이드', html)   # 검색한 성분 강조
        self.assertNotIn('name="inci-sec"', html)                       # 구성품이 하나면 칩 없음
        Store(self.db).upsert_product(Product(site="oliveyoung", product_id="A0002", url="https://x/2", name="세트",
                                              ingredients="[본품] 정제수, 글리세린\n[증정품] 정제수, 부틸렌글라이콜, 향료"))
        html = self.c.get("/products/oliveyoung/A0002?tab=ingredients").text
        self.assertIn("<span>전체 5</span>", html)
        self.assertIn("<span>본품 2</span>", html)
        self.assertIn("<span>증정품 3</span>", html)
        self.assertEqual(html.count('class="inci-sec"'), 2)

    def test_pptx_explains_missing_template(self):
        r = self.c.get("/report/oliveyoung/A0001/pptx")
        self.assertEqual(r.status_code, 409)
        self.assertIn("양식", r.text)
        self.assertIn("돌아가기", r.text)                       # JSON 이 아니라 화면으로 안내

    def test_pptx_button_per_product(self):
        pages = ("/products/oliveyoung/A0001", "/analysis?sel=oliveyoung:A0001", "/report/oliveyoung/A0001")
        for path in pages:                                      # 분석 전: 막힌 버튼
            html = self.c.get(path).text
            self.assertIn("PPTX 내보내기", html, path)
            self.assertNotIn("/report/oliveyoung/A0001/pptx", html, path)
        JobQueue(self.db).add_analysis("oliveyoung", "A0001", "image", "m", "p", "## 1. 슬라이드 제목\n제목", {})
        for path in pages:                                      # 분석 뒤: 이 상품의 내려받기 링크
            html = self.c.get(path).text
            self.assertIn("/report/oliveyoung/A0001/pptx", html, path)
            self.assertNotIn('pptx" download', html, path)               # 오류가 .txt 로 저장되지 않게

    def test_pptx_routes_lab5_automatically_by_team(self):
        import io
        from urllib.parse import quote
        from pptx import Presentation
        from tests.test_slides import IMAGE_MD, make_lab5_template, make_template
        comm_tpl = self.tmp / "committee.pptx"
        lab5_tpl = self.tmp / "lab5_study.pptx"
        make_template(comm_tpl)
        make_lab5_template(lab5_tpl)
        self.cfg.write_text(json.dumps({"slides": {"template": str(comm_tpl), "lab5": {"template": str(lab5_tpl)}}}),
                            encoding="utf-8")
        JobQueue(self.db).add_analysis("oliveyoung", "A0001", "image", "m", "p", IMAGE_MD, {})

        # 다른 소속 → 커미티 양식
        r_other = self.c.get("/report/oliveyoung/A0001/pptx",
                             headers={"X-SM-Name": quote("홍길동"), "X-SM-Team": quote("스킨케어2 Lab")})
        self.assertEqual(r_other.status_code, 200)
        self.assertIn('filename="committee_oliveyoung_A0001_', r_other.headers["content-disposition"])

        # 스킨케어5 Lab → 5랩 스터디 양식 + 작성자 자동 치환
        r_lab5 = self.c.get("/report/oliveyoung/A0001/pptx",
                            headers={"X-SM-Name": quote("김영희"), "X-SM-Team": quote("스킨케어5 Lab")})
        self.assertEqual(r_lab5.status_code, 200)
        self.assertIn('filename="lab5_oliveyoung_A0001_', r_lab5.headers["content-disposition"])
        prs = Presentation(io.BytesIO(r_lab5.content))
        texts = {sh.name: sh.text_frame.text for sh in prs.slides[0].shapes if sh.has_text_frame}
        self.assertEqual(texts["TextBox 8"], "스킨케어5 Lab 김영희")

        # 구 프록시처럼 X-SM-User('이름 (소속)')만 와도 5랩으로 분기
        r_fallback = self.c.get("/report/oliveyoung/A0001/pptx",
                                headers={"X-SM-User": quote("이철수 (스킨케어5 Lab)")})
        self.assertEqual(r_fallback.status_code, 200)
        self.assertIn('filename="lab5_oliveyoung_A0001_', r_fallback.headers["content-disposition"])
        prs2 = Presentation(io.BytesIO(r_fallback.content))
        texts2 = {sh.name: sh.text_frame.text for sh in prs2.slides[0].shapes if sh.has_text_frame}
        self.assertEqual(texts2["TextBox 8"], "스킨케어5 Lab 이철수")

        # 버튼은 하나만 유지하고 5랩 사용자에게는 툴팁 안내
        html = self.c.get("/products/oliveyoung/A0001", headers={"X-SM-Team": quote("스킨케어5 Lab")}).text
        self.assertIn("스킨케어5 Lab 스터디 양식으로 저장", html)

    def test_admin_can_pick_committee_form(self):
        from urllib.parse import quote
        from tests.test_slides import IMAGE_MD, make_lab5_template, make_template
        comm_tpl = self.tmp / "committee.pptx"
        lab5_tpl = self.tmp / "lab5_study.pptx"
        make_template(comm_tpl)
        make_lab5_template(lab5_tpl)
        self.cfg.write_text(json.dumps({"slides": {"template": str(comm_tpl), "lab5": {"template": str(lab5_tpl)}}}),
                            encoding="utf-8")
        JobQueue(self.db).add_analysis("oliveyoung", "A0001", "image", "m", "p", IMAGE_MD, {})
        lab5 = {"X-SM-Name": quote("김영희"), "X-SM-Team": quote("스킨케어5 Lab")}
        url = "/report/oliveyoung/A0001/pptx"

        # 관리자: 기본은 소속 양식, ?form=committee 면 커미티 양식
        r = self.c.get(url, headers={**lab5, "X-SM-Admin": "1"})
        self.assertIn('filename="lab5_oliveyoung_A0001_', r.headers["content-disposition"])
        r = self.c.get(url + "?form=committee", headers={**lab5, "X-SM-Admin": "1"})
        self.assertEqual(r.status_code, 200)
        self.assertIn('filename="committee_oliveyoung_A0001_', r.headers["content-disposition"])

        # 관리자가 아니면 form 을 무시하고 소속대로
        r = self.c.get(url + "?form=committee", headers=lab5)
        self.assertIn('filename="lab5_oliveyoung_A0001_', r.headers["content-disposition"])

        # 버튼: 5랩 관리자에게만 커미티 버튼이 더 보인다
        for path in ("/products/oliveyoung/A0001", "/analysis?sel=oliveyoung:A0001", "/report/oliveyoung/A0001"):
            admin_html = self.c.get(path, headers={**lab5, "X-SM-Admin": "1"}).text
            self.assertIn("pptx?form=committee", admin_html, path)
            self.assertIn("커미티 양식 PPTX", admin_html, path)
            member_html = self.c.get(path, headers=lab5).text
            self.assertNotIn("커미티 양식 PPTX", member_html, path)
            other_admin = self.c.get(path, headers={"X-SM-Team": quote("스킨케어2 Lab"), "X-SM-Admin": "1"}).text
            self.assertNotIn("커미티 양식 PPTX", other_admin, path)

    def test_bulk_export(self):
        import io, zipfile
        from pptx import Presentation
        from tests.test_slides import IMAGE_MD, make_template
        tpl = self.tmp / "committee.pptx"
        make_template(tpl)
        self.cfg.write_text(json.dumps({"slides": {"template": str(tpl)}}), encoding="utf-8")
        Store(self.db).upsert_product(Product(site="daisomall", product_id="D1", url="https://x/d", name="다이소 크림/50ml"))
        q = JobQueue(self.db)
        q.add_analysis("oliveyoung", "A0001", "image", "m", "p", IMAGE_MD, {})
        q.add_analysis("daisomall", "D1", "review", "m", "p", "## 요약\n순해요", {})
        both = ["oliveyoung:A0001", "daisomall:D1"]

        # 보고서 zip: 상품마다 파일 하나, 이름에 상품 이름
        r = self.c.post("/analysis/export", data={"what": "zip", "pick": both})
        z = zipfile.ZipFile(io.BytesIO(r.content))
        self.assertEqual(z.namelist(), ["01_테스트_선크림_oliveyoung_A0001.md", "02_다이소_크림_50ml_daisomall_D1.md"])
        self.assertIn("순해요", z.read(z.namelist()[1]).decode("utf-8"))

        # 이미지 분석이 없는 상품이 끼면 조용히 빼지 않고 이름을 알린다
        r = self.c.post("/analysis/export", data={"what": "pptx", "pick": both})
        self.assertEqual(r.status_code, 409)
        self.assertIn("다이소 크림/50ml", r.text)
        self.assertNotIn("테스트 선크림", r.text)

        # 모두 분석했으면 한 파일에 고른 순서대로
        q.add_analysis("daisomall", "D1", "image", "m", "p", "## 1. 슬라이드 제목\n다이소 제목", {})
        def titles(data):
            prs = Presentation(io.BytesIO(data))
            return [s.notes_slide.notes_text_frame.text for s in prs.slides]
        one = titles(self.c.get("/report/oliveyoung/A0001/pptx").content)
        r = self.c.post("/analysis/export", data={"what": "pptx", "pick": both})
        self.assertRegex(r.headers["content-disposition"], r'filename="committee_2items_\d{6}\.pptx"')
        notes = titles(r.content)
        self.assertEqual(notes[:-1], one)
        self.assertIn("다이소 제목", notes[-1])

        self.assertEqual(self.c.post("/analysis/export", data={"what": "zip"}).status_code, 409)
        self.assertEqual(self.c.post("/analysis/export", data={"what": "zip", "pick": ["x", "no:1"]}).status_code, 409)

    def test_analysis_list_filter_and_pick(self):
        JobQueue(self.db).add_analysis("oliveyoung", "A0001", "review", "m", "p", "결과", {})
        html = self.c.get("/analysis").text
        self.assertRegex(html, r'value="oliveyoung:A0001"[^>]*고르기">')
        self.assertRegex(html, r'value="sephora:P99"[^>]* disabled')          # 분석 전에는 고를 수 없다
        html = self.c.get("/analysis?fsite=sephora").text
        self.assertIn('value="sephora:P99"', html)
        self.assertNotIn('value="oliveyoung:A0001"', html)

    def test_unchanged_default_prompt_is_not_frozen(self):
        # 입력칸에 미리 채운 기본 지시문을 그대로 내면(브라우저는 CRLF) 작업에 싣지 않는다
        crlf = ai.DEFAULT_REVIEW_PROMPT.replace("\n", "\r\n")
        self.c.post("/analysis/oliveyoung/A0001", data={"kind": "review", "prompt_review": crlf})
        q = JobQueue(self.db)
        self.assertEqual(q.setting("prompt_review"), "")
        self.assertEqual(q.recent(1)[0]["params"]["prompt"], "")          # 실행 때의 기본값을 쓴다

    def test_files_are_confined(self):
        self.assertEqual(self.c.get("/files/oliveyoung/A0001/A0001_part1.jpg").status_code, 200)
        self.assertEqual(self.c.get("/files/oliveyoung/A0001/../../../t.db").status_code, 404)
        self.assertEqual(self.c.get("/files/oliveyoung/A0001/%2e%2e/%2e%2e/%2e%2e/t.db").status_code, 404)
        self.assertEqual(self.c.get("/files/nosite/A0001/x.jpg").status_code, 404)

    def test_downloads(self):
        r = self.c.get("/report/oliveyoung/A0001/download")
        self.assertIn("테스트 선크림", r.content.decode("utf-8"))
        r = self.c.get("/products/oliveyoung/A0001/export.zip")
        import io, zipfile
        names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
        self.assertIn("oliveyoung_A0001_report.md", names)
        self.assertIn("oliveyoung_A0001_reviews.csv", names)

    def test_cancel_and_cooldown(self):
        q = JobQueue(self.db)
        jid = q.add("collect", "oliveyoung", "A0001", {})
        self.c.post(f"/jobs/{jid}/cancel", data={"back": "/collect"})
        self.assertEqual(q.get(jid)["status"], "cancelled")
        Store(self.db).set_cooldown("oliveyoung", 2, "test")
        self.assertIn("쉬는 중", self.c.get("/collect").text)
        self.c.post("/cooldown/oliveyoung/clear")
        self.assertIsNone(Store(self.db).cooldown("oliveyoung"))


if __name__ == "__main__":
    unittest.main()
