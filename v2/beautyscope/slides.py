"""신제품 커미티·5랩 스터디 PPT 초안: 회사 양식 PPTX 의 제품 슬라이드 칸에 AI 분석 결과를 채운다.

- 양식 원본은 회사 자료라 저장소에 넣지 않는다. 서버의 data/templates/committee.pptx (스킨케어5 Lab 사용자는
  data/templates/lab5_study.pptx, beautyscope.json 의 "slides" 로 바꿀 수 있음)를 읽는다.
- 양식의 제품 슬라이드 한 장(커미티 기본 3번째, 5랩 기본 1번째)을 기준으로 상품 안의 제품마다 한 장씩 만들고, 나머지 슬라이드는 지운다.
  커미티 양식은 사진 칸(PHOTO)에 대표 이미지를 넣고 아래 좌·우 칸을 반반(SPLIT)으로 나눈다.
  5랩 양식은 좌측 상단에 대표 이미지, 그 아래에 제형·성분 분석을 넣고 우하단 작성자를 '스킨케어5 Lab <이름>'으로 바꾼다.
  글꼴은 회사 글꼴 Arita Dotum KR Medium/Bold 두 가지만 쓴다.
- 칸은 도형 이름으로 찾는다(SHAPES / LAB5_SHAPES). 양식이 바뀌어 이름이 다르면 설정의 "shapes" 로 덮어쓴다.
- 칸의 글자 모양(글꼴·색·정렬)은 각 칸의 첫 문단을 본떠 유지하고, 크기·굵기만 정한다.
- 분석 전문(이미지·리뷰)은 슬라이드 노트에 넣는다. AI 는 부르지 않는다(이미 저장된 분석 결과만 쓴다).
"""
from __future__ import annotations

import copy
import io
import re
from pathlib import Path

from .analyze import split_ingredients

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
DEFAULT_TEMPLATE = "data/templates/committee.pptx"
DEFAULT_SLIDE = 3
SHAPES = {
    "title": "제목 2",            # [출시] 제품명 (가격 / 용량)
    "band": "TextBox 6",          # 상단 띠: 브랜드 핵심 이미지 2줄
    "insight": "TextBox 31",      # 인사이트 한 줄
    "left_head": "직사각형 37",    # '제형 성분 분석'
    "left": "직사각형 44",         # 제품명·카피·전성분·분석
    "right_head": "직사각형 39",   # 우측 제목
    "right": "직사각형 34",        # 기술 소통 특징 + 리뷰 체감
}
PHOTO = "직사각형 3"             # 대표 이미지를 넣을 칸 (양식의 제품 사진 자리)
FONT_MEDIUM = "Arita Dotum KR Medium"
FONT_BOLD = "Arita Dotum KR Bold"
SPLIT = 0.5                      # 아래 좌·우 칸 너비 비율(좌측 몫). 양식 원래는 약 0.59
GAP_CM = 0.3
ICON_MAX_CM = 1.5                 # 이보다 작은 그림은 양식 아이콘으로 보고 남긴다
RIGHT_HEAD = "기술 소통 특징 (효능/소재) · 소비자 반응"
VIRAL_LINE = "● SNS 바이럴 콘텐츠·특이점: (작성)"

LAB5_DEFAULT_TEMPLATE = "data/templates/lab5_study.pptx"
LAB5_DEFAULT_SLIDE = 1
LAB5_TEAM_LABEL = "스킨케어5 Lab"
LAB5_TEAM_KEYS = ("스킨케어5lab", "스킨5lab", "스킨케어5랩", "스킨5랩", "skincare5lab")
LAB5_SHAPES = {
    "title": "제목 2",            # [출시] 제품명 (가격 / 용량)
    "band": "텍스트 개체 틀 5",     # 상단 요약: 핵심 문장 2줄
    "insight": "텍스트 개체 틀 6",  # 하단 인사이트 칸
    "left": "텍스트 개체 틀 3",     # 좌측 본문 (위 대표 이미지 + 아래 제형·성분 분석)
    "right": "텍스트 개체 틀 12",   # 우측 본문 (기술 소통 특징 + 소비자 반응)
    "author": "TextBox 8",        # 우하단 작성자 (스킨케어5 Lab ㅇㅇㅇ)
}
LAB5_PHOTO_HEIGHT_CM = 3.7
LAB5_PHOTO_GAP_CM = 0.25


