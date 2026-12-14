"""상세 이미지를 AI 에 보낼 때 자르는 자리: 섹션 경계 → 여백 → 그냥 자르기."""
import random
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from beautyscope import ai


def _text_band(img, top, bottom, color=(0, 0, 0)):
    """글자처럼 흩어진 점으로 채운 띠 (여백 행이 생기지 않게 줄마다 점을 찍는다)."""
    d = ImageDraw.Draw(img)
    rnd = random.Random(top)
    for y in range(top, bottom):
        for _ in range(12):
            x = rnd.randrange(0, img.width - 6)
            d.line((x, y, x + 5, y), fill=color)


class FindCutTest(unittest.TestCase):
    def test_prefers_section_boundary(self):
        img = Image.new("RGB", (600, 2400), "white")
        ImageDraw.Draw(img).rectangle((0, 1400, 600, 2400), fill=(230, 120, 160))
        _text_band(img, 0, 1400)
        _text_band(img, 1400, 2400, color=(255, 255, 255))
        cut, why = ai.find_cut(img, 1000, 2000)
        self.assertEqual(why, "section")
        self.assertEqual(cut, 1400)

    def test_falls_back_to_blank_gap(self):
        img = Image.new("RGB", (600, 2400), "white")
        _text_band(img, 0, 1700)
        _text_band(img, 1740, 2400)
        cut, why = ai.find_cut(img, 1000, 2000)
        self.assertEqual(why, "blank")
        self.assertTrue(1700 <= cut <= 1740, cut)

    def test_hard_cut_when_nothing_found(self):
        img = Image.new("RGB", (600, 2400), "white")
        _text_band(img, 0, 2400)
        self.assertEqual(ai.find_cut(img, 1000, 2000), (2000, "hard"))


class ImageChunksTest(unittest.TestCase):
    def test_chunks_stay_under_limit_and_cover_everything(self):
        with tempfile.TemporaryDirectory() as d:
            files = []
            for i, color in enumerate([(255, 255, 255), (240, 200, 210), (200, 230, 255), (255, 255, 255)]):
                im = Image.new("RGB", (860, 1500), color)
                _text_band(im, 100, 1400)
                f = Path(d) / f"{i:03d}.jpg"
                im.save(f)
                files.append(f)
            stats = {}
            chunks = list(ai.image_chunks(files, width=1000, max_height=2000, overlap=120, limit=50, stats=stats))
        self.assertTrue(all(c.height <= 2000 for c in chunks))
        self.assertEqual(stats.get("hard", 0), 0)              # 조각 경계의 배경색 차이나 여백에서 잘림
        self.assertEqual(sum(c.height for c in chunks), 6000)  # 겹치지 않고 빠짐없이


if __name__ == "__main__":
    unittest.main()


class AnalyzeBothSourcesTest(unittest.TestCase):
    def test_gallery_and_detail_are_analysed_together(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "pieces").mkdir()
            (folder / "gallery").mkdir()
            Image.new("RGB", (800, 1500), "white").save(folder / "pieces" / "001.jpg")
            for i in range(3):
                Image.new("RGB", (1000, 1000), (200, 50 * i, 50)).save(folder / "gallery" / f"{i:03d}.jpg")
            (folder / "images.json").write_text(json.dumps({
                "pieces": [{"file": "pieces/001.jpg"}],
                "gallery": [{"file": f"gallery/{i:03d}.jpg"} for i in range(3)]}), encoding="utf-8")
            seen = []

            def chat(messages, max_tokens=4000):
                seen.append(sum(1 for c in messages[0]["content"] if isinstance(c, dict) and c.get("type") == "image_url"))
                return "## 1. 슬라이드 제목\n제목"

            conf = ai.AIConfig(base_url="x", model="m", images_per_call=6)
            _, meta = ai.analyze_images(chat, conf, {"name": "세럼"}, folder, "지시문")
        self.assertEqual(meta["source"], "gallery+detail")
        self.assertEqual((meta["photos"], meta["chunks"]), (3, 4))       # 사진 3장 + 상세 1장
        self.assertEqual(seen, [4])

    def test_gallery_only(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "gallery").mkdir()
            Image.new("RGB", (900, 900), "white").save(folder / "gallery" / "001.jpg")
            (folder / "images.json").write_text(json.dumps({"pieces": [], "gallery": [{"file": "gallery/001.jpg"}]}))
            _, meta = ai.analyze_images(lambda m, max_tokens=4000: "ok", ai.AIConfig(base_url="x", model="m"),
                                        {}, folder, "지시문")
        self.assertEqual((meta["source"], meta["chunks"]), ("gallery", 1))


class ProductInfoContextTest(unittest.TestCase):
    PRODUCT = {
        "name": "세럼", "ingredients": "정제수, 글리세린",
        "notice": [{"title": "화장품", "items": {
            "사용방법": "적당량을 바른다", "화장품법에 따라 기재해야 하는 모든 성분": "정제수, 글리세린",
            "소비자상담 전화번호": "080-000", "기능성 화장품 식품의약품안전처 심사필 여부": "미백 기능성",
            "화장품제조업자,화장품책임판매업자": "코스맥스"}},
            {"title": "Sephora", "items": {"About the Product": "Clinically shown to firm", "Ingredients": "Water",
                                            "Item": "123"}}],
        "extra": {"highlights": ["Vegan", "Clean"], "description_text": "", "sku": "9"}}

    def test_info_keeps_useful_and_drops_noise(self):
        text = ai.product_info_text(self.PRODUCT)
        for want in ("사용방법", "미백 기능성", "코스맥스", "Clinically shown to firm", "하이라이트: Vegan / Clean"):
            self.assertIn(want, text)
        for drop in ("080-000", "모든 성분", "Ingredients", "Item", "sku"):
            self.assertNotIn(drop, text)

    def test_info_goes_into_analysis(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "gallery").mkdir()
            Image.new("RGB", (900, 900), "white").save(folder / "gallery" / "001.jpg")
            (folder / "images.json").write_text(json.dumps({"pieces": [], "gallery": [{"file": "gallery/001.jpg"}]}))
            sent = []
            ai.analyze_images(lambda m, max_tokens=4000: sent.append(m) or "ok", ai.AIConfig(base_url="x", model="m"),
                              self.PRODUCT, folder, "지시문")
        text = sent[0][0]["content"][0]["text"]
        self.assertIn("[상품 정보]", text)
        self.assertIn("Clinically shown to firm", text)
        self.assertIn("[전성분]\n정제수, 글리세린", text)
