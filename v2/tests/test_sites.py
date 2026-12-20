"""세포라·얼타·아마존 어댑터 테스트 (가짜 페이지, 인터넷 없이). 실행: python -m unittest -v

가짜 페이지는 2026-12-13 클라우드 브라우저로 본 세포라·얼타 화면 내용과 아마존 상품 페이지의 공통 구조를 줄여 만든 것.
실제 사이트 응답 확인은 맥에서 한다 (VERIFY.md).
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("BEAUTYSCOPE_DATA", tempfile.mkdtemp())

from beautyscope.blocking import looks_like_challenge
from beautyscope.cli import build_parser
from beautyscope.sites import ADAPTERS, site_for_url
from beautyscope.sites.amazon import Amazon, _amazon_date, _helpful
from beautyscope.sites.common import bazaarvoice_reviews, keep_newer, powerreviews_reviews, split_inci
from beautyscope.sites.sephora import Sephora
from beautyscope.sites.ulta import Ulta, property_ingredients
from beautyscope.sites.oliveyoung import OliveYoung
from beautyscope.models import Product

INCI = ("Water/Aqua/Eau, Butylene Glycol, Glycerin, Dipropylene Glycol, Niacinamide, Betaine, "
        "Sodium DNA, Sodium Hyaluronate, Allantoin, Acetyl Tetrapeptide-11, Tocopherol.")
ING_TEXT = "-PDRN: supports skin recovery.\n-Micro-Molecular Hyaluronic Acid: hydrates.\n-Allanto Complex: soothes.\n" + INCI


def bare(cls):
    """요청 없이 파싱만 시험하려고 Fetcher 없이 만든다."""
    obj = cls.__new__(cls)
    obj.http, obj.store, obj.config, obj.allow_browser = None, None, {}, False
    return obj


class UrlRoutingTest(unittest.TestCase):
    def test_site_for_url(self):
        self.assertEqual(site_for_url("https://www.sephora.com/product/stem-clinical-recovery-serum-P521628?skuId=2966935"), "sephora")
        self.assertEqual(site_for_url("https://www.ulta.com/p/pdrn-pink-peptide-serum-pimprod2053536?sku=2645357"), "ulta")
        self.assertEqual(site_for_url("https://www.amazon.com/IOPE-Stem-Clinical-Recovery-Serum/dp/B0GMRSG6YF"), "amazon")
        self.assertEqual(site_for_url("https://www.oliveyoung.co.kr/store/goods/getGoodsDetail.do?goodsNo=A000000184228"), "oliveyoung")
        self.assertIsNone(site_for_url("A000000184228"))
        self.assertIsNone(site_for_url("https://evil-sephora.com.example.net/x"))
        self.assertEqual(set(ADAPTERS), {"oliveyoung", "sephora", "ulta", "amazon"})

    def test_parse_ids(self):
        self.assertEqual(bare(Sephora).parse_id("https://www.sephora.com/product/stem-clinical-recovery-serum-P521628?skuId=2966935"), "P521628")
        self.assertEqual(Sephora.sku_from("https://www.sephora.com/product/x-P521628?skuId=2966935"), "2966935")
        self.assertEqual(bare(Ulta).parse_id("https://www.ulta.com/p/delikate-recovery-serum-pimprod2015716?sku=2566768"), "pimprod2015716")
        self.assertEqual(bare(Ulta).parse_id("https://www.ulta.com/p/old-xlsImpprod18731233?sku=1"), "xlsImpprod18731233")
        self.assertEqual(bare(Amazon).parse_id("https://www.amazon.com/IOPE-Stem/dp/B0GMRSG6YF?th=1"), "B0GMRSG6YF")
        self.assertEqual(bare(Amazon).parse_id("b0gmrsg6yf"), "B0GMRSG6YF")
        with self.assertRaises(ValueError):
            bare(Amazon).parse_id("https://www.amazon.com/s?k=iope")

    def test_cli_url_picks_site(self):
        from beautyscope import cli
        seen = {}
        args = build_parser().parse_args(["product", "https://www.amazon.com/dp/B0GMRSG6YF"])
        args.func = lambda a: seen.setdefault("site", a.site) and 0
        orig = cli.build_parser
        try:
            cli.build_parser = lambda: type("P", (), {"parse_args": lambda self, argv=None: args})()
            cli.main([])
        finally:
            cli.build_parser = orig
        self.assertEqual(seen["site"], "amazon")


class CommonTest(unittest.TestCase):
    def test_split_inci(self):
        inci, notes = split_inci(ING_TEXT)
        self.assertEqual(inci, INCI)
        self.assertEqual(len(notes), 3)
        self.assertTrue(notes[0].startswith("-PDRN"))

    def test_bazaarvoice(self):
        payload = {"TotalResults": 2, "Results": [
            {"Id": "111", "Title": "Love it", "ReviewText": "Skin feels calm.", "Rating": 5,
             "SubmissionTime": "2026-11-30T10:00:00.000+00:00", "UserNickname": "amy",
             "ContextDataValues": {"skinType": {"Value": "dry", "ValueLabel": "Dry"}},
             "Photos": [{"Sizes": {"large": {"Url": "https://photos/1.jpg"}}}], "TotalPositiveFeedbackCount": 3},
            {"Id": "110", "ReviewText": "ok", "Rating": 3, "SubmissionTime": "2026-10-01T10:00:00.000+00:00"}]}
        revs = bazaarvoice_reviews("sephora", "P521628", payload)
        self.assertEqual([r.review_id for r in revs], ["111", "110"])
        self.assertEqual(revs[0].date, "2026-11-30")
        self.assertEqual(revs[0].text, "Love it\nSkin feels calm.")
        self.assertIn("skinType=Dry", revs[0].skin_info)
        self.assertEqual(json.loads(revs[0].raw)["Photos"], ["https://photos/1.jpg"])
        kept, reached = keep_newer(revs, None, {"110"})
        self.assertEqual(([r.review_id for r in kept], reached), (["111"], True))

    def test_powerreviews(self):
        payload = {"results": [{"rollup": {"average_rating": 4.8, "review_count": 473}, "reviews": [
            {"review_id": 9, "details": {"headline": "Great", "comments": "Glowy", "nickname": "jo",
                                         "created_date": 1764500000000,
                                         "properties": [{"key": "skin_type", "label": "Skin Type", "value": ["Oily"]}]},
             "metrics": {"rating": 5, "helpful_votes": 2}}]}]}
        revs = powerreviews_reviews("ulta", "pimprod2015716", payload)
        self.assertEqual(len(revs), 1)
        self.assertEqual(revs[0].review_id, "9")
        self.assertEqual(revs[0].rating, 5.0)
        self.assertRegex(revs[0].date, r"^2025-11-30$")
        self.assertIn("Skin Type=Oily", revs[0].skin_info)

    def test_amazon_robot_check_is_blocked(self):
        page = "<html><head><title>Robot Check</title></head><body>Enter the characters you see below" \
               "<form action='/errors/validateCaptcha'></form></body></html>"
        self.assertIsNotNone(looks_like_challenge(200, page))


SEPHORA_HTML = """<html><head>
<script id="linkStore" type="text/json" data-comp="PageJSON">%s</script>
</head><body><nav aria-label="Breadcrumb"><a>Skincare</a><a>Treatments</a><a>Face Serums</a></nav>
<img src="https://www.sephora.com/productimages/sku/s2966935-main-zoom.jpg?imwidth=315">
</body></html>""" % json.dumps({"page": {"product": {
    "productId": "P521628", "rating": 4.6, "reviews": 322,
    "productDetails": {"displayName": "XMD Stem III Clinical Recovery Serum with PDRN H.A. Complex",
                       "brand": {"displayName": "IOPE"}, "longDescription": "<p>A recovery serum.</p>",
                       "suggestedUsage": "Apply after toner."},
    "parentCategory": {"displayName": "Face Serums", "parentCategory": {"displayName": "Treatments",
                       "parentCategory": {"displayName": "Skincare"}}},
    "currentSku": {"skuId": "2966935", "listPrice": "$59.00", "size": "1.01 oz/ 30 mL",
                   "ingredientDesc": ING_TEXT.replace("\n", "<br>"),
                   "skuImages": {"imageUrl": "/productimages/sku/s2966935-main-zoom.jpg"},
                   "alternateImages": [{"imageUrl": "/productimages/sku/s2966935-av-01-zoom.jpg"},
                                       {"imageUrl": "/productimages/sku/s2966935-av-02-zoom.jpg"}]}}}})


class SephoraTest(unittest.TestCase):
    def test_product(self):
        p = bare(Sephora).parse_product("P521628", SEPHORA_HTML, "2966935")
        self.assertEqual(p.brand, "IOPE")
        self.assertTrue(p.name.startswith("XMD Stem III"))
        self.assertEqual((p.price, p.review_count, p.rating), (59, 322, 4.6))
        self.assertEqual(p.category, "Skincare > Treatments > Face Serums")
        self.assertEqual(p.ingredients, INCI)
        self.assertEqual(len(p.extra["ingredient_highlights"]), 3)
        self.assertEqual(p.extra["gallery_images"], [
            "https://www.sephora.com/productimages/sku/s2966935-main-zoom.jpg",
            "https://www.sephora.com/productimages/sku/s2966935-av-01-zoom.jpg",
            "https://www.sephora.com/productimages/sku/s2966935-av-02-zoom.jpg"])
        self.assertEqual(p.notice[0]["items"]["Item"], "2966935")

    def test_gallery_from_plain_html(self):
        html = ('<img src="/productimages/sku/s2966935-av-02-zoom.jpg"><img src="/productimages/sku/s2966935-main-zoom.jpg">'
                '<img src="/productimages/sku/s2966935-av-01-zoom.jpg"><img src="/productimages/sku/s1111111-main-zoom.jpg">')
        urls = bare(Sephora).gallery_images(html, "2966935", {})
        self.assertEqual([u.rsplit("/", 1)[1] for u in urls],
                         ["s2966935-main-zoom.jpg", "s2966935-av-01-zoom.jpg", "s2966935-av-02-zoom.jpg"])


ULTA_HTML = """<html><head><script type="application/ld+json">%s</script></head><body>
<nav aria-label="breadcrumbs"><a>Home</a><a>Skin Care</a><a>Treatment &amp; Serums</a></nav>
<h1><a>Kate Somerville</a><span>DeliKate Recovery Serum</span></h1>
<h2>Summary</h2><p>Calms redness.</p>
<details><summary><h3>Details</h3></summary><div>A serum that soothes stressed skin fast.</div></details>
<details><summary><h3>How To Use</h3></summary><div>Apply twice daily to clean skin.</div></details>
<details><summary><h3>Ingredients</h3></summary><div>%s</div></details>
<img src="https://media.ulta.com/i/ulta/2566768?w=720"><img src="https://media.ulta.com/i/ulta/2566768_alt01?w=720">
<img src="https://media.ulta.com/i/ulta/9999999?w=200">
<script>window.prConfig={"merchantId":"123456","apiKey":"11111111-2222-3333-4444-555555555555"}</script>
</body></html>""" % (json.dumps({"@type": "Product", "name": "DeliKate Recovery Serum", "sku": "2566768",
                                  "brand": {"name": "Kate Somerville"},
                                  "offers": {"price": "99.00", "priceCurrency": "USD"},
                                  "aggregateRating": {"ratingValue": "4.8", "reviewCount": "473"}}), INCI)


class UltaTest(unittest.TestCase):
    def test_product(self):
        u = bare(Ulta)
        p = u.parse_product("pimprod2015716", ULTA_HTML, "2566768")
        self.assertEqual((p.brand, p.name, p.price, p.rating, p.review_count),
                         ("Kate Somerville", "DeliKate Recovery Serum", 99, 4.8, 473))
        self.assertEqual(p.category, "Skin Care > Treatment & Serums")
        self.assertEqual(p.ingredients, INCI)
        items = p.notice[0]["items"]
        self.assertIn("soothes", items["Details"])
        self.assertIn("twice daily", items["How To Use"])
        self.assertEqual([g.split("?")[0].rsplit("/", 1)[1] for g in p.extra["gallery_images"]], ["2566768", "2566768_alt01"])

    def test_review_keys_from_page(self):
        u = bare(Ulta)
        u._page_html = ULTA_HTML
        self.assertEqual(u._review_keys("pimprod2015716", "pimprod2015716"),
                         ("11111111-2222-3333-4444-555555555555", "123456"))

    def test_review_keys_missing(self):
        os.environ["BEAUTYSCOPE_DATA"] = tempfile.mkdtemp()     # 앞 테스트가 저장한 값 없이
        u = bare(Ulta)
        u._page_html = "<html></html>"
        with self.assertRaises(RuntimeError):
            u._review_keys("pimprod2015716", "pimprod2015716")


AMAZON_HTML = """<html><head><title>Amazon.com : IOPE XMD Stem III</title></head><body>
<div id="wayfinding-breadcrumbs_feature_div"><a>Beauty &amp; Personal Care</a><a>Skin Care</a><a>Serums</a></div>
<span id="productTitle">  IOPE XMD Stem III Clinical Recovery Serum, 1.01 fl. oz. </span>
<a id="bylineInfo">Visit the IOPE Store</a>
<div id="corePrice_feature_div"><span class="a-price"><span class="a-offscreen">$59.00</span></span></div>
<span id="acrPopover" title="4.6 out of 5 stars"></span><span id="acrCustomerReviewText">1,234 ratings</span>
<img id="landingImage" src="https://m.media-amazon.com/images/I/main._AC_SX466_.jpg">
<script>var data = {'colorImages': { 'initial': [{"hiRes":"https://m.media-amazon.com/images/I/A1._AC_SL1500_.jpg","large":"https://m.media-amazon.com/images/I/A1._AC_.jpg"},{"hiRes":null,"large":"https://m.media-amazon.com/images/I/A2._AC_.jpg"}]},
'colorToAsin': {}};</script>
<div id="feature-bullets"><ul><li>PDRN and hyaluronic acid recovery serum</li><li>Make sure this fits by entering your model number.</li></ul></div>
<div id="aplus_feature_div"><div class="aplus-v2"><img src="https://m.media-amazon.com/images/G/01/x-locale/common/grey-pixel.gif" data-src="https://m.media-amazon.com/images/S/aplus-media/a1.jpg">
<img data-src="https://m.media-amazon.com/images/S/aplus-media/a2.jpg" src="https://m.media-amazon.com/images/G/01/x-locale/common/grey-pixel.gif"></div></div>
<div id="important-information"><div class="a-section content"><h4>Ingredients</h4><p>%s</p></div>
<div class="a-section content"><h4>Directions</h4><p>Apply 2-3 drops.</p></div></div>
<div id="detailBullets_feature_div"><ul><li><span class="a-text-bold">Item Form ‏ : ‎</span><span>Liquid</span></li></ul></div>
<div data-hook="review" id="R1ABC"><span class="a-profile-name">Mina</span>
<i data-hook="review-star-rating"><span class="a-icon-alt">5.0 out of 5 stars</span></i>
<a data-hook="review-title"><span>5.0 out of 5 stars</span> <span>Calm skin</span></a>
<span data-hook="review-date">Reviewed in the United States on March 3, 2026</span>
<span data-hook="format-strip">Size: 1.01 Fl Oz</span><span data-hook="avp-badge">Verified Purchase</span>
<span data-hook="review-body"><span>Redness went down in a week.</span></span>
<span data-hook="helpful-vote-statement">12 people found this helpful</span></div>
<div data-hook="review" id="R2DEF"><span class="a-profile-name">Lee</span>
<i data-hook="review-star-rating"><span class="a-icon-alt">3.0 out of 5 stars</span></i>
<a data-hook="review-title"><span>Okay</span></a>
<span data-hook="review-date">Reviewed in the United States on January 15, 2026</span>
<span data-hook="review-body"><span>Sticky.</span></span>
<span data-hook="helpful-vote-statement">One person found this helpful</span></div>
</body></html>""" % INCI


class OliveYoungRatingTest(unittest.TestCase):
    def test_fill_rating_from_search(self):
        oy = bare(OliveYoung)
        oy.search = lambda q, limit=24: [Product(site="oliveyoung", product_id="A1", url="", rating=4.8, review_count=99),
                                         Product(site="oliveyoung", product_id="A2", url="", rating=4.1, review_count=5)]
        p = Product(site="oliveyoung", product_id="A2", url="", name="[어워즈] 달바 선크림 50ml")
        oy.fill_rating(p)
        self.assertEqual((p.rating, p.review_count), (4.1, 5))
        miss = Product(site="oliveyoung", product_id="A9", url="", name="없는 상품")
        oy.fill_rating(miss)
        self.assertIsNone(miss.rating)


class AmazonTest(unittest.TestCase):
    def test_search_card_with_brand_heading(self):
        html = """<div data-component-type="s-search-result" data-asin="B09VPH7RJ3">
          <h2 class="a-size-mini s-line-clamp-1"><span>Sulwhasoo</span></h2>
          <a><h2 class="a-size-base-plus a-spacing-none a-color-base a-text-normal" aria-label="First Care Activating Serum VI">
            <span>First Care Activating Serum VI</span></h2></a>
          <span class="a-price"><span class="a-offscreen">$89.00</span></span></div>
        <div data-component-type="s-search-result" data-asin="B097S283CV">
          <h2 class="a-size-mini s-line-clamp-1"><span>Donginbi</span></h2>
          <h2 class="a-size-base-plus a-text-normal" aria-label="Sponsored Ad - Red Ginseng Essence"><span>Red Ginseng Essence</span></h2></div>
        <div data-component-type="s-search-result" data-asin="B000OLD001"><h2><a><span>Old Layout Cream</span></a></h2></div>"""
        a, b, c = bare(Amazon).parse_search(html)
        self.assertEqual((a.name, a.brand, a.price), ("First Care Activating Serum VI", "Sulwhasoo", 89.0))
        self.assertNotIn("sponsored", a.extra)
        self.assertEqual((b.name, b.brand, b.extra.get("sponsored")), ("Red Ginseng Essence", "Donginbi", True))
        self.assertEqual((c.name, c.brand), ("Old Layout Cream", ""))

    def test_product(self):
        p = bare(Amazon).parse_product("B0GMRSG6YF", AMAZON_HTML)
        self.assertEqual(p.name, "IOPE XMD Stem III Clinical Recovery Serum, 1.01 fl. oz.")
        self.assertEqual((p.brand, p.price, p.rating, p.review_count), ("IOPE", 59, 4.6, 1234))
        self.assertEqual(p.category, "Beauty & Personal Care > Skin Care > Serums")
        self.assertEqual(p.extra["gallery_images"], ["https://m.media-amazon.com/images/I/A1._AC_SL1500_.jpg",
                                                     "https://m.media-amazon.com/images/I/A2._AC_.jpg"])
        self.assertEqual(p.detail_images, ["https://m.media-amazon.com/images/S/aplus-media/a1.jpg",
                                           "https://m.media-amazon.com/images/S/aplus-media/a2.jpg"])
        self.assertEqual(p.ingredients, INCI)
        items = p.notice[0]["items"]
        self.assertEqual(items["About this item"], "PDRN and hyaluronic acid recovery serum")
        self.assertEqual(items["Directions"], "Apply 2-3 drops.")
        self.assertEqual(items["Item Form"], "Liquid")

    def _ing(self, body: str):
        html = ('<html><body><span id="productTitle">Test Serum</span>'
                '<div id="corePrice_feature_div"><span class="a-offscreen">$10.00</span></div>' + body + '</body></html>')
        return bare(Amazon).parse_product("B000TEST01", html)

    def test_ingredients_from_quick_view_copy(self):
        # 2026-12-13 맥에서 받은 페이지처럼 아래 칸(#important-information)은 없고 위쪽 빠른 보기 사본만 있을 때
        p = self._ing('<div id="pqv-important-information" data-target="#importantInformation_feature_div">'
                      '<h2>Important Information</h2><h3>Ingredients</h3><p>' + INCI + '</p>'
                      '<h3>Directions</h3><p>Apply at night.</p></div>')
        self.assertEqual(p.ingredients, INCI)
        self.assertEqual(p.extra["ingredients_source"], "important information")
        self.assertEqual(p.notice[0]["items"]["Directions"], "Apply at night.")
        self.assertNotIn("ingredients_missing", p.extra)

    def test_ingredients_from_spec_table_row(self):
        p = self._ing('<div id="voyager-ns-desktop-side-sheet-content"><h1>Materials &amp; Care</h1>'
                      '<table class="a-keyvalue prodDetTable"><tr><th class="prodDetSectionEntry"> Ingredients </th>'
                      '<td class="prodDetAttrValue"> ' + INCI + ' </td></tr></table></div>')
        self.assertEqual(p.ingredients, INCI)
        self.assertEqual(p.extra["ingredients_source"], "product details")

    def test_short_active_ingredients_is_not_full_list(self):
        # IOPE 페이지: 판매자가 채운 'Active Ingredients: Retinol' 한 줄, 핵심 성분 소개 글만 있음 → 전성분 없음
        p = self._ing('<table class="prodDetTable"><tr><th> Active Ingredients </th><td> Retinol </td></tr></table>'
                      '<div id="feature-bullets"><ul><li>Key Ingredients: PDRN, Hyaluronic Acid, Allantoin, Ceramide NP,'
                      ' Panthenol, Niacinamide</li></ul></div>'
                      '<div id="aplus_feature_div"><img alt="Full ingredients list" data-src="https://m.media-amazon.com/images/S/aplus-media/ing.jpg">'
                      '<img alt="How to use" data-src="https://m.media-amazon.com/images/S/aplus-media/use.jpg"></div>')
        self.assertEqual(p.ingredients, "")
        self.assertTrue(p.extra["ingredients_missing"])
        self.assertEqual(p.extra["active_ingredients"], "Retinol")
        self.assertEqual(p.extra["ingredient_image_hints"], ["https://m.media-amazon.com/images/S/aplus-media/ing.jpg"])

    def test_otc_active_and_inactive(self):
        p = self._ing('<div id="important-information"><div class="a-section content"><h4>Active Ingredients</h4>'
                      '<p>Zinc Oxide 20%</p></div><div class="a-section content"><h4>Inactive Ingredients</h4>'
                      '<p>Water, Caprylic/Capric Triglyceride, Glycerin, Butyloctyl Salicylate, Cetearyl Alcohol, Tocopherol</p></div></div>')
        self.assertEqual(p.ingredients, "[Active] Zinc Oxide 20%\n[Inactive] Water, Caprylic/Capric Triglyceride, "
                                        "Glycerin, Butyloctyl Salicylate, Cetearyl Alcohol, Tocopherol")
        from beautyscope.analyze import split_ingredients
        rows = split_ingredients(p.ingredients)
        self.assertEqual((rows[0]["section"], rows[0]["ingredient"]), ("Active", "Zinc Oxide 20%"))
        self.assertEqual((rows[1]["section"], rows[1]["ingredient"], len(rows)), ("Inactive", "Water", 7))

    def test_ingredients_written_in_bullets_or_description(self):
        p = self._ing('<div id="feature-bullets"><ul><li>Gentle daily toner.</li>'
                      '<li>INGREDIENTS: ' + INCI + ' Directions: pat into skin.</li></ul></div>')
        self.assertEqual(p.ingredients, INCI)
        self.assertEqual(p.extra["ingredients_source"], "about this item")
        p = self._ing('<div id="productDescription"><p>Calming toner. Full Ingredients List: ' + INCI + '</p></div>')
        self.assertEqual(p.extra["ingredients_source"], "product description")
        self.assertEqual(p.ingredients, INCI)

    def test_ingredients_in_aplus_text_and_review_ignored(self):
        p = self._ing('<div data-hook="review"><span>Ingredients: water, glycerin, alcohol, fragrance, dye, oil</span></div>'
                      '<div id="aplus_feature_div"><div class="aplus-v2"><h3>What\'s inside</h3>'
                      '<p>Ingredients: ' + INCI + '</p></div></div>')
        self.assertEqual(p.ingredients, INCI)
        self.assertEqual(p.extra["ingredients_source"], "A+ text")

    def test_reviews(self):
        revs = bare(Amazon).parse_reviews("B0GMRSG6YF", AMAZON_HTML)
        self.assertEqual([r.review_id for r in revs], ["R1ABC", "R2DEF"])
        r = revs[0]
        self.assertEqual((r.rating, r.date, r.author, r.helpful), (5.0, "2026-03-03", "Mina", 12))
        self.assertEqual(r.text, "Calm skin\nRedness went down in a week.")
        self.assertEqual(r.option, "Size: 1.01 Fl Oz")
        self.assertTrue(json.loads(r.raw)["verified"])
        self.assertEqual(revs[1].helpful, 1)

    def test_reviews_skip_known(self):
        a = bare(Amazon)
        a._page = ("B0GMRSG6YF", AMAZON_HTML)
        got = a.reviews("B0GMRSG6YF", known_ids={"R1ABC"})
        self.assertEqual([r.review_id for r in got], ["R2DEF"])
        got = a.reviews("B0GMRSG6YF", since="2026-02-01")
        self.assertEqual([r.review_id for r in got], ["R1ABC"])

    def test_helpers(self):
        self.assertEqual(_amazon_date("Reviewed in the United Kingdom on 3 March 2026"), "2026-03-03")
        self.assertEqual(_helpful("2,345 people found this helpful"), 2345)


class SelfFindTest(unittest.TestCase):
    """2026-12-13 맥 결과로 고친 것들: 열쇠 스스로 찾기·저장, 평점 글자, 아마존 통화, 202 작은 페이지."""

    def setUp(self):
        os.environ["BEAUTYSCOPE_DATA"] = tempfile.mkdtemp()

    def test_site_keys_saved_and_reused(self):
        from beautyscope.sites.common import load_site_keys, save_site_keys
        self.assertEqual(load_site_keys("sephora"), {})
        save_site_keys("sephora", {"bv_passkey": "abcdefghijklmnopqrstuvwxyz0123"})
        s = bare(Sephora)
        self.assertEqual(s.review_key("P521628", use_browser=False), "abcdefghijklmnopqrstuvwxyz0123")

    def test_passkey_from_request_url_and_script(self):
        from beautyscope.sites.sephora import _passkey
        url = "https://api.bazaarvoice.com/data/reviews.json?Filter=ProductId%3AP521628&passkey=AbCdEf0123456789xyzXYZ12&apiversion=5.4"
        self.assertEqual(_passkey(url), "AbCdEf0123456789xyzXYZ12")
        self.assertEqual(_passkey('{"bv":{"passkey":"AbCdEf0123456789xyzXYZ12"}}'), "AbCdEf0123456789xyzXYZ12")

    def test_sephora_scripts_are_searched(self):
        s = bare(Sephora)
        html = ('<html><script src="/js/ufe/main.js"></script>'
                '<script src="https://apps.bazaarvoice.com/deployments/sephora/main_site/production/en_US/bv.js"></script></html>')
        asked = []

        class H:
            def get(self, url, **kw):
                asked.append(url)
                body = 'config={reviews:{passkey:"Zz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2"}}' if "bazaarvoice" in url else "nothing"
                return type("R", (), {"text": body})()
        s.http = H()
        s._page = ("P521628", html)
        self.assertEqual(s.review_key("P521628", use_browser=False), "Zz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2")
        self.assertTrue(asked[0].startswith("https://apps.bazaarvoice.com"))
        from beautyscope.sites.common import load_site_keys
        self.assertEqual(load_site_keys("sephora")["bv_passkey"], "Zz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2")

    def test_sephora_rating_from_text(self):
        html = SEPHORA_HTML.replace('"rating": 4.6, "reviews": 322, ', "").replace(
            "</nav>", "</nav><div>4.6 out of 5 stars</div><span>322 Reviews</span>")
        p = bare(Sephora).parse_product("P521628", html, "2966935")
        self.assertEqual((p.rating, p.review_count), (4.6, 322))

    def test_amazon_currency(self):
        from beautyscope.sites.amazon import currency_of
        self.assertEqual(currency_of("KRW 77,941"), "KRW")
        self.assertEqual(currency_of("₩77,941"), "KRW")
        self.assertEqual(currency_of("$59.00"), "USD")
        html = AMAZON_HTML.replace('<span class="a-offscreen">$59.00</span>', '<span class="a-offscreen">KRW 77,941</span>')
        p = bare(Amazon).parse_product("B0GMRSG6YF", html)
        self.assertEqual((p.price, p.currency, p.extra["price_text"]), (77941, "KRW", "KRW 77,941"))
        p = bare(Amazon).parse_product("B0GMRSG6YF", AMAZON_HTML)
        self.assertEqual((p.price, p.currency), (59, "USD"))

    def test_http_202_small_page_is_suspect(self):
        from beautyscope.blocking import thin_page_reason
        self.assertIn("202", thin_page_reason(202, "<html>" + "x" * 2000 + "</html>"))
        self.assertIsNone(looks_like_challenge(202, "<html>" + "x" * 2000 + "</html>"))


class LatestMacFixTest(unittest.TestCase):
    """2026-12-13 두 번째 맥 결과 반영: 세포라 열쇠 위치, 아마존 로그인 없이 보이는 리뷰 정보."""

    def test_sephora_token_from_old_code_location(self):
        from beautyscope.sites.sephora import _passkey
        html = 'x "bvApi_rwdRating_desktop_read":{"host":"api.bazaarvoice.com","token":"caXyZ123abc456DEF789ghi"} y'
        self.assertEqual(_passkey(html), "caXyZ123abc456DEF789ghi")
        html2 = '"bvApi_rwdRating_mWeb_read":{"token":"mwebTOKEN1234567890abc"}'
        self.assertEqual(_passkey(html2), "mwebTOKEN1234567890abc")

    def test_amazon_insights_without_sign_in(self):
        from bs4 import BeautifulSoup
        html = """<html><body>
        <a aria-label="68 percent of reviews have 5 stars"></a>
        <a aria-label="5 percent of reviews have 1 star"></a>
        <div data-cel-widget="cr-product-insights-detail-page">
          <p data-testid="overall-summary">Customers find it moisturizing.</p>
          <div data-testid="bottomsheet-content-moisturizing">
            <span data-testid="mentions-inline">14 customers mention moisturizing, 12 positive, 2 negative</span>
            <p data-testid="aspect-summary">Very hydrating.</p>
            <div>"Keeps my skin soft all day <a aria-label="Read more of this review" href="/portal/customer-reviews/srp/-/R1TDU2OL2KRYDT">Read more</a></div>
          </div>
        </div>
        <h3>Sign in to see customer reviews</h3></body></html>"""
        out = Amazon.review_insights(BeautifulSoup(html, "html.parser"))
        self.assertEqual(out["star_histogram"], {"5": 68, "1": 5})
        self.assertEqual(out["customers_say"], "Customers find it moisturizing.")
        asp = out["review_aspects"][0]
        self.assertEqual((asp["aspect"], asp["mentions"], asp["positive"], asp["negative"]), ("moisturizing", 14, 12, 2))
        self.assertEqual(asp["quotes"][0]["review_id"], "R1TDU2OL2KRYDT")
        self.assertIn("Keeps my skin soft", asp["quotes"][0]["text"])
        self.assertTrue(out["reviews_need_sign_in"])


class UltaIngredientsTest(unittest.TestCase):
    def test_error_page_is_not_read_as_product(self):
        ulta = bare(Ulta)

        class R:
            text = ('<html><head><title>Ulta Beauty</title></head><body><h1>We can’t load this page right now.</h1>'
                    '<script>{"@type":"Product","name":"Recommended"}</script></body></html>')   # 추천 상품 데이터가 섞여 있다

        class Http:
            def get(self, *a, **k): return R()

        ulta.http = Http()
        with self.assertRaises(RuntimeError):
            ulta.product("https://www.ulta.com/p/pdrn-pink-peptide-serum-pimprod2053536?sku=2645357")

    def test_property_ingredients_rejoins_split_numbers(self):
        html = ('{"@type":"PropertyValue","name":"Skin Type","value":["Dry","Oily"]},'
                '{"@type":"PropertyValue","name":"Product Ingredients","value":["Water"," Glycerin"," 1","2-Hexanediol"," Niacinamide"]}')
        self.assertEqual(property_ingredients(html), "Water, Glycerin, 1,2-Hexanediol, Niacinamide")
        self.assertEqual(property_ingredients("<html></html>"), "")


class SephoraBalancedReviewsTest(unittest.TestCase):
    """세포라도 도움순·낮은 별점순·최신순을 나눠 받는다(Bazaarvoice Sort)."""

    def make(self, by_sort):
        sephora = bare(Sephora)
        calls = []

        class Resp:
            def __init__(self, payload): self.payload = payload
            def json(self): return self.payload

        class Http:
            def get(self, url, params=None, **kw):
                calls.append((params["Sort"], int(params["Offset"]), int(params["Limit"])))
                rows = by_sort[params["Sort"]][int(params["Offset"]):int(params["Offset"]) + int(params["Limit"])]
                return Resp({"Results": rows, "TotalResults": 99})

        sephora.http = Http()
        sephora.review_key = lambda *a, **k: "key"
        return sephora, calls

    @staticmethod
    def rv(i, rating, date):
        return {"Id": str(i), "Rating": rating, "SubmissionTime": f"{date}T00:00:00", "ReviewText": f"text {i}"}

    def test_balanced_splits_by_sort_and_skips_duplicates(self):
        useful = [self.rv(i, 5, "2026-11-01") for i in range(1, 7)]
        low = [self.rv(1, 5, "2026-11-01")] + [self.rv(i, 1, "2026-10-01") for i in range(20, 26)]   # 1번은 겹침
        latest = [self.rv(i, 4, f"2026-12-{10 - i % 9:02d}") for i in range(30, 36)]
        s, calls = self.make({"Helpfulness:desc": useful, "Rating:asc": low, "SubmissionTime:desc": latest})
        got = s.reviews("P521628", max_reviews=10, sort="balanced")
        ids = [r.review_id for r in got]
        self.assertEqual(len(ids), len(set(ids)))                              # 겹친 리뷰는 한 번만
        self.assertEqual(ids[:4], ["1", "2", "3", "4"])                        # 도움순 4
        self.assertEqual(ids[4:8], ["20", "21", "22", "23"])                  # 낮은 별점순 4 (겹친 1번 건너뜀)
        self.assertEqual(len(ids[8:]), 2)                                      # 최신순 2
        self.assertEqual({c[0] for c in calls}, {"Helpfulness:desc", "Rating:asc", "SubmissionTime:desc"})
        self.assertIn("낮은 별점순 4", s.last_review_stop)

    def test_latest_stops_at_known_review(self):
        latest = [self.rv(i, 4, "2026-12-01") for i in range(1, 6)]
        s, _ = self.make({"SubmissionTime:desc": latest})
        got = s.reviews("P521628", max_reviews=10, sort="latest", known_ids={"3"})
        self.assertEqual([r.review_id for r in got], ["1", "2"])


class SephoraCarouselTest(unittest.TestCase):
    """예전 수집기의 캐러셀 사진(main, av-01 …)과 영상 주소를 HTTP 로 받은 페이지에서 모은다."""

    def test_gallery_union_and_videos(self):
        sp = bare(Sephora)
        cur = {"skuImages": {"imageUrl": "/productimages/sku/s2966935-main-zoom.jpg"},
               "alternateImages": [{"imageUrl": "/productimages/sku/s2966935-av-01-zoom.jpg"}]}
        html = ('<img src="/productimages/sku/s2966935-av-03-hero-300.jpg">'
                '{"x":"https:\\/\\/www.sephora.com\\/productimages\\/sku\\/s2966935-av-02-zoom.jpg"}'
                '<img src="/productimages/sku/s2966935+sw.jpg"><img src="/productimages/sku/s1111111-av-05-zoom.jpg">'
                '{"videoUrl":"https:\\/\\/cdn.example.com\\/v\\/stem.mp4"}')
        g = sp.gallery_images(html, "2966935", cur)
        self.assertEqual([u.rsplit("/", 1)[1] for u in g],
                         ["s2966935-main-zoom.jpg", "s2966935-av-01-zoom.jpg", "s2966935-av-02-zoom.jpg", "s2966935-av-03-zoom.jpg"])
        self.assertEqual(Sephora.videos(html), ["https://cdn.example.com/v/stem.mp4"])

    def test_sephora_product_video_ids(self):
        # 실제 상품 페이지의 productVideos 형식: videoUrl 은 sephora.com/<영상 ID>
        html = ('{"productVideos":[{"filePath":"6393036953112","videoUrl":"https://www.sephora.com/6393036953112"},'
                '{"filePath":"6393560326112","videoUrl":"https://www.sephora.com/6393560326112"}]}'
                '<a href="https://www.sephora.com/product/x">not a video</a>')
        # Brightcove 주소가 페이지에 없으면 계정 번호 기본값으로 플레이어 주소를 만든다
        bc = "https://players.brightcove.net/6072792324001/default_default/index.html?videoId="
        self.assertEqual(Sephora.videos(html), [bc + "6393036953112", bc + "6393560326112"])
        self.assertEqual(Sephora.video_ids(Sephora.videos(html)), ["6393036953112", "6393560326112"])

    def test_sephora_video_same_id_listed_once(self):
        # 같은 영상(ID 6393560326112)이 productVideos 와 Brightcove 플레이어 주소로 두 번 나와도 한 번만 저장
        html = ('{"productVideos":[{"videoUrl":"https://www.sephora.com/6393560326112"}],'
                '"embedUrl":"http://players.brightcove.net/6072792324001/default_default/index.html?videoId=6393560326112"}')
        self.assertEqual(Sephora.videos(html), [
            "https://players.brightcove.net/6072792324001/default_default/index.html?videoId=6393560326112"])

    def test_sephora_video_addresses_all_brightcove(self):
        # 사용자 맥 결과처럼 첫 영상은 세포라 주소만, 둘째 영상은 Brightcove 주소가 먼저 나와도 둘 다 Brightcove 형식으로
        html = ('{"videoUrl":"https://www.sephora.com/6393036953112"}'
                '<iframe src="http://players.brightcove.net/6072792324001/default_default/index.html?videoId=6393560326112"></iframe>'
                '{"videoUrl":"https://www.sephora.com/6393560326112"}')
        bc = "https://players.brightcove.net/6072792324001/default_default/index.html?videoId="
        self.assertEqual(Sephora.videos(html), [bc + "6393036953112", bc + "6393560326112"])


class GalleryDownloadTest(unittest.TestCase):
    def test_collect_gallery_without_merge(self):
        from beautyscope import images

        class FakeFetcher:
            def __init__(self):
                self.urls = []

            def request(self, method, url, **kw):
                self.urls.append(url)
                return type("R", (), {"status": 200, "content": b"\xff\xd8jpg", "headers": {"Content-Type": "image/jpeg"}})()

        f = FakeFetcher()
        root = Path(tempfile.mkdtemp())
        row = {"product_id": "P521628", "name": "x", "detail_images": [],
               "extra": {"gallery_images": ["https://a/1.jpg", "https://a/2.jpg"]}}
        m = images.collect(f, "sephora", row, root)
        self.assertEqual([g["file"] for g in m["gallery"]], ["gallery/001.jpg", "gallery/002.jpg"])
        self.assertEqual(m["merged"], [])
        self.assertTrue((root / "sephora" / "P521628" / "gallery" / "002.jpg").exists())
        manifest = json.loads((root / "sephora" / "P521628" / "images.json").read_text())
        self.assertEqual(len(manifest["gallery"]), 2)


if __name__ == "__main__":
    unittest.main()