def _norm_team(text: str) -> str:
    return re.sub(r"[\s\-_/]+", "", (text or "")).lower()


def is_lab5_team(team: str, keys: list[str] | tuple[str, ...] | None = None) -> bool:
    """소속이 스킨케어5 Lab 계열인지 판별한다(공백·대소문자·표기 차이를 흡수)."""
    norm = _norm_team(team)
    if not norm:
        return False
    if norm in ("5lab", "5랩"):
        return True
    targets = [_norm_team(k) for k in (keys if keys else LAB5_TEAM_KEYS) if _norm_team(k)]
    return any(k in norm for k in targets)


def format_lab5_author(name: str, team_label: str = LAB5_TEAM_LABEL) -> str:
    """하단 작성자 표기: '스킨케어5 Lab 홍길동'. 이름이 없으면 팀 이름만."""
    label = (team_label or LAB5_TEAM_LABEL).strip()
    person = (name or "").strip()
    return f"{label} {person}" if person else label


class SlideError(Exception):
    pass


# ── AI 결과 읽기 ──────────────────────────────────────
def sections(md: str) -> dict[str, str]:
    """'## 4. 제형 성분 분석 …' 같은 제목으로 나눈다. 키는 번호('4'), 번호가 없으면 제목 글."""
    out: dict[str, list[str]] = {}
    key = None
    for line in (md or "").splitlines():
        m = re.match(r"^#{2,4}\s+(?:(\d+)\.)?\s*(.*)$", line)   # AI 가 ## 대신 ### 로 쓸 때도 있다(2026-12-14 얼타)
        if m:
            key = m.group(1) or m.group(2).strip()
            out[key] = []
        elif key is not None:
            out[key].append(line)
    return {k: "\n".join(v).strip() for k, v in out.items()}


def _plain(line: str) -> str:
    """마크다운 꾸밈을 벗긴다. 줄 머리의 •/- 글머리는 떼고, ● 는 양식 글머리라 남긴다."""
    s = line.strip()
    s = re.sub(r"^[•\-\*]\s+", "", s)
    s = s.replace("**", "").replace("__", "")
    s = re.sub(r"\s{2,}$", "", s)
    return s.strip()


def _lines(text: str) -> list[str]:
    return [p for p in (_plain(x) for x in (text or "").splitlines()) if p]


def product_blocks(section4: str) -> list[dict]:
    """4절을 제품별로: [{"name", "lines"}]. '**제품명**' 줄로 나뉜다. 그런 줄이 없으면 한 덩어리."""
    blocks: list[dict] = []
    tail: list[str] = []
    for raw in (section4 or "").splitlines():
        m = re.match(r"^\s*\*\*(.+?)\*\*\s*$", raw)
        if m:
            blocks.append({"name": m.group(1).strip(), "lines": []})
            continue
        line = _plain(raw)
        if not line:
            continue
        if blocks:
            blocks[-1]["lines"].append(line)
        else:
            tail.append(line)
    if not blocks:
        return [{"name": "", "lines": tail}]
    if tail:   # 첫 제품 앞의 글(머리말)은 첫 제품에 붙인다
        blocks[0]["lines"] = tail + blocks[0]["lines"]
    return blocks


def _keys(name: str) -> set[str]:
    """제품 이름을 맞춰 보는 낱말. 흔한 말은 뺀다."""
    common = {"에센셜", "마스크", "마스크팩", "세럼", "크림", "앰플", "토너", "로션", "에센스", "the", "and"}
    words = re.findall(r"[0-9A-Za-z가-힣]{2,}", name.lower())
    return {w for w in words if w not in common}


