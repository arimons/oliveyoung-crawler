"""아마존 로그인 쿠키로 리뷰 목록 받기 테스트 (가짜 쿠키 파일 · 가짜 응답, 인터넷 없이).

리뷰 목록 화면은 아마존 /product-reviews/ 쪽의 알려진 구조(data-hook="review", 리뷰 수 줄, a-pagination)를 줄여 만든 것.
실제 화면 구조와 쪽 넘기기는 맥에서 확인한다 (AMAZON_COOKIE_PROMPT.md).
"""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from urllib.parse import parse_qs, urlparse

os.environ.setdefault("BEAUTYSCOPE_DATA", tempfile.mkdtemp())

from beautyscope.blocking import SignInRequired
from beautyscope.cookies import CookieFileError, load_cookie_file
from beautyscope.http import Fetcher, FetchSettings
from beautyscope.sites.amazon import Amazon, has_next_page, review_total
from beautyscope.store import Store

NOW = 1_800_000_000
SECRET = "SECRETVALUE"
COOKIES_TXT = (
    "# Netscape HTTP Cookie File\n"
    "# This is a generated file! Do not edit.\n\n"
    f".amazon.com\tTRUE\t/\tTRUE\t{NOW + 86400}\tsession-id\t{SECRET}-sid\n"
    f"#HttpOnly_.amazon.com\tTRUE\t/\tTRUE\t{NOW + 86400}\tat-main\t{SECRET}-at\n"
    f"#HttpOnly_.amazon.com\tTRUE\t/\tTRUE\t{NOW + 86400}\tsess-at-main\t{SECRET}-sess\n"
    f".amazon.com\tTRUE\t/\tFALSE\t{NOW + 86400}\ti18n-prefs\tKRW\n"
    f"www.amazon.com\tFALSE\t/\tFALSE\t0\tcsm-hit\tabc\n"
    f".amazon.com\tTRUE\t/\tTRUE\t{NOW - 10}\told-token\texpired\n"
    f".google.com\tTRUE\t/\tTRUE\t{NOW + 86400}\tSID\tgoogle-secret\n"
    f".notamazon.com\tTRUE\t/\tTRUE\t{NOW + 86400}\tevil\tx\n"
)


def write_cookie_file(text=COOKIES_TXT, mode=0o600) -> str:
    p = Path(tempfile.mkdtemp()) / "cookies.txt"
    p.write_text(text, encoding="utf-8")
    os.chmod(p, mode)
    return str(p)


def review_block(rid, stars, date, title="Nice", body="Good serum."):
    return (f'<li data-hook="review" id="{rid}" class="review aok-relative">'
            f'<span class="a-profile-name">User {rid}</span>'
            f'<i data-hook="review-star-rating"><span class="a-icon-alt">{stars}.0 out of 5 stars</span></i>'
            f'<a data-hook="review-title"><span>{stars}.0 out of 5 stars</span> <span>{title}</span></a>'
            f'<span data-hook="review-date">Reviewed in the United States on {date}</span>'
            f'<span data-hook="avp-badge">Verified Purchase</span>'
            f'<span data-hook="review-body"><span>{body} {rid}</span></span></li>')


def review_page(reviews, total=None, last_disabled=None):
    count = f'<div data-hook="cr-filter-info-review-rating-count">1,234 total ratings, {total:,} with reviews</div>' \
        if total is not None else ""
    pag = ""
    if last_disabled is not None:
        cls = "a-last a-disabled" if last_disabled else "a-last"
        pag = f'<ul class="a-pagination"><li class="a-normal">1</li><li class="{cls}"><a href="#">Next page</a></li></ul>'
    return ("<html><head><title>Amazon.com: Customer reviews: IOPE Serum</title></head><body>"
            f'{count}<div id="cm_cr-review_list"><ul>{"".join(review_block(*r) for r in reviews)}</ul></div>{pag}</body></html>')


SIGN_IN_PAGE = ('<html><head><title>Amazon Sign-In</title></head><body><form name="signIn" method="post">'
                '<input type="email" id="ap_email"></form></body></html>')
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def fake_reviews(prefix, n, stars=5, start_day=0):
    """최신순으로 n개 (날짜가 하루씩 앞선다)."""
    out = []
    for i in range(n):
        d = 400 - start_day - i
        out.append((f"R{prefix}{i:04d}", stars, f"{MONTHS[(d // 28) % 12]} {d % 28 + 1}, 2025"))
    return out


class FakeCookie:
    def __init__(self, domain, name, value):
        self.domain, self.name, self.value = domain, name, value


