"""AI 분석: 상세 이미지 읽기와 리뷰 요약.

- OpenAI 호환 /v1/chat/completions 주소면 어디든 쓴다(사내 llama-server, OpenAI, 그 밖의 호환 서버).
  설정은 beautyscope.json 의 "ai" 칸이나 환경변수 BEAUTYSCOPE_AI_BASE_URL / _MODEL / _KEY.
- "api": "internal" 이면 사내 AI Studio 엔드포인트로 보낸다. OpenAI 호환이 아니라서 모델 이름으로 길을 가른다.
  gpt-6.1-terra·gpt-6.2-sol 처럼 게이트웨이가 Azure 배포로 넘기는 모델(azure_models)은
  {base_url}/openai/deployments/{model}/chat/completions?api-version=…(responses 로 부르면 400, Tiumate 코어 2026-12-10 확인),
  나머지 gpt 계열은 {base_url}/openai/responses, gemini 계열은 {base_url}/v1beta/models/{model}:generateContent.
  주소·열쇠는 base_url_env / api_key_env 에 적은 환경변수에서 읽고, env_file 을 주면 그 파일에서 그 이름들만 읽는다.
- 상세 이미지는 화면 순서대로 이어 붙인 긴 그림을 AI 가 글자를 읽을 수 있는 높이로 겹치게 잘라 보낸다.
  한 번에 보낼 장 수를 넘으면 묶음마다 '보이는 내용 옮겨 적기'를 먼저 하고, 마지막에 그 메모를 모아 정리한다.
- 기본 프롬프트는 예전 수집기(frontend/static/js/app.js)에서 쓰던 것을 그대로 가져왔다. 화면에서 고쳐 쓸 수 있다.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Callable, Iterator

DEFAULT_REVIEW_PROMPT = """당신은 화장품 마케팅 전문가입니다. 아래 리뷰 데이터를 보고 다음을 분석해주세요:

1. 고객이 가장 선호하는 제품 특징
2. 개선이 필요한 부분
3. 리뷰에서 반복적으로 등장하는 핵심 키워드
4. 마케팅 메시지에 활용 가능한 표현이나 문구
5. 제품 경쟁력 포인트 요약

각 항목을 명확한 제목과 함께 글머리 기호(•)를 사용한 목록 형식으로 정리해주세요.
표는 사용하지 마세요.
요청한 분석만 제공하고, 추가 제안이나 질문은 하지 마세요."""

DEFAULT_IMAGE_PROMPT = """당신은 화장품 연구원입니다. 제품 상세 이미지를 분석하여 다음 5가지 핵심 정보를 추출해주세요.

**1. 원포인트 (One-Point)**
• 제품을 한마디로 정의하는 메인 카피나 슬로건
• 가장 강조하고 있는 핵심 컨셉

**2. 임상 (Clinical)**
• 효능/효과를 객관적으로 입증하는 임상 시험 결과를 **누락없이** 모두 추출
• 구체적인 수치(%, 개선율, 만족도, 배 증가 등)가 있다면 **반드시 포함**
• **시간 정보 필수**: "사용 전", "사용 직후", "즉시", "1회 사용 후", "X일 후", "X주 후", "X개월 사용" 등 측정 시점이 명시된 경우 **반드시 함께 기록**
• 예시: "사용 2주 후 주름 개선 87%", "즉시 보습력 120% 증가", "4주 사용 후 탄력 개선"
• "검증된", "테스트 완료", "임상 실험", "피부과 테스트" 등의 문구 확인
• ⚠️ **제외**: 단순 가격, 용량, 할인율, 세트 구성 등 판매 정보는 제외

**3. 제형기술 (Formulation Technology)**
• 제형의 특징 (텍스처, 발림성, 흡수력, 마무리감 등)
• 적용된 특수 공법이나 기술 (리포좀, 마이크로 공법, 발효 기술 등)
• 피부 전달 기술이나 흡수 관련 기술

**4. 소재 (Material)**
• 제품의 핵심 성분 (히알루론산, 레티놀, 비타민 등)
• 특허 성분, 독자 개발 원료 등 차별화된 소재 정보
• 성분의 효능이나 원산지 정보