def _match(name: str, text: str) -> int:
    t = text.lower()
    return sum(1 for k in _keys(name) if k in t)


def groups(text: str) -> list[tuple[str, list[str]]]:
    """'**제목**' 줄로 묶인 덩어리들: [(제목, 줄들)]. 첫 제목 앞의 줄은 제목 '' 로."""
    out: list[tuple[str, list[str]]] = [("", [])]
    for raw in (text or "").splitlines():
        m = re.match(r"^\s*\*\*(.+?)\*\*\s*$", raw)
        if m:
            out.append((m.group(1).strip(), []))
            continue
        line = _plain(raw)
        if line:
            out[-1][1].append(line)
    return [g for g in out if g[0] or g[1]]


def lines_for(text: str, index: int, names: list[str], keep_head: bool = False) -> list[str]:
    """제품별로 묶인 절에서 index 번째 제품 몫 + 어느 제품에도 안 맞는 공통 묶음.
    묶음 수가 제품 수와 같으면 순서로 짝짓고(PDRN·피디알엔처럼 이름이 달라도), 다르면 이름으로 짝짓는다."""
    gs = groups(text)
    named = [g for g in gs if g[0]]
    if len(names) < 2 or not named:
        return [ln for h, ls in gs for ln in ([h] if h and keep_head else []) + ls]
    if len(named) == len(names):
        mine = {id(named[index])}
        common = set()
    else:
        mine, common = set(), set()
        for g in named:
            scores = [_match(n, g[0]) for n in names]
            if max(scores) == 0:
                common.add(id(g))
            elif scores[index] == max(scores):
                mine.add(id(g))
    out = []
    for g in gs:
        if not g[0] or id(g) in common:
            out += ([g[0]] if g[0] else []) + g[1]
        elif id(g) in mine:
            out += g[1]
    return out


def ingredient_sections(product: dict) -> dict[str, list[str]]:
    """전성분을 고시 표의 구역(묶음 상품의 제품)별로. 구역이 없으면 빈 dict."""
    secs: dict[str, list[str]] = {}
    for r in split_ingredients(product.get("ingredients") or ""):
        if r.get("section"):
            secs.setdefault(r["section"], []).append(r["ingredient"])
    return secs


def assign_sections(labels: list[list[str]], sections: list[str]) -> list[str]:
    """제품마다 전성분 구역 하나를 짝짓는다. labels[i] 는 i번째 제품을 부르는 이름들
    (4절의 제품명, 3절의 짧은 이름 등). 이름이 겹치는 낱말로 먼저 짝짓고, 남은 제품과 구역이
    하나씩이면 그 둘을 짝짓는다('로제 피디알엔'과 'PDRN'처럼 표기가 달라 낱말이 안 겹치는 경우)."""
    out = [""] * len(labels)
    free = list(sections)
    scored = sorted(((sum(_match(n, s) for n in names), i, s) for i, names in enumerate(labels) for s in sections),
                    reverse=True)
    for score, i, s in scored:
        if score and not out[i] and s in free:
            out[i] = s
            free.remove(s)
    left = [i for i, s in enumerate(out) if not s]
    if len(left) == 1 and len(free) == 1:
        out[left[0]] = free[0]
    return out


def _title_for(title: str, name: str) -> str:
    """묶음 상품의 제목 '[출시 ?] 묶음 이름 (가격 / 용량)' 에서 묶음 이름을 이 제품 이름으로 바꾼다."""
    m = re.match(r"^(\[[^\]]*\])?\s*(.*?)\s*(\([^()]*\))?\s*$", title)
    head, price = (m.group(1) or "", m.group(3) or "") if m else ("", "")
    return " ".join(x for x in (head, name, price) if x)