class FakeJar(list):
    """curl_cffi Session.cookies 비슷한 것 (jar 를 돌면 쿠키, clear 로 비움)."""
    @property
    def jar(self):
        return self


class FakeSession:
    """주소의 sortBy/filterByStar/pageNumber 로 가짜 리뷰 쪽을 돌려준다."""

    def __init__(self, pages=None, sign_in_after=None, rotate=None):
        self.pages = pages or {}            # (sortBy, star) → 리뷰 목록 전체
        self.calls = []
        self.sign_in_after = sign_in_after
        self.rotate = rotate
        self.cookies = FakeJar()

    def request(self, method, url, params=None, json=None, headers=None, timeout=None, allow_redirects=True, **kw):
        self.calls.append((url, dict(headers or {})))
        u = urlparse(url)
        if self.rotate and len(self.calls) == 1:
            self.cookies.append(FakeCookie(".amazon.com", "session-token", self.rotate))
            self.cookies.append(FakeCookie(".example.com", "other", "nope"))
        if self.sign_in_after is not None and len(self.calls) > self.sign_in_after:
            return type("R", (), {"status_code": 200, "text": SIGN_IN_PAGE, "headers": {},
                                  "url": "https://www.amazon.com/ap/signin?openid.return_to=x"})()
        q = parse_qs(u.query)
        key = (q["sortBy"][0], q["filterByStar"][0])
        page = int(q["pageNumber"][0])
        allr = self.pages.get(key, [])
        shown = allr[:100]                  # 필터마다 100개(10쪽)까지만 보여 준다
        chunk = shown[(page - 1) * 10: page * 10]
        text = review_page(chunk, total=len(allr), last_disabled=page * 10 >= len(shown))
        return type("R", (), {"status_code": 200, "text": text, "headers": {"Content-Type": "text/html"}, "url": url})()


def make_amazon(session, cookie_path=None, config=None):
    db = Path(tempfile.mkdtemp()) / "t.db"
    store = Store(db)
    f = Fetcher("amazon", store, FetchSettings(min_interval=0, jitter=0, daily_cap=10_000), session=session)
    cfg = dict(config or {})
    if cookie_path:
        cfg["cookies_file"] = cookie_path
    return Amazon(f, store, cfg, allow_browser=False)


class CookieFileTest(unittest.TestCase):
    def test_netscape_only_amazon_and_not_expired(self):
        c = load_cookie_file(write_cookie_file(), "amazon.com", now=NOW)
        self.assertEqual(set(c), {"session-id", "at-main", "sess-at-main", "i18n-prefs", "csm-hit"})
        self.assertEqual(c["at-main"], f"{SECRET}-at")          # #HttpOnly_ 줄도 쿠키
        self.assertNotIn("SID", c)                               # 다른 사이트 쿠키는 버림
        self.assertNotIn("evil", c)                              # notamazon.com 은 amazon.com 이 아님
        self.assertNotIn("old-token", c)                         # 만료된 것은 버림

    def test_json_export(self):
        data = [{"domain": ".amazon.com", "name": "at-main", "value": "v1", "expirationDate": NOW + 5},
                {"domain": ".amazon.co.uk", "name": "x", "value": "y"}]
        c = load_cookie_file(write_cookie_file(json.dumps(data)), "amazon.com", now=NOW)
        self.assertEqual(c, {"at-main": "v1"})

    def test_missing_file(self):
        with self.assertRaises(CookieFileError):
            load_cookie_file("/nonexistent/cookies.txt", "amazon.com")

    def test_warns_when_others_can_read(self):
        path = write_cookie_file(mode=0o644)
        with self.assertLogs("beautyscope.cookies", level="WARNING") as cm:
            load_cookie_file(path, "amazon.com", now=NOW)
        self.assertIn("chmod 600", "\n".join(cm.output))