**5. 리뷰 (Review)**
• 상세 페이지 내에 판매자가 선별하여 포함시킨 'Best 리뷰'나 '사용자 후기' 내용
• 실제 사용자의 목소리로 강조된 포인트

**주의사항:**
- 제품명, 가격, 용량, 1+1 구성 등 단순 판매 정보는 제외하세요.
- 수치는 '효능 입증'과 관련된 것만 기록하세요.
- 각 항목은 글머리 기호(•)로 정리해주세요.
- 표는 사용하지 마세요.
- 분석이 불가능한 항목은 "정보 없음"으로 표시하세요."""

# 이미지 묶음이 여러 개일 때 묶음마다 먼저 하는 일. 마지막 정리는 사용자의 프롬프트로 한다.
NOTE_PROMPT = """다음 이미지들은 한 화장품의 상품 상세 페이지를 위에서 아래로 자른 것 중 {part}번째 묶음({total}개 중)입니다.
이 묶음에 보이는 문구 가운데 아래에 해당하는 것을 빠짐없이, 보이는 그대로 옮겨 적으세요.
- 메인 카피·슬로건, 핵심 컨셉
- 임상·시험 결과 (수치와 측정 시점, 시험 기관·대상 수가 보이면 함께)
- 제형·기술·공법 설명
- 성분·원료 이름과 그 설명
- 페이지에 실린 사용 후기
가격, 용량, 할인, 세트 구성 같은 판매 정보는 빼세요. 해당 내용이 없으면 '없음'이라고만 쓰세요. 해석하거나 덧붙이지 마세요."""


@dataclass
class AIConfig:
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    timeout: float = 600.0
    extra_body: dict = field(default_factory=dict)   # 예: {"chat_template_kwargs": {"enable_thinking": false}}
    images_per_call: int = 6         # 한 번에 보낼 이미지 조각 수
    image_width: int = 1000          # 조각 폭(px). 넓으면 줄인다
    chunk_height: int = 1600         # 조각 높이(px). 이 정도면 작은 글자도 읽힌다
    overlap: int = 120               # 조각끼리 겹치는 높이 (줄이 잘려 빠지지 않게)
    max_chunks: int = 60             # 상품 하나에서 보낼 최대 조각 수
    review_chars: int = 30000        # 리뷰 분석에 넣을 최대 글자 수
    max_tokens: int = 4000
    api: str = "openai"              # "openai"(OpenAI 호환) 또는 "internal"(사내 AI Studio)
    reasoning_effort: str = "low"    # internal gpt 계열에 보내는 reasoning.effort
    thinking_budget: int = 0         # internal gemini 계열 thinkingBudget
    verify_ssl: bool = True
    azure_models: list = field(default_factory=lambda: ["gpt-6.1-terra", "gpt-6.2-sol"])
    azure_api_version: str = "2025-04-01-preview"

    @property
    def ready(self) -> bool:
        return bool(self.base_url and self.model)


def read_env_file(path: str, names: set[str]) -> dict[str, str]:
    """KEY=VALUE 꼴 파일에서 names 에 든 이름만 읽는다. 파일이 없으면 빈 사전."""
    out: dict[str, str] = {}
    try:
        lines = Path(os.path.expanduser(path)).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        if k in names:
            out[k] = v.strip().strip("'\"").strip()
    return out


def ai_config(cfg: dict) -> AIConfig:
    raw = dict(cfg.get("ai") or {})
    conf = AIConfig(**{k: v for k, v in raw.items() if k in AIConfig.__dataclass_fields__})
    key_env, url_env, ssl_env = raw.get("api_key_env"), raw.get("base_url_env"), raw.get("verify_ssl_env")
    names = {n for n in (key_env, url_env, ssl_env) if n}
    env = read_env_file(raw["env_file"], names) if raw.get("env_file") and names else {}
    env.update({n: os.environ[n] for n in names if os.environ.get(n)})
    if url_env and env.get(url_env):
        conf.base_url = env[url_env]
    if key_env and env.get(key_env):
        conf.api_key = env[key_env]
    if ssl_env and env.get(ssl_env):
        conf.verify_ssl = env[ssl_env].strip().lower() not in {"0", "false", "no"}
    conf.base_url = os.environ.get("BEAUTYSCOPE_AI_BASE_URL", conf.base_url).rstrip("/")
    conf.model = os.environ.get("BEAUTYSCOPE_AI_MODEL", conf.model)
    conf.api_key = os.environ.get("BEAUTYSCOPE_AI_KEY", conf.api_key)
    return conf


class AIError(RuntimeError):
    pass


def chat(conf: AIConfig, messages: list[dict], max_tokens: int | None = None) -> str:
    """OpenAI 호환 채팅 요청 한 번. 응답 글자만 돌려준다."""
    if not conf.ready:
        raise AIError("AI 주소와 모델이 설정되지 않았어요. beautyscope.json 의 \"ai\" 칸을 채워 주세요.")
    if conf.api == "internal":
        return clean_text(_internal_chat(conf, messages, max_tokens or conf.max_tokens))
    body = {"model": conf.model, "messages": messages, "max_tokens": max_tokens or conf.max_tokens,
            **(conf.extra_body or {})}
    url = conf.base_url + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if conf.api_key:
        headers["Authorization"] = f"Bearer {conf.api_key}"
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=conf.timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise AIError(f"AI 서버가 {e.code} 로 거절했어요: {detail}") from e
    except urllib.error.URLError as e:
        raise AIError(f"AI 서버에 닿지 못했어요 ({conf.base_url}): {e.reason}") from e
    try:
        text = data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as e:
        raise AIError(f"AI 응답 모양이 예상과 달라요: {str(data)[:200]}") from e
    return clean_text(text)


def _post_json(conf: AIConfig, url: str, body: dict) -> dict:
    headers = {"Content-Type": "application/json"}
    if conf.api_key:
        headers["Authorization"] = f"Bearer {conf.api_key}"
    ctx = None
    if not conf.verify_ssl:
        import ssl
        ctx = ssl._create_unverified_context()
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=conf.timeout, context=ctx) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise AIError(f"AI 서버가 {e.code} 로 거절했어요: {detail}") from e
    except urllib.error.URLError as e:
        raise AIError(f"AI 서버에 닿지 못했어요: {e.reason}") from e


def _parts(content) -> list[tuple[str, str]]:
    """OpenAI 형식 content 를 (종류, 값) 목록으로. 종류는 text 또는 image(data URL)."""
    if isinstance(content, str):
        return [("text", content)]
    out = []
    for p in content or []:
        if p.get("type") == "text":
            out.append(("text", p.get("text") or ""))
        elif p.get("type") == "image_url":
            out.append(("image", (p.get("image_url") or {}).get("url") or ""))
    return out


def _internal_chat(conf: AIConfig, messages: list[dict], max_tokens: int) -> str:
    """사내 AI Studio 엔드포인트. OpenAI 형식 messages 를 모델 계열 형식으로 바꿔 보낸다."""
    system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system" and isinstance(m.get("content"), str))
    turns = [m for m in messages if m.get("role") != "system"]
    model = conf.model.lower()
    if model in {m.lower() for m in conf.azure_models}:
        body = {"messages": messages, "max_completion_tokens": max_tokens}
        if conf.reasoning_effort:
            body["reasoning_effort"] = conf.reasoning_effort
        data = _post_json(conf, f"{conf.base_url}/openai/deployments/{conf.model}/chat/completions"
                                f"?api-version={conf.azure_api_version}", body)
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise AIError(f"AI 응답 모양이 예상과 달라요: {str(data)[:200]}") from e
    if model.startswith("gpt"):
        items = []
        for m in turns:
            kind = "output_text" if m.get("role") == "assistant" else "input_text"
            items.append({"role": m.get("role", "user"), "content": [
                {"type": kind, "text": v} if t == "text" else {"type": "input_image", "image_url": v}
                for t, v in _parts(m.get("content"))]})
        body = {"model": conf.model, "input": items, "max_output_tokens": max_tokens}
        if system:
            body["instructions"] = system
        if conf.reasoning_effort:
            body["reasoning"] = {"effort": conf.reasoning_effort}
        data = _post_json(conf, conf.base_url + "/openai/responses", body)
        if isinstance(data.get("output_text"), str) and data["output_text"]:
            return data["output_text"]
        texts = [c.get("text", "") for item in data.get("output") or [] if item.get("type") == "message"
                 for c in item.get("content") or [] if c.get("type") == "output_text"]
        if not texts:
            raise AIError(f"AI 응답에 글이 없어요 (상태 {data.get('status')}, {str(data.get('incomplete_details'))[:120]})")
        return "\n".join(t for t in texts if t)
    if model.startswith("gemini"):
        contents = []
        for m in turns:
            parts = []
            for t, v in _parts(m.get("content")):
                if t == "text":
                    parts.append({"text": v})
                else:
                    head, _, b64 = v.partition(",")
                    mime = head.removeprefix("data:").split(";")[0] or "image/jpeg"
                    parts.append({"inlineData": {"mimeType": mime, "data": b64}})
            contents.append({"role": "model" if m.get("role") == "assistant" else "user", "parts": parts})
        body = {"contents": contents, "generationConfig": {
            "maxOutputTokens": max_tokens, "thinkingConfig": {"thinkingBudget": conf.thinking_budget}}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        data = _post_json(conf, f"{conf.base_url}/v1beta/models/{conf.model}:generateContent", body)
        try:
            parts = data["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError, TypeError) as e:
            raise AIError(f"AI 응답 모양이 예상과 달라요: {str(data)[:200]}") from e
        return "\n".join(p.get("text", "") for p in parts if p.get("text"))
    raise AIError(f"사내 엔드포인트는 gpt·gemini 계열 모델만 부를 수 있어요 (지금: {conf.model})")


def clean_text(text: str) -> str:
    """생각 과정 꼬리표를 지우고, 마크다운에서 취소선으로 보이는 '~' 를 범위 표시 '-' 로 바꾼다."""
    import re
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    text = re.sub(r"(?<=\d)\s*~\s*(?=\d)", "-", text)
    return text.replace("~", "-")


# ── 이미지 조각 ──────────────────────────────────────
def _jpeg_data_url(img) -> str:
    buf = BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def image_chunks(files: list[Path], width: int = 1000, chunk_height: int = 1600, overlap: int = 120,
                 limit: int = 60) -> Iterator:
    """조각 그림들을 세로로 이어 붙였다고 보고, 폭을 맞춘 뒤 chunk_height 높이로 겹치게 잘라 낸다.
    긴 그림 전체를 메모리에 올리지 않도록 아래로 흘려 보내며 자른다."""
    from PIL import Image
    buf = None
    made = 0
    for f in files:
        try:
            with Image.open(f) as im:
                im = im.convert("RGB")
                if im.width > width:
                    im = im.resize((width, max(1, round(im.height * width / im.width))))
                piece = im.copy()
        except OSError:
            continue
        if buf is None:
            buf = piece
        else:
            w = max(buf.width, piece.width)
            joined = Image.new("RGB", (w, buf.height + piece.height), "white")
            joined.paste(buf, (0, 0))
            joined.paste(piece, (0, buf.height))
            buf = joined
        while buf.height >= chunk_height + overlap:
            yield buf.crop((0, 0, buf.width, chunk_height))
            made += 1
            if made >= limit:
                return
            buf = buf.crop((0, chunk_height - overlap, buf.width, buf.height))
    if buf is not None and made < limit and buf.height > overlap:
        yield buf


def image_files(folder: Path) -> tuple[list[Path], str]:
    """분석할 그림: 상세 이미지 조각(화면 순서)이 있으면 그것, 없으면 상품 사진 갤러리."""
    manifest = folder / "images.json"
    if not manifest.exists():
        return [], ""
    m = json.loads(manifest.read_text(encoding="utf-8"))
    pieces = [folder / r["file"] for r in m.get("pieces") or [] if r.get("file")]
    if pieces:
        return [p for p in pieces if p.exists()], "detail"
    gallery = [folder / r["file"] for r in m.get("gallery") or [] if r.get("file")]
    return [p for p in gallery if p.exists()], "gallery"


def _gallery_images(files: list[Path], side: int, limit: int) -> list:
    from PIL import Image
    out = []
    for f in files[:limit]:
        try:
            with Image.open(f) as im:
                im = im.convert("RGB")
                im.thumbnail((side, side))
                out.append(im.copy())
        except OSError:
            continue
    return out


def _product_line(product: dict) -> str:
    bits = [product.get("brand") or "", product.get("name") or ""]
    return " ".join(b for b in bits if b).strip() or product.get("product_id", "")


def analyze_images(chat_fn: Callable, conf: AIConfig, product: dict, folder: Path, prompt: str,
                   progress: Callable[[str], None] = lambda _t: None) -> tuple[str, dict]:
    files, source = image_files(folder)
    if not files:
        raise ValueError("받아 둔 이미지가 없어요. 수집에서 '상세 이미지'를 켜고 먼저 받아 주세요.")
    progress("이미지 자르는 중")
    if source == "detail":
        chunks = list(image_chunks(files, conf.image_width, conf.chunk_height, conf.overlap, conf.max_chunks))
    else:
        chunks = _gallery_images(files, max(conf.image_width, conf.chunk_height), conf.max_chunks)
    if not chunks:
        raise ValueError("이미지를 열지 못했어요.")
    n = max(1, conf.images_per_call)
    batches = [chunks[i:i + n] for i in range(0, len(chunks), n)]
    head = f"상품: {_product_line(product)}\n\n"
    meta = {"source": source, "files": len(files), "chunks": len(chunks), "calls": 0,
            "truncated": len(chunks) >= conf.max_chunks}

    def content(text: str, imgs: list) -> list[dict]:
        return [{"type": "text", "text": text}] + [
            {"type": "image_url", "image_url": {"url": _jpeg_data_url(im)}} for im in imgs]

    if len(batches) == 1:
        progress(f"이미지 {len(chunks)}장 읽는 중")
        meta["calls"] = 1
        return chat_fn([{"role": "user", "content": content(head + prompt, batches[0])}]), meta

    notes = []
    for i, b in enumerate(batches, 1):
        progress(f"이미지 묶음 {i}/{len(batches)} 읽는 중")
        note = chat_fn([{"role": "user", "content": content(head + NOTE_PROMPT.format(part=i, total=len(batches)), b)}],
                       max_tokens=2000)
        notes.append(f"[묶음 {i}]\n{note}")
        meta["calls"] += 1
    progress("묶음 메모를 모아 정리하는 중")
    final = chat_fn([{"role": "user", "content":
                      head + "아래는 이 상품의 상세 페이지를 위에서부터 묶음별로 옮겨 적은 메모입니다. "
                             "이 메모만 근거로 다음 요청에 답하세요.\n\n" + prompt + "\n\n---\n\n" + "\n\n".join(notes)}])
    meta["calls"] += 1
    meta["notes"] = notes
    return final, meta


def review_text(reviews: list[dict], budget: int) -> tuple[str, int]:
    """최신 리뷰부터 글자 수 한도까지 담는다. (글, 담은 리뷰 수)"""
    lines, used = [], 0
    for r in reviews:
        t = " ".join((r.get("text") or "").split())
        if not t:
            continue
        star = f"★{r['rating']:g} " if r.get("rating") is not None else ""
        extra = " · ".join(x for x in (r.get("skin_info"), r.get("option")) if x)
        line = f"- [{r.get('date') or ''}] {star}{t}" + (f" ({extra})" if extra else "")
        if used + len(line) > budget and lines:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines), len(lines)


def analyze_reviews(chat_fn: Callable, conf: AIConfig, product: dict, reviews: list[dict], stats: dict,
                    prompt: str, progress: Callable[[str], None] = lambda _t: None) -> tuple[str, dict]:
    if not reviews:
        raise ValueError("저장된 리뷰가 없어요. 수집에서 '리뷰'를 켜고 먼저 받아 주세요.")
    text, used = review_text(reviews, conf.review_chars)
    dist = ", ".join(f"{k}점 {v}개" for k, v in (stats.get("rating_dist") or {}).items())
    head = (f"상품: {_product_line(product)}\n"
            f"저장된 리뷰 {len(reviews)}개 중 최신 {used}개를 넣었습니다"
            f" ({stats.get('oldest') or '?'} - {stats.get('latest') or '?'})."
            + (f" 평점 분포: {dist}." if dist else "") + "\n\n")
    progress(f"리뷰 {used}개 읽는 중")
    out = chat_fn([{"role": "system", "content": "You are a helpful assistant that analyzes product reviews."},
                   {"role": "user", "content": head + prompt + "\n\nReviews:\n" + text}])
    return out, {"reviews_total": len(reviews), "reviews_used": used}