def build_slides(product: dict, image_md: str, review_md: str) -> list[dict]:
    """슬라이드마다 칸별 글. [{"title", "band", "insight", "left", "right", "notes"}]
    left/right 는 (글, 크기pt, 굵게) 목록."""
    sec = sections(image_md)
    rev = sections(review_md)
    blocks = product_blocks(sec.get("4", ""))
    names = [b["name"] for b in blocks if b["name"]]
    many = len(blocks) > 1
    secs = ingredient_sections(product) if many else {}
    short = [g[0] for g in groups(sec.get("3", "")) if g[0]]      # 3절의 짧은 이름 (예: PDRN)
    labels = [[b["name"]] + ([short[i]] if len(short) == len(blocks) else []) for i, b in enumerate(blocks)]
    chosen = assign_sections(labels, list(secs))
    title = " ".join(_lines(sec.get("1", ""))) or " ".join(x for x in (product.get("brand"), product.get("name")) if x)
    band = _lines(sec.get("2", ""))[:2]
    review_key = next((k for k in rev if k.startswith("슬라이드 요약")), None)
    review_lines = [x for x in _lines(rev.get(review_key, "")) if x] if review_key else []
    notes = "\n\n".join(x for x in (
        "[이미지 AI 분석]\n" + image_md if image_md else "",
        "[리뷰 AI 분석]\n" + review_md if review_md else "") if x)

    out = []
    for i, b in enumerate(blocks):
        name = b["name"]
        ins = lines_for(sec.get("3", ""), i, names)
        ins_line = next((x for x in ins if "인사이트" in x), ins[0] if ins else "")
        ins_line = "인사이트 : " + re.sub(r"^.*?인사이트\s*:\s*", "", ins_line) if ins_line else ""
        left = []
        body = list(b["lines"])
        if name:
            left.append((name, 11, True, 0))
        if body and not body[0].startswith(("●", "※")):
            left.append((body.pop(0), 10.5, False, 1))   # 메인 카피
        inci = ", ".join(secs.get(chosen[i], [])) if many else " ".join((product.get("ingredients") or "").split())
        if inci:
            left.append((inci, 7, False, 1))
        left += [(x, 7 if x.startswith("※") else 10, x.startswith("●"), 1) for x in body]
        right = [(x, 11, True) for x in lines_for(sec.get("5", ""), i, names)]   # ● 줄과 묶음 제목 모두 굵게(양식과 같게)
        if review_lines:
            right += [("", 6, False), ("● 소비자 반응 (리뷰)", 11, True)]
            right += [(x.lstrip("● ").strip(), 10, False) for x in review_lines]
        right += [("", 6, False), (VIRAL_LINE, 11, True)]
        out.append({"title": _title_for(title, name) if many and name else title,
                    "band": band, "insight": ins_line, "left": left, "right": right, "notes": notes})
    return out


# ── PPTX 다루기 ───────────────────────────────────────
def _drop_slide(prs, index: int) -> None:
    sld_ids = prs.slides._sldIdLst
    sld = sld_ids[index]
    prs.part.drop_rel(sld.rId)
    sld_ids.remove(sld)


def _clone_slide(prs, src):
    """같은 레이아웃으로 새 슬라이드를 만들고 도형을 옮긴다. 그림은 새 슬라이드에서 다시 연결한다."""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    new = prs.slides.add_slide(src.slide_layout)
    for shp in list(new.shapes):
        shp._element.getparent().remove(shp._element)
    for el in src.shapes._spTree.iterchildren():
        if el.tag.endswith(("}sp", "}pic", "}grpSp", "}graphicFrame", "}cxnSp")):
            new.shapes._spTree.append(copy.deepcopy(el))
    r_embed = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
    for blip in new.shapes._spTree.iter("{%s}blip" % _A):
        rid = blip.get(r_embed)
        if rid:
            blip.set(r_embed, new.part.relate_to(src.part.related_part(rid), RT.IMAGE))
    return new