class AmazonCookieReviewTest(unittest.TestCase):
    def setUp(self):
        os.environ.pop("BEAUTYSCOPE_AMAZON_COOKIES", None)
        self.path = write_cookie_file(COOKIES_TXT.replace(str(NOW + 86400), "4102444800"))   # 2100년 만료

    def test_cookie_header_only_amazon_values_and_usd(self):
        s = FakeSession({("recent", "all_stars"): fake_reviews("A", 3)})
        a = make_amazon(s, self.path)
        with self.assertLogs("beautyscope.amazon", level="INFO") as cm:
            got = a.reviews("B0GMRSG6YF", sort="latest", max_reviews=50)
        self.assertEqual(len(got), 3)
        url, headers = s.calls[0]
        self.assertTrue(url.startswith("https://www.amazon.com/product-reviews/B0GMRSG6YF/"))
        cookie = headers["Cookie"]
        self.assertIn(f"at-main={SECRET}-at", cookie)
        self.assertIn("i18n-prefs=USD", cookie)                  # 파일의 KRW 대신 달러
        self.assertNotIn("KRW", cookie)
        self.assertNotIn("google-secret", cookie)
        self.assertNotIn(SECRET, "\n".join(cm.output))           # 로그에 값이 없다
        self.assertEqual(json.loads(got[0].raw)["filter"], "recent/all_stars")

    def test_env_var_wins_over_config(self):
        os.environ["BEAUTYSCOPE_AMAZON_COOKIES"] = self.path
        try:
            a = make_amazon(FakeSession(), None, config={"cookies_file": "/nonexistent/x.txt"})
            self.assertEqual(a.cookie_file(), self.path)
            self.assertTrue(a.signed_in)
        finally:
            os.environ.pop("BEAUTYSCOPE_AMAZON_COOKIES")

    def test_configured_but_missing_file_is_error(self):
        a = make_amazon(FakeSession(), "/nonexistent/cookies.txt")
        with self.assertRaises(CookieFileError):
            a.reviews("B0GMRSG6YF")

    def test_pages_until_last(self):
        s = FakeSession({("recent", "all_stars"): fake_reviews("A", 25)})
        got = make_amazon(s, self.path).reviews("B0GMRSG6YF", sort="latest", max_reviews=300)
        self.assertEqual(len(got), 25)
        self.assertEqual(len(s.calls), 3)        # 전체 3쪽(마지막 쪽 표시)에서 끝. 100개 이하라 별점별로 더 받지 않음
        self.assertEqual(got[0].review_id, "RA0000")             # 최신이 앞

    def test_latest_over_100_goes_by_star(self):
        allr = fake_reviews("A", 130)
        pages = {("recent", "all_stars"): allr}
        for i, st in enumerate(Amazon.STARS):
            pages[("recent", st)] = [r for j, r in enumerate(allr) if j % 5 == i]
        s = FakeSession(pages)
        got = make_amazon(s, self.path).reviews("B0GMRSG6YF", sort="latest", max_reviews=1000)
        self.assertEqual(len(got), 130)          # 전체 100개 + 별점별에서 나머지 30개

    def test_latest_stops_at_known(self):
        s = FakeSession({("recent", "all_stars"): fake_reviews("A", 40)})
        a = make_amazon(s, self.path)
        got = a.reviews("B0GMRSG6YF", sort="latest", max_reviews=300, known_ids={"RA0012"})
        self.assertEqual([r.review_id for r in got][-1], "RA0011")
        self.assertEqual(len(got), 12)
        self.assertEqual(len(s.calls), 2)        # 2쪽에서 이미 모은 리뷰에 닿아 멈춤, 별점별로 더 가지 않음

    def test_since_stops_latest(self):
        revs = fake_reviews("A", 30)
        s = FakeSession({("recent", "all_stars"): revs})
        a = make_amazon(s, self.path)
        cut = a.parse_reviews("X", review_page([revs[14]]))[0].date
        got = a.reviews("B0GMRSG6YF", sort="latest", since=cut, max_reviews=300)
        self.assertEqual(len(got), 15)

    def test_split_by_star_beyond_100_cap(self):
        pages = {("recent", "all_stars"): fake_reviews("A", 150)}
        for i, st in enumerate(Amazon.STARS):
            pages[("recent", st)] = [r for j, r in enumerate(fake_reviews("A", 150)) if j % 5 == i]
            pages[("helpful", st)] = list(reversed(pages[("recent", st)]))
        s = FakeSession(pages)
        got = make_amazon(s, self.path).reviews("B0GMRSG6YF", sort="stars", max_reviews=1000)
        self.assertEqual(len(got), 150)                          # 100개 한도를 별점별로 나눠 다 받음
        self.assertEqual(len({r.review_id for r in got}), 150)   # 겹침 없음

    def test_balanced_quota(self):
        pages = {("helpful", "all_stars"): fake_reviews("H", 120, 5),
                 ("helpful", "one_star"): fake_reviews("L", 120, 1),
                 ("recent", "all_stars"): fake_reviews("N", 120, 4)}
        got = make_amazon(FakeSession(pages), self.path).reviews("B0GMRSG6YF", sort="balanced", max_reviews=100)
        kinds = {p: sum(1 for r in got if r.review_id.startswith("R" + p)) for p in "HLN"}
        self.assertEqual(kinds, {"H": 40, "L": 40, "N": 20})

    def test_repeated_page_stops(self):
        class Stuck(FakeSession):
            def request(self, method, url, **kw):
                url = url.replace("pageNumber=2", "pageNumber=1")   # 쪽 번호를 무시하는 것처럼
                return super().request(method, url, **kw)
        s = Stuck({("recent", "all_stars"): fake_reviews("A", 30)})
        got = make_amazon(s, self.path).reviews("B0GMRSG6YF", sort="latest", max_reviews=10_000)
        self.assertEqual(len(got), 10)

    def test_sign_in_redirect_stops_with_message(self):
        s = FakeSession({("recent", "all_stars"): fake_reviews("A", 40)}, sign_in_after=1)
        a = make_amazon(s, self.path)
        with self.assertRaises(SignInRequired) as cm:
            a.reviews("B0GMRSG6YF", sort="latest", max_reviews=300)
        msg = str(cm.exception)
        self.assertIn("cookies.txt", msg)
        self.assertNotIn(SECRET, msg)
        self.assertIsNone(a.store.cooldown("amazon"))            # 차단이 아니라 쉬는 시간을 걸지 않음

    def test_mfa_page_is_sign_in(self):
        a = make_amazon(FakeSession(), self.path)
        with self.assertRaises(SignInRequired) as cm:
            a.check_sign_in("https://www.amazon.com/ap/mfa?x=1", "<html><title>Two-Step Verification</title></html>")
        self.assertIn("추가 확인", str(cm.exception))
        a.check_sign_in("https://www.amazon.com/product-reviews/B0GMRSG6YF/", review_page([]))   # 정상 쪽은 통과

    def test_rotated_cookie_kept_in_memory(self):
        s = FakeSession({("recent", "all_stars"): fake_reviews("A", 15)}, rotate="NEWTOKEN")
        a = make_amazon(s, self.path)
        a.reviews("B0GMRSG6YF", sort="latest", max_reviews=300)
        self.assertIn("session-token=NEWTOKEN", s.calls[1][1]["Cookie"])
        self.assertNotIn("other=nope", s.calls[1][1]["Cookie"])  # 다른 도메인 쿠키는 섞지 않음
        self.assertEqual(len(s.cookies), 0)                      # 세션 사본은 비움 (Cookie 머리말 하나)
        self.assertNotIn("NEWTOKEN", Path(self.path).read_text())   # 파일은 고치지 않음

    def test_no_cookie_file_uses_product_page(self):
        s = FakeSession()
        a = make_amazon(s, None)
        a._page = ("B0GMRSG6YF", '<html><body>Sign in to see customer reviews</body></html>')
        self.assertFalse(a.signed_in)
        self.assertEqual(a.reviews("B0GMRSG6YF"), [])
        self.assertEqual(s.calls, [])
        self.assertIn("로그인 쿠키", a.last_review_stop)

    def test_non_amazon_host_refused(self):
        a = make_amazon(FakeSession(), self.path)
        with self.assertRaises(ValueError):
            a._get("https://evil.example.com/product-reviews/B0GMRSG6YF/")


