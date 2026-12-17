"""커미티 PPT 초안: 가짜 양식(칸 이름만 회사 양식과 같음)에 분석 결과를 채운다. 회사 양식 파일은 저장소에 없다."""
import io
import tempfile
import unittest
from pathlib import Path

from pptx import Presentation
from pptx.util import Cm, Pt
from PIL import Image

from beautyscope import slides

IMAGE_MD = """## 1. 슬라이드 제목
[출시 ?] 묶음 세트 2종 (10,000 KRW / 24ml)

## 2. 핵심 이미지 (상단 띠, 2줄)
브랜드의 핵심 이미지: 성분에 진심
고순도 원료를 앞세움

## 3. 인사이트 (한 줄)
**알파**
인사이트 : 알파 인사이트 문장
**베타**
인사이트 : 베타 인사이트 문장

## 4. 제형 성분 분석 (좌측 칸)
**알파 진정 마스크**
진정은 빠르게
● 제형 타입 추정: 수계 젤
● 핵심 성분: 알파 50 PPM
**베타 보습 마스크**
보습은 오래
● 제형 타입 추정: O/W 에멀전

## 5. 기술 소통 특징 (우측 칸, 효능·소재)
**알파 진정 마스크**
● 알파 임상 108% 개선
**베타 보습 마스크**
● 베타 임상 120% 개선
**브랜드 공통**
● 비건 인증

## 6. 부록: 임상·효능 수치 전체
- 알파 108%
"""

REVIEW_MD = """## 슬라이드 요약 (우측 칸)
● 체감 리뷰 40개: 촉촉함 호평
● 소수: 유분감

## 긍정 체감
"""

PRODUCT = {"site": "oliveyoung", "product_id": "A1", "brand": "브랜드", "name": "묶음 세트 2종",
           "ingredients": "[알파 진정 마스크] 정제수, 알파, 카보머\n[베타 보습 마스크] 정제수, 베타, 세라마이드엔피"}