def _shape(slide, name: str):
    for shp in slide.shapes:
        if shp.name == name:
            return shp
    return None


def _set_lines(shape, lines: list[tuple]) -> None:
    """칸의 문단 모양(정렬·글꼴·색·줄 간격)을 본떠 줄마다 문단을 만들고, 크기·굵기만 정한다.
    줄의 네 번째 값은 본뜰 양식 문단 번호(0: 첫 문단, 1: 둘째 문단). 좌측 칸은 첫 문단이 제품명(파란 밑줄),
    둘째 문단부터 본문(검정)이라 나눠 본뜬다. 없으면 0."""
    from lxml import etree
    from pptx.util import Pt
    body = shape.text_frame._txBody
    paras = body.findall(f"{{{_A}}}p")
    protos = []
    for src in paras[:2]:
        proto = copy.deepcopy(src)
        run = proto.find(f"{{{_A}}}r")
        for el in list(proto):
            if el.tag in (f"{{{_A}}}r", f"{{{_A}}}fld", f"{{{_A}}}br"):
                proto.remove(el)
        if run is None:
            run = etree.Element(f"{{{_A}}}r")
            etree.SubElement(run, f"{{{_A}}}t")
        protos.append((proto, run))
    for p in paras:
        body.remove(p)
    lines = lines or [("", 10, False)]
    for line in lines:
        proto, run = protos[min(line[3] if len(line) > 3 else 0, len(protos) - 1)]
        p = copy.deepcopy(proto)
        r = copy.deepcopy(run)
        end = p.find(f"{{{_A}}}endParaRPr")
        if end is not None:
            end.set("sz", str(int(line[1] * 100)))      # 빈 줄 높이도 글자 크기를 따른다
            end.addprevious(r)
        else:
            p.append(r)
        body.append(p)
    for para, line in zip(shape.text_frame.paragraphs, lines):
        text, size, bold = line[:3]
        run = para.runs[0]
        run.text = text
        run.font.size = Pt(size)
        run.font.bold = bold
        _set_face(run, FONT_BOLD if bold else FONT_MEDIUM)


def _set_face(run, face: str) -> None:
    """라틴·한글·기타 글꼴을 모두 같은 회사 글꼴로."""
    from lxml import etree
    rpr = run._r.get_or_add_rPr()
    for tag in ("latin", "ea", "cs"):
        for old in rpr.findall(f"{{{_A}}}{tag}"):
            rpr.remove(old)
    # 스키마 순서: 채우기·효과 뒤, hlinkClick 앞
    anchor = next((el for el in rpr if el.tag in (f"{{{_A}}}sym", f"{{{_A}}}hlinkClick",
                                                    f"{{{_A}}}hlinkMouseOver", f"{{{_A}}}rtl", f"{{{_A}}}extLst")), None)
    for tag in ("latin", "ea", "cs"):
        el = etree.Element(f"{{{_A}}}{tag}", typeface=face)
        (anchor.addprevious(el) if anchor is not None else rpr.append(el))


def fit(lines: list[tuple[str, float, bool]], width_cm: float, height_cm: float,
        min_pt: float = 7.0) -> list[tuple[str, float, bool]]:
    """칸에 들어가도록 글자 크기를 한꺼번에 줄인다. 한글은 글자 크기만큼, 영문·숫자는 그 절반 남짓 폭으로 어림한다."""
    import math
    w = width_cm / 2.54 * 72 - 14          # 안쪽 여백
    h = height_cm / 2.54 * 72 - 10

    def height(scale: float) -> float:
        total = 0.0
        for text, size, *_ in lines:
            s = size * scale
            width = sum(s * (1.0 if ord(ch) > 0x2E80 else 0.55) for ch in text) or 1
            total += max(1, math.ceil(width / w)) * s * 1.45   # 양식 줄 간격 120% + 글꼴 여유
        return total

    scale = 1.0
    while scale > 0.5 and height(scale) > h:
        scale -= 0.04
    return [(ln[0], max(min(ln[1], min_pt), round(ln[1] * scale * 2) / 2), *ln[2:]) for ln in lines]