class ReviewPageHelpersTest(unittest.TestCase):
    def test_total_and_next(self):
        html = review_page(fake_reviews("A", 10), total=312, last_disabled=False)
        self.assertEqual(review_total(html), 312)
        self.assertTrue(has_next_page(html, 1, 312, 10))
        self.assertFalse(has_next_page(review_page(fake_reviews("A", 2), total=12, last_disabled=True), 2, 12, 2))
        self.assertTrue(has_next_page("<html></html>", 1, 25, 10))
        self.assertFalse(has_next_page("<html></html>", 3, 25, 5))
        self.assertTrue(has_next_page("<html></html>", 1, None, 10))


class CookieCheckCliTest(unittest.TestCase):
    def test_cookie_check_prints_names_not_values(self):
        from beautyscope.cli import main
        path = write_cookie_file(COOKIES_TXT.replace(str(NOW + 86400), "4102444800"))
        db = str(Path(tempfile.mkdtemp()) / "t.db")
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["--db", db, "--amazon-cookies", path, "cookie-check"])
        os.environ.pop("BEAUTYSCOPE_AMAZON_COOKIES", None)
        out = json.loads(buf.getvalue())
        self.assertEqual(code, 0)
        self.assertTrue(out["private"])
        self.assertIn("at-main", out["login_cookies"])
        self.assertNotIn(SECRET, buf.getvalue())

    def test_reviews_sort_option(self):
        from beautyscope.cli import build_parser
        args = build_parser().parse_args(["reviews", "https://www.amazon.com/dp/B0GMRSG6YF", "--sort", "stars"])
        self.assertEqual(args.sort, "stars")


if __name__ == "__main__":
    unittest.main()