def make_template(path: Path) -> None:
    """회사 양식처럼: 표지 + 제품 예시 2장. 3번째 슬라이드에 칸 이름을 맞추고 큰 예시 사진과 작은 아이콘을 둔다."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Cm(33.9), Cm(19.1)
    layout = prs.slide_layouts[6]
    for _ in range(3):
        prs.slides.add_slide(layout)
    s = prs.slides[2]
    boxes = {"제목 2": (0.5, 0.3, 29, 1.2), "TextBox 6": (6, 1.8, 26, 1.9), "TextBox 31": (7, 4, 25, 1.6),
             "직사각형 37": (0.5, 5.9, 19, 1), "직사각형 44": (0.5, 7, 19, 11), "직사각형 39": (20, 5.9, 13, 1),
             "직사각형 34": (20, 7.2, 13, 10.7), "직사각형 3": (0.5, 1.7, 5.9, 4.0)}
    for name, (x, y, w, h) in boxes.items():
        tb = s.shapes.add_textbox(Cm(x), Cm(y), Cm(w), Cm(h))
        tb.name = name
        tb.text_frame.text = "예시 글"
        tb.text_frame.add_paragraph().text = "둘째 예시"
        tb.text_frame.paragraphs[0].runs[0].font.size = Pt(11)
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), "red").save(buf, "PNG")
    buf.seek(0)
    s.shapes.add_picture(buf, Cm(2), Cm(2), Cm(3), Cm(3)).name = "예시 사진"
    buf.seek(0)
    s.shapes.add_picture(buf, Cm(6), Cm(4), Cm(1), Cm(1)).name = "아이콘"
    prs.save(path)


class SlidesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tpl = Path(self.tmp.name) / "committee.pptx"
        make_template(self.tpl)

    def tearDown(self):
        self.tmp.cleanup()

    def texts(self, slide) -> dict:
        return {sh.name: sh.text_frame.text for sh in slide.shapes if sh.has_text_frame}

    def test_one_slide_per_product_with_its_own_lines(self):
        prs = Presentation(io.BytesIO(slides.build_pptx(self.tpl, PRODUCT, IMAGE_MD, REVIEW_MD)))
        self.assertEqual(len(prs.slides), 2)                       # 표지·예시 슬라이드는 빠지고 제품 2장
        a, b = (self.texts(s) for s in prs.slides)
        self.assertEqual(a["제목 2"], "[출시 ?] 알파 진정 마스크 (10,000 KRW / 24ml)")
        self.assertEqual(a["TextBox 31"], "인사이트 : 알파 인사이트 문장")
        self.assertEqual(b["TextBox 31"], "인사이트 : 베타 인사이트 문장")
        self.assertIn("알파 50 PPM", a["직사각형 44"])
        self.assertIn("정제수, 알파, 카보머", a["직사각형 44"])          # 이 제품 몫 전성분만
        self.assertNotIn("세라마이드엔피", a["직사각형 44"])
        self.assertIn("알파 임상", a["직사각형 34"])
        self.assertNotIn("베타 임상", a["직사각형 34"])
        self.assertIn("비건 인증", b["직사각형 34"])                    # 공통 묶음은 두 장 모두
        self.assertIn("촉촉함 호평", b["직사각형 34"])                   # 리뷰 요약
        self.assertIn("SNS 바이럴", a["직사각형 34"])
        self.assertIn("[리뷰 AI 분석]", prs.slides[0].notes_slide.notes_text_frame.text)

    def test_sample_photos_removed_but_icons_kept(self):
        prs = Presentation(io.BytesIO(slides.build_pptx(self.tpl, PRODUCT, IMAGE_MD, REVIEW_MD)))
        for s in prs.slides:
            pics = [sh.name for sh in s.shapes if sh.shape_type == 13]
            self.assertEqual(pics, ["아이콘"])

    def test_photo_columns_and_fonts(self):
        buf = io.BytesIO()
        Image.new("RGB", (300, 600), "blue").save(buf, "JPEG")
        prs = Presentation(io.BytesIO(slides.build_pptx(self.tpl, PRODUCT, IMAGE_MD, REVIEW_MD, photo=buf.getvalue())))
        s = prs.slides[0]
        shp = {sh.name: sh for sh in s.shapes}
        box = shp["직사각형 3"]
        pics = [sh for sh in s.shapes if sh.shape_type == 13 and sh.name != "아이콘"]
        self.assertEqual(len(pics), 1)                                   # 대표 이미지가 사진 칸 안에
        pic = pics[0]
        self.assertTrue(box.left <= pic.left and pic.left + pic.width <= box.left + box.width)
        self.assertTrue(box.top <= pic.top and pic.top + pic.height <= box.top + box.height)
        self.assertAlmostEqual(pic.width / pic.height, 0.5, places=2)    # 비율 유지
        left, right = shp["직사각형 44"], shp["직사각형 34"]
        self.assertLessEqual(abs(left.width - right.width), 2)           # 기본 반반
        self.assertEqual(shp["직사각형 37"].width, left.width)
        self.assertEqual(right.left + right.width, Cm(20) + Cm(13))       # 오른쪽 끝은 양식 그대로
        filled = set(slides.SHAPES.values())
        faces = {r.font.name for sh in s.shapes if sh.has_text_frame and sh.name in filled
                 for para in sh.text_frame.paragraphs for r in para.runs}
        self.assertEqual(faces, {slides.FONT_MEDIUM, slides.FONT_BOLD})

    def test_webp_photo_is_converted(self):
        buf = io.BytesIO()
        Image.new("RGB", (400, 400), "green").save(buf, "WEBP")
        prs = Presentation(io.BytesIO(slides.build_pptx(self.tpl, PRODUCT, IMAGE_MD, REVIEW_MD, photo=buf.getvalue())))
        self.assertEqual(len([sh for sh in prs.slides[0].shapes if sh.shape_type == 13 and sh.name != "아이콘"]), 1)
        prs = Presentation(io.BytesIO(slides.build_pptx(self.tpl, PRODUCT, IMAGE_MD, REVIEW_MD, photo=b"not an image")))
        self.assertEqual(len(prs.slides), 2)                          # 못 읽는 사진은 건너뛰고 초안은 만든다

    def test_no_photo_leaves_box_empty(self):
        prs = Presentation(io.BytesIO(slides.build_pptx(self.tpl, PRODUCT, IMAGE_MD, REVIEW_MD)))
        self.assertEqual([sh.name for sh in prs.slides[0].shapes if sh.shape_type == 13], ["아이콘"])

    def test_sections_paired_even_when_names_differ(self):
        # 고시 표는 'PDRN', AI 는 '로제 피디알엔 …' 처럼 표기가 달라 낱말이 안 겹친다
        self.assertEqual(slides.assign_sections([["마데카소사이드 마스크"], ["로제 피디알엔 마스크 모공 결광"]],
                                                ["PDRN", "마데카소사이드"]), ["마데카소사이드", "PDRN"])
        # 3절 짧은 이름이 있으면 그것으로도 맞춘다
        self.assertEqual(slides.assign_sections([["가 마스크", "알파"], ["나 마스크", "베타"], ["다 마스크", "감마"]],
                                                ["감마", "알파", "베타"]), ["알파", "베타", "감마"])

    def test_h3_section_headings_are_read(self):
        md = IMAGE_MD.replace("## ", "### ")
        pages = slides.build_slides(PRODUCT, md, REVIEW_MD)
        self.assertEqual(pages[0]["insight"], "인사이트 : 알파 인사이트 문장")
        self.assertTrue(any("알파 50 PPM" in t for t, *_ in pages[0]["left"]))

    def test_single_product_keeps_title(self):
        md = IMAGE_MD.split("## 3.")[0] + "## 3. 인사이트\n인사이트 : 하나\n\n## 4. 제형 성분 분석\n**알파 진정 마스크**\n● 하나\n"
        prs = Presentation(io.BytesIO(slides.build_pptx(self.tpl, {**PRODUCT, "ingredients": "정제수, 알파"}, md, "")))
        t = self.texts(prs.slides[0])
        self.assertEqual(t["제목 2"], "[출시 ?] 묶음 세트 2종 (10,000 KRW / 24ml)")
        self.assertIn("정제수, 알파", t["직사각형 44"])

    def test_long_text_is_shrunk_to_fit(self):
        lines = [("● " + "가" * 40, 11, True)] * 30
        fitted = slides.fit(lines, 13, 10.7)
        self.assertLess(fitted[0][1], 11)
        self.assertGreaterEqual(fitted[0][1], 7)

    def test_errors_are_explained(self):
        with self.assertRaises(slides.SlideError):
            slides.build_pptx(Path(self.tmp.name) / "없음.pptx", PRODUCT, IMAGE_MD, "")
        with self.assertRaises(slides.SlideError):
            slides.build_pptx(self.tpl, PRODUCT, "", "")
        with self.assertRaises(slides.SlideError):
            slides.build_pptx(self.tpl, PRODUCT, IMAGE_MD, "", shapes={"left": "없는 칸"})


def make_lab5_template(path: Path) -> None:
    """5랩 스터디 양식처럼: A4 가로 1장, 좌측 본문은 원본처럼 짧게(2.76cm) 두고 우측 본문은 11.3cm."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Cm(27.52), Cm(19.05)
    s = prs.slides.add_slide(prs.slide_layouts[6])
    boxes = {
        "제목 2": (0.56, 0.92, 26.40, 0.96),
        "텍스트 개체 틀 5": (0.66, 2.23, 26.17, 1.60),
        "텍스트 개체 틀 3": (0.66, 4.08, 12.86, 2.76),
        "텍스트 개체 틀 12": (13.98, 4.36, 12.86, 11.30),
        "텍스트 개체 틀 6": (2.96, 16.23, 23.87, 1.60),
        "TextBox 8": (17.97, 18.17, 4.88, 0.71),
    }
    for name, (x, y, w, h) in boxes.items():
        tb = s.shapes.add_textbox(Cm(x), Cm(y), Cm(w), Cm(h))
        tb.name = name
        tb.text_frame.text = "스킨케어5 Lab 박창현" if name == "TextBox 8" else "예시 글"
        tb.text_frame.paragraphs[0].runs[0].font.size = Pt(10.5)
    prs.save(path)