def _split_columns(slide, shapes: dict, split: float) -> None:
    """아래 좌·우 칸(제목 줄 포함)의 너비를 split 비율로 다시 나눈다. 바깥 왼쪽·오른쪽 끝은 양식 그대로."""
    from pptx.util import Cm
    lh, lb, rh, rb = (_shape(slide, shapes[k]) for k in ("left_head", "left", "right_head", "right"))
    x0, x1 = lb.left, max(rb.left + rb.width, rh.left + rh.width)
    gap = Cm(GAP_CM)
    lw = int((x1 - x0 - gap) * split)
    for s in (lh, lb):
        s.left, s.width = x0, lw
    for s in (rh, rb):
        s.left, s.width = x0 + lw + gap, x1 - (x0 + lw + gap)


def _prepare_photo(photo: bytes | None) -> tuple[bytes, int, int] | None:
    """python-pptx 가 넣을 수 있는 PNG/JPEG 바이트와 (가로, 세로) 크기. 못 읽으면 None."""
    if not photo:
        return None
    from PIL import Image
    try:
        with Image.open(io.BytesIO(photo)) as im:
            iw, ih = im.size
            # python-pptx 는 WEBP·AVIF 를 못 넣는다(세포라 사진이 WEBP). 투명 배경이면 PNG, 아니면 JPEG 로 바꿔 넣는다.
            buf = io.BytesIO()
            if im.mode in ("RGBA", "LA", "P"):
                im.convert("RGBA").save(buf, "PNG")
            else:
                im.convert("RGB").save(buf, "JPEG", quality=90)
            return buf.getvalue(), iw, ih
    except (OSError, ValueError):
        return None


