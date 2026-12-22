"""상품 한 개의 보고서: 기본 정보, 상세 이미지 AI 분석, 리뷰 AI 분석과 통계, 전성분, 상품정보 고시.

마크다운으로 만들어 내려받게 하고, 화면에서는 같은 글을 간단한 HTML 로 바꿔 보여 준다.
범위 표시는 '-' 를 쓴다('~' 는 마크다운에서 취소선이 된다).
"""
from __future__ import annotations

import html
import re

from .analyze import split_ingredients

SITE_NAMES = {"oliveyoung": "올리브영", "sephora": "Sephora", "ulta": "Ulta Beauty", "amazon": "Amazon", "daisomall": "다이소몰"}


def _price(p: dict) -> str:
    if p.get("price") is None:
        return "-"
    cur = p.get("currency") or ""
    if cur in ("KRW", "원", ""):
        return f"{p['price']:,}원"
    return f"{cur} {p['price']:,}"


def _no_tilde(text: str) -> str:
    return re.sub(r"(?<=\d)\s*~\s*(?=\d)", "-", text or "").replace("~", "-")


def _demote_headings(text: str) -> str:
    """보고서 ## 절 안에 들어가는 AI 분석 글의 제목(#)을 한 단계 내려 계층을 맞춘다."""
    return re.sub(r"^(#{1,4})(\s+)", lambda m: "#" * min(len(m.group(1)) + 1, 5) + m.group(2),
                  text or "", flags=re.MULTILINE)


def build_markdown(product: dict, stats: dict, image_analysis: dict | None, review_analysis: dict | None) -> str:
    p = product
    name = " ".join(x for x in (p.get("brand"), p.get("name")) if x) or p.get("product_id", "")
    out = [f"# {name}", ""]
    out += [f"- 사이트: {SITE_NAMES.get(p.get('site'), p.get('site'))} (상품번호 {p.get('product_id')})",
            f"- 주소: {p.get('url') or '-'}",
            f"- 가격: {_price(p)}",
            f"- 사이트 평점: {p.get('rating') if p.get('rating') is not None else '-'}"
            f" (리뷰 {p.get('review_count') if p.get('review_count') is not None else '-'}개)",
            f"- 수집: {p.get('updated_at') or '-'}", ""]

    out += ["## 이미지 AI 분석 (상품 사진·상세 이미지)", ""]
    if image_analysis:
        m = image_analysis.get("meta") or {}
        src = {"detail": "상세 이미지", "gallery": "상품 사진", "gallery+detail": "상품 사진·상세 이미지"}.get(m.get("source"), "이미지")
        out += [f"_{image_analysis['created_at']} · {image_analysis.get('model') or ''} · {src} 조각 {m.get('chunks', '?')}장_", "",
                _demote_headings(_no_tilde(image_analysis["result"])), ""]
    else:
        out += ["아직 분석하지 않았어요.", ""]

    out += ["## 리뷰 AI 분석", ""]
    if stats.get("review_count"):
        dist = ", ".join(f"{k}점 {v}" for k, v in (stats.get("rating_dist") or {}).items())
        out += [f"- 저장된 리뷰 {stats['review_count']}개 (낮은 평점을 일부러 더 모은 표본이라 평균은 싣지 않음, 사이트 평점은 위)"
                f" ({stats.get('oldest') or '?'} - {stats.get('latest') or '?'})"]
        if dist:
            out += [f"- 저장한 리뷰의 평점 분포(표본): {dist}"]
        out += [""]
    if review_analysis:
        m = review_analysis.get("meta") or {}
        out += [f"_{review_analysis['created_at']} · {review_analysis.get('model') or ''} · 리뷰 {m.get('reviews_used', '?')}개 읽음_", "",
                _demote_headings(_no_tilde(review_analysis["result"])), ""]
    else:
        out += ["아직 분석하지 않았어요.", ""]

    rows = split_ingredients(p.get("ingredients") or "")
    out += ["## 전성분", ""]
    if rows:
        section = None
        for r in rows:
            if r["section"] and r["section"] != section:
                section = r["section"]
                out += ["", f"**{section}**", ""]
            out.append(f"{r['order']}. {r['ingredient']}")
        out.append("")
    else:
        out += ["수집된 전성분이 없어요.", ""]

    notice = p.get("notice") or []
    if notice:
        out += ["## 상품정보 고시", ""]
        for table in notice:
            if table.get("title"):
                out += [f"**{table['title']}**", ""]
            items = table.get("items") or {}
            for k, v in (items.items() if isinstance(items, dict) else []):
                if "성분" in k:
                    continue          # 전성분은 위에 따로 있다
                out.append(f"- {k}: {_no_tilde(' '.join(str(v).split()))}")
            out.append("")
    return "\n".join(out).rstrip() + "\n"


# ── 간단한 마크다운 → HTML (보고서와 AI 답에 나오는 모양만) ─────────
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITAL = re.compile(r"(?<![*\w])_(.+?)_(?!\w)")
_LINK = re.compile(r"(https?://[^\s<]+)")


def _inline(text: str) -> str:
    t = html.escape(text, quote=False)
    t = _BOLD.sub(r"<strong>\1</strong>", t)
    t = _ITAL.sub(r"<em>\1</em>", t)
    return _LINK.sub(r'<a href="\1" target="_blank" rel="noopener noreferrer">\1</a>', t)


def md_to_html(md: str, shift: int = 1) -> str:
    out: list[str] = []
    stack: list[str] = []          # 열린 목록 태그

    def close_lists():
        while stack:
            out.append(f"</{stack.pop()}>")

    para: list[str] = []

    def flush_para():
        if para:
            out.append("<p>" + "<br>".join(_inline(x) for x in para) + "</p>")
            para.clear()

    for raw in (md or "").splitlines():
        line = raw.rstrip()
        s = line.strip()
        if not s:
            flush_para(); close_lists()
            continue
        h = re.match(r"^(#{1,4})\s+(.*)$", s)
        if h:
            flush_para(); close_lists()
            lvl = max(2, min(len(h.group(1)) + shift, 5))
            out.append(f"<h{lvl}>{_inline(h.group(2))}</h{lvl}>")
            continue
        if re.match(r"^(-{3,}|\*{3,})$", s):
            flush_para(); close_lists(); out.append("<hr>")
            continue
        b = re.match(r"^([-*•·])\s+(.*)$", s)
        n = re.match(r"^(\d+)[.)]\s+(.*)$", s)
        if b or n:
            flush_para()
            tag = "ul" if b else "ol"
            if not stack or stack[-1] != tag:
                close_lists(); out.append(f"<{tag}>"); stack.append(tag)
            out.append(f"<li>{_inline((b or n).group(2))}</li>")
            continue
        close_lists()
        para.append(s)
    flush_para(); close_lists()
    return "\n".join(out)