class Lab5SlidesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tpl = Path(self.tmp.name) / "lab5_study.pptx"
        make_lab5_template(self.tpl)

    def tearDown(self):
        self.tmp.cleanup()

    def texts(self, slide) -> dict:
        return {sh.name: sh.text_frame.text for sh in slide.shapes if sh.has_text_frame}

    def test_team_matching_and_author_format(self):
        for yes in ("스킨케어5 Lab", "스킨케어5Lab", "스킨케어 5 Lab", "스킨5랩", "스킨케어5랩", "5 Lab", "5랩", "Skincare 5 Lab"):
            self.assertTrue(slides.is_lab5_team(yes), yes)
        for no in ("", "스킨케어2 Lab", "스킨케어1 Lab", "메이크업5 Lab", "제형연구팀"):
            self.assertFalse(slides.is_lab5_team(no), no)
        self.assertEqual(slides.format_lab5_author("김영희"), "스킨케어5 Lab 김영희")
        self.assertEqual(slides.format_lab5_author("  "), "스킨케어5 Lab")

    def test_lab5_slides_content_photo_and_author(self):
        buf = io.BytesIO()
        Image.new("RGB", (400, 400), "navy").save(buf, "JPEG")
        prs = Presentation(io.BytesIO(slides.build_lab5_pptx(
            self.tpl, PRODUCT, IMAGE_MD, REVIEW_MD, photo=buf.getvalue(), author_name="김영희")))
        self.assertEqual(len(prs.slides), 2)
        a, b = (self.texts(s) for s in prs.slides)
        self.assertEqual(a["제목 2"], "[출시 ?] 알파 진정 마스크 (10,000 KRW / 24ml)")
        self.assertIn("성분에 진심", a["텍스트 개체 틀 5"])
        self.assertEqual(a["텍스트 개체 틀 6"], "알파 인사이트 문장")           # '인사이트 :' 접두사는 뗀다
        self.assertEqual(b["텍스트 개체 틀 6"], "베타 인사이트 문장")
        self.assertIn("[제형 · 성분 분석]", a["텍스트 개체 틀 3"])
        self.assertIn("알파 50 PPM", a["텍스트 개체 틀 3"])
        self.assertIn("[기술 소통 특징", a["텍스트 개체 틀 12"])
        self.assertIn("촉촉함 호평", b["텍스트 개체 틀 12"])
        self.assertEqual(a["TextBox 8"], "스킨케어5 Lab 김영희")
        self.assertEqual(b["TextBox 8"], "스킨케어5 Lab 김영희")
        self.assertIn("[리뷰 AI 분석]", prs.slides[0].notes_slide.notes_text_frame.text)

        # 대표 이미지는 좌측 상단, 제형·성분 본문은 그 아래로 내려온다
        s0 = prs.slides[0]
        shp = {sh.name: sh for sh in s0.shapes}
        pics = [sh for sh in s0.shapes if sh.shape_type == 13]
        self.assertEqual(len(pics), 1)
        pic, left, right = pics[0], shp["텍스트 개체 틀 3"], shp["텍스트 개체 틀 12"]
        self.assertGreaterEqual(pic.top, right.top)
        self.assertGreater(left.top, pic.top + pic.height)
        self.assertLessEqual(abs((left.top + left.height) - (right.top + right.height)), 2)
        filled = set(slides.LAB5_SHAPES.values())
        faces = {r.font.name for sh in s0.shapes if sh.has_text_frame and sh.name in filled
                 for para in sh.text_frame.paragraphs for r in para.runs}
        self.assertEqual(faces, {slides.FONT_MEDIUM, slides.FONT_BOLD})

    def test_lab5_without_photo_expands_left_column(self):
        prs = Presentation(io.BytesIO(slides.build_lab5_pptx(self.tpl, PRODUCT, IMAGE_MD, REVIEW_MD, author_name="박창현")))
        s0 = prs.slides[0]
        shp = {sh.name: sh for sh in s0.shapes}
        self.assertEqual([sh for sh in s0.shapes if sh.shape_type == 13], [])
        self.assertEqual(shp["텍스트 개체 틀 3"].top, shp["텍스트 개체 틀 12"].top)
        self.assertEqual(shp["텍스트 개체 틀 3"].height, shp["텍스트 개체 틀 12"].height)
        self.assertEqual(shp["TextBox 8"].text_frame.text, "스킨케어5 Lab 박창현")

    def test_lab5_missing_shape_explains_config(self):
        with self.assertRaises(slides.SlideError) as ctx:
            slides.build_lab5_pptx(self.tpl, PRODUCT, IMAGE_MD, "", shapes={"author": "없는 칸"})
        self.assertIn("slides.lab5.shapes", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