def _place_photo(slide, left: int, top: int, width: int, height: int, photo: bytes | None,
                 pad_ratio: float = 0.04) -> bool:
    """지정 사각형 안에 비율을 지켜 가운데 맞춰 대표 이미지를 넣는다. 성공하면 True."""
    prepared = _prepare_photo(photo)
    if not prepared:
        return False
    img_bytes, iw, ih = prepared
    pad = int(height * pad_ratio)
    bw, bh = max(1, width - 2 * pad), max(1, height - 2 * pad)
    scale = min(bw / iw, bh / ih)
    w, h = int(iw * scale), int(ih * scale)
    slide.shapes.add_picture(io.BytesIO(img_bytes), left + (width - w) // 2, top + (height - h) // 2, w, h)
    return True


def _put_photo(slide, box_name: str, photo: bytes | None) -> None:
    """대표 이미지를 사진 칸 안에 비율을 지켜 가운데 맞춰 넣는다. 칸 도형은 그대로 둔다(테두리)."""
    box = _shape(slide, box_name)
    if box is None:
        return
    _place_photo(slide, box.left, box.top, box.width, box.height, photo)


def _remove_sample_photos(slide) -> None:
    from pptx.util import Cm
    for shp in list(slide.shapes):
        if shp.shape_type == 13 and (shp.width > Cm(ICON_MAX_CM) or shp.height > Cm(ICON_MAX_CM)):
            shp._element.getparent().remove(shp._element)    # 예시 제품 사진
        elif shp.shape_type == 6:                              # 예시 사진 묶음
            shp._element.getparent().remove(shp._element)


def _fill(slide, data: dict, shapes: dict) -> None:
    _remove_sample_photos(slide)
    missing = [k for k, n in shapes.items() if _shape(slide, n) is None]
    if missing:
        raise SlideError("양식에서 칸을 못 찾았어요: " + ", ".join(f"{k}({shapes[k]})" for k in missing)
                         + ". beautyscope.json 의 slides.shapes 로 도형 이름을 알려 주세요.")
    _set_lines(_shape(slide, shapes["title"]), [(data["title"], 16, True)])
    _set_lines(_shape(slide, shapes["band"]), [(x, 14, False) for x in data["band"]] or [("", 14, False)])
    _set_lines(_shape(slide, shapes["insight"]), [(data["insight"], 12, False)])
    _set_lines(_shape(slide, shapes["left_head"]), [("제형 성분 분석", 13, True)])
    _split_columns(slide, shapes, data.get("split", SPLIT))
    _put_photo(slide, shapes.get("photo", PHOTO), data.get("photo"))
    left, right = _shape(slide, shapes["left"]), _shape(slide, shapes["right"])
    _set_lines(left, fit(data["left"], left.width.cm, left.height.cm))
    _set_lines(_shape(slide, shapes["right_head"]), [(RIGHT_HEAD, 13, True)])
    _set_lines(right, fit(data["right"], right.width.cm, right.height.cm))
    slide.notes_slide.notes_text_frame.text = data["notes"]


def _fill_lab5(slide, data: dict, shapes: dict) -> None:
    """5랩 스터디 양식: 좌측 상단에 대표 이미지, 그 아래 제형·성분 분석, 우하단에 '스킨케어5 Lab <이름>'."""
    from pptx.util import Cm
    _remove_sample_photos(slide)
    missing = [k for k, n in shapes.items() if _shape(slide, n) is None]
    if missing:
        raise SlideError("5랩 양식에서 칸을 못 찾았어요: " + ", ".join(f"{k}({shapes[k]})" for k in missing)
                         + ". beautyscope.json 의 slides.lab5.shapes 로 도형 이름을 알려 주세요.")
    _set_lines(_shape(slide, shapes["title"]), [(data["title"], 14, True)])
    band_shp = _shape(slide, shapes["band"])
    band_lines = [(x, 10.5, True) for x in data["band"]] or [("", 10.5, True)]
    _set_lines(band_shp, fit(band_lines, band_shp.width.cm, band_shp.height.cm, min_pt=8.0))
    ins_shp = _shape(slide, shapes["insight"])
    ins_text = re.sub(r"^인사이트\s*:\s*", "", data["insight"]).strip()
    ins_lines = [(ins_text, 10.5, False)] if ins_text else [("", 10.5, False)]
    _set_lines(ins_shp, fit(ins_lines, ins_shp.width.cm, ins_shp.height.cm, min_pt=8.0))

    left, right = _shape(slide, shapes["left"]), _shape(slide, shapes["right"])
    col_left, col_w = left.left, left.width
    col_top = right.top
    col_h = max(left.height, right.height)
    photo_h = min(Cm(LAB5_PHOTO_HEIGHT_CM), int(col_h * 0.35))
    gap = Cm(LAB5_PHOTO_GAP_CM)
    if _place_photo(slide, col_left, col_top, col_w, photo_h, data.get("photo"), pad_ratio=0.02):
        left.left, left.width = col_left, col_w
        left.top, left.height = col_top + photo_h + gap, col_h - photo_h - gap
    else:
        left.left, left.width = col_left, col_w
        left.top, left.height = col_top, col_h

    left_lines = [("[제형 · 성분 분석]", 10.5, True, 0)] + data["left"]
    _set_lines(left, fit(left_lines, left.width.cm, left.height.cm))
    right_lines = [(f"[{RIGHT_HEAD}]", 10.5, True)] + data["right"]
    _set_lines(right, fit(right_lines, right.width.cm, right.height.cm))
    author = format_lab5_author(data.get("author_name") or "", data.get("team_label") or LAB5_TEAM_LABEL)
    _set_lines(_shape(slide, shapes["author"]), [(author, 10.5, True)])
    slide.notes_slide.notes_text_frame.text = data["notes"]


def _load_template(template: str | Path, has_image_md: bool, slide_no: int, conf_key: str):
    from pptx import Presentation
    path = Path(template)
    if not path.exists():
        raise SlideError(f"PPT 양식 파일이 서버에 없어요 ({path}). 양식을 그 자리에 두거나 beautyscope.json 의 {conf_key} 을 고쳐 주세요.")
    if not has_image_md:
        raise SlideError("이미지 AI 분석을 먼저 해 주세요. 초안의 칸은 그 결과로 채워요.")
    prs = Presentation(str(path))
    n = len(prs.slides)
    if not 1 <= slide_no <= n:
        raise SlideError(f"양식에 {slide_no}번째 슬라이드가 없어요 (전체 {n}장).")
    return prs, n


def _build_deck(template: str | Path, items: list[dict], slide_no: int, conf_key: str, fill) -> bytes:
    """상품 여러 개를 양식 하나에 이어 담는다. items: [{"product", "image_md", "review_md", "photo"}] 순서대로.
    fill(slide, data) 이 양식별로 칸을 채운다. 이미지 분석이 없는 상품이 하나라도 있으면 만들지 않는다."""
    if not items:
        raise SlideError("담을 상품이 없어요.")
    prs, n = _load_template(template, all(it["image_md"] for it in items), slide_no, conf_key)
    base = prs.slides[slide_no - 1]
    pages = [{**page, "photo": it.get("photo")} for it in items
             for page in build_slides(it["product"], it["image_md"], it["review_md"])]
    copies = [base] + [_clone_slide(prs, base) for _ in pages[1:]]      # 칸을 채우기 전에 모두 복제해 둔다
    for slide, data in zip(copies, pages):
        fill(slide, data)
    for i in reversed(range(n)):          # 기준 슬라이드 말고 양식의 나머지 슬라이드는 지운다
        if i != slide_no - 1:
            _drop_slide(prs, i)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def build_deck(template: str | Path, items: list[dict], slide_no: int = DEFAULT_SLIDE,
               shapes: dict | None = None, split: float = SPLIT) -> bytes:
    """신제품 커미티 양식 PPTX 초안. split: 아래 좌측 칸 너비 비율. 사진이 없는 상품은 사진 칸을 비워 둔다."""
    shapes = {**SHAPES, **(shapes or {})}
    split = min(0.8, max(0.2, float(split)))
    return _build_deck(template, items, slide_no, "slides.template",
                       lambda slide, data: _fill(slide, {**data, "split": split}, shapes))


def build_lab5_deck(template: str | Path, items: list[dict], slide_no: int = LAB5_DEFAULT_SLIDE,
                    shapes: dict | None = None, author_name: str = "", team_label: str = LAB5_TEAM_LABEL) -> bytes:
    """스킨케어5 Lab 스터디 양식 PPTX 초안."""
    shapes = {**LAB5_SHAPES, **(shapes or {})}
    return _build_deck(template, items, slide_no, "slides.lab5.template",
                       lambda slide, data: _fill_lab5(
                           slide, {**data, "author_name": author_name, "team_label": team_label}, shapes))


def build_pptx(template: str | Path, product: dict, image_md: str, review_md: str,
               slide_no: int = DEFAULT_SLIDE, shapes: dict | None = None,
               photo: bytes | None = None, split: float = SPLIT) -> bytes:
    """상품 하나짜리 커미티 양식 초안."""
    item = {"product": product, "image_md": image_md, "review_md": review_md, "photo": photo}
    return build_deck(template, [item], slide_no, shapes, split)


def build_lab5_pptx(template: str | Path, product: dict, image_md: str, review_md: str,
                    slide_no: int = LAB5_DEFAULT_SLIDE, shapes: dict | None = None,
                    photo: bytes | None = None, author_name: str = "",
                    team_label: str = LAB5_TEAM_LABEL) -> bytes:
    """상품 하나짜리 5랩 스터디 양식 초안."""
    item = {"product": product, "image_md": image_md, "review_md": review_md, "photo": photo}
    return build_lab5_deck(template, [item], slide_no, shapes, author_name, team_label)
