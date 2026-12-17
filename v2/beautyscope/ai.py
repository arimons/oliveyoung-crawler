"""AI 분석: 상세 이미지 읽기와 리뷰 요약.

- OpenAI 호환 /v1/chat/completions 주소면 어디든 쓴다(사내 llama-server, OpenAI, 그 밖의 호환 서버).
  설정은 beautyscope.json 의 "ai" 칸이나 환경변수 BEAUTYSCOPE_AI_BASE_URL / _MODEL / _KEY.
- "api": "internal" 이면 사내 AI Studio 엔드포인트로 보낸다. OpenAI 호환이 아니라서 모델 이름으로 길을 가른다.
  gpt-6.1-terra·gpt-6.2-sol 처럼 게이트웨이가 Azure 배포로 넘기는 모델(azure_models)은
  {base_url}/openai/deployments/{model}/chat/completions?api-version=…(responses 로 부르면 400, Tiumate 코어 2026-12-10 확인),
  나머지 gpt 계열은 {base_url}/openai/responses, gemini 계열은 {base_url}/v1beta/models/{model}:generateContent.
  주소·열쇠는 base_url_env / api_key_env 에 적은 환경변수에서 읽고, env_file 을 주면 그 파일에서 그 이름들만 읽는다.
- 상세 이미지는 화면 순서대로 이어 붙인 긴 그림을 GPT 입력 한도(긴 변 2048px) 바로 아래 높이 안에서,
  배경색이 바뀌는 섹션 경계나 여백에서 잘라 보낸다(image_chunks).
  한 번에 보낼 장 수를 넘으면 묶음마다 '보이는 내용 옮겨 적기'를 먼저 하고, 마지막에 그 메모를 모아 정리한다.
- 기본 프롬프트는 제형 연구원 관점(전성분·임상 수치·RTB, 리뷰는 사용 체감만)으로 2026-12-13에 새로 썼다. 화면에서 고쳐 쓸 수 있다.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Callable, Iterator

DEFAULT_REVIEW_PROMPT = """화장품 제형 연구팀이 경쟁 제품의 사용 체감을 검토할 자료를 정리합니다.
아래 리뷰에서 제형 개발에 참고할 '사용 체감'만 골라 정리하세요.
결과의 첫 절은 제품 분석 슬라이드 우측 칸에 그대로 붙입니다.

[버릴 것]
배송, 포장·파손, 가격·할인·행사, 선물·쇼핑 경험, 재구매 의사만 있는 글, 체험단·광고 문구,
"좋아요", "잘 쓰고 있어요"처럼 무엇이 좋은지 없는 칭찬. 이런 리뷰는 분석에 쓰지 마세요.

[모을 것]
발림성·퍼짐, 텍스처·점도, 흡수 속도, 마무리감(촉촉·보송·매트·윤광), 끈적임·유분감,
보습 지속·속건조, 밀림·뭉침, 백탁·톤업 정도, 메이크업 궁합(베이스 전후, 화장 지속),
자극(따가움·눈시림·트러블), 효능 체감(진정·결·톤·탄력을 실제로 느꼈는지, 언제부터), 향,
계절·피부타입에 따른 차이. 괄호 안 피부 정보·도움 수가 있으면 함께 봅니다.

[출력 형식]
## 슬라이드 요약 (우측 칸)
● 리뷰 체감 한 줄 요약
● 긍정 체감 상위 2-3개를 한 줄씩 (비중: 다수 / 반복 언급)
● 부정 체감 1-2개를 한 줄씩. 소수여도 제형 문제(밀림, 백탁, 자극 등)면 '소수(제형 주의)'로 표시
● 제형 개발 시사점 한 줄
각 줄은 40자 안팎으로 짧게 씁니다.

## 긍정 체감
### 항목 이름 (다수 / 반복 언급 등 비중 표기)
• 무엇이 어떻게 좋은지 한 줄
• "리뷰 원문 짧은 인용" (피부 정보가 있으면 함께)

## 부정 체감
긍정과 같은 형식. 소수 의견이어도 제형 문제면 남기고 '소수(제형 주의)'라고 표시하세요.

## 피부타입·조건별 차이
리뷰에 근거가 있을 때만 씁니다. 없으면 이 절을 빼세요.

## 제형 개발 시사점
3-5개. 단순 요약이 아니라 처방·사용감 설계에서 참고하거나 피해야 할 점을 구체적으로 쓰고, 근거가 된 체감 항목을 괄호로 붙이세요.

[규칙]
- 리뷰에 있는 내용만 씁니다. 추측하거나 일반론을 덧붙이지 마세요.
- 많이 언급된 항목부터 쓰되, 정확한 개수를 억지로 세어 지어내지 말고 '다수 / 반복 언급 / 소수' 같은 상대 비중을 씁니다.
- 인용은 원문을 고치지 말고 짧게 자릅니다.
- 표는 쓰지 말고, 요청한 내용 밖의 제안이나 질문은 하지 마세요."""

DEFAULT_IMAGE_PROMPT = """화장품 제형 연구팀이 경쟁 제품을 분석할 슬라이드 한 장(제품 하나)의 초안을 작성합니다.
상품 사진(캐러셀)·상세 페이지 이미지, 상품 정보(고시·설명 글)와 전성분을 근거로 각 절을 채우세요.
1-5절은 PPT 슬라이드 칸에 그대로 붙이므로 정해진 줄 수를 지키고, 6절은 슬라이드 밖 부록입니다.
여러 제품을 묶어 파는 상품이면 3-4절을 제품마다 나눠 쓰세요.

## 1. 슬라이드 제목
[출시 YY.MM] 제품명 (판매가 / 용량) 한 줄. 상품 정보에 있는 값만 쓰고, 출시 시점을 모르면 [출시 ?]로 둡니다.

## 2. 핵심 이미지 (상단 띠, 2줄)
첫 줄: "브랜드의 핵심 이미지: …" — 이 제품이 기대는 브랜드 정체성 한 줄
둘째 줄: 그 정체성이 이 제품에서 어떻게 드러나는지 한 줄
낯선 브랜드나 신규 브랜드면 둘째 줄 대신 브랜드 설명(출신 국가, 주력 카테고리, 포지션)을 쓰고,
페이지에 없는 일반 정보로 쓴 부분은 끝에 "(확인 필요)"를 붙입니다.

## 3. 인사이트 (한 줄)
"인사이트 : …" 한 문장(60자 안팎). 단순 제품 요약은 피하고, 처방·소구 방식에서 벤치마킹할 차별점이나 한계점 1가지를 짚으세요.

## 4. 제형 성분 분석 (좌측 칸)
**제품명**
메인 카피를 한 줄로(페이지 원문)
● 제형 타입 추정: 전성분 상위 성분과 제품 사진의 외관·용기를 함께 보고 골격(O/W·W/O 에멀전, 실리콘 고분산, 수계 젤, 오일·밤 등)과 근거 성분 2-3개. 추정이면 "추정"이라고 씁니다
● 핵심 성분: 강조 성분의 표기 함량(%, ppm)과 전성분상 순서. 통상 1% 이하 원료(향료·고전 방부제 등) 위치를 참고해 대략적 함량 구간을 가늠하되, 1,2-헥산다이올 같은 다기능 원료는 1% 이상일 수 있으므로 단정하지 말고 "(추정)"으로 표기
● 주장과 전성분이 어긋나는 곳: 강조 성분이 전성분 순서상 명백히 미량이거나 이름·단위가 다른 경우만 적고, 없으면 이 줄을 뺍니다
● 처방 특이점: 유화·가용화 체계, 폴리올·오일·실리콘 조합, pH·안정도 민감 성분(비타민C·레티놀·산 등) 대응, 캡슐·DDS·특이 원료 위주로 짚고, 무첨가(클린·프리) 표기는 눈에 띌 때만 덧붙입니다
4-6줄, 줄마다 50자 안팎. 전성분 원문은 옮겨 적지 마세요(따로 붙입니다).

## 5. 기술 소통 특징 (우측 칸, 효능·소재)
● 대표 효능 주장 → 근거(성분·함량, 기술·공법, 임상) 짝 2-4줄
● 대표 임상 수치 2-3개: 수치, 측정 시점, 대상 수
● 소구 방식: B&A 이미지, 사용법 영상·GIF, 성분 시각화, 인증·테스트 표기(피부과 테스트, 저자극, 비건, Free of …)
● 브랜드 공통으로 쓰는 클레임이 보이면 따로 한 줄
6-9줄, 줄마다 50자 안팎.

## 6. 부록: 임상·효능 수치 전체
보이는 효능 근거를 빠짐없이 한 줄씩. 각 줄에 보이는 만큼 함께 씁니다.
• 수치와 항목(원문 그대로), 측정 시점, 시험 방식(기기 측정 / 전문가 평가 / 자가 설문), 대상 수, 시험 기관, 시험 기간, 각주 조건
• 기능성 심사·보고(미백·주름·SPF/PA)
설문 만족도는 '(설문)'으로 표시합니다.

[규칙]
- 이미지, 전성분, 상품 정보에 보이는 것만 씁니다(2절의 "(확인 필요)" 표시 부분만 예외). 수치·성분명은 원문 그대로 옮기세요.
- 할인, 세트 구성 같은 판매 정보는 1절 밖에서는 빼세요.
- 표는 쓰지 마세요. 해당 내용이 없는 절은 "정보 없음"이라고만 쓰세요."""

# 이미지 묶음이 여러 개일 때 묶음마다 먼저 하는 일. 마지막 정리는 사용자의 프롬프트로 한다.
NOTE_PROMPT = """다음 이미지들은 한 화장품의 상품 사진(캐러셀)과 상세 페이지를 위에서 아래로 자른 조각 가운데 {part}번째 묶음({total}개 중)입니다.
이 묶음에서 아래에 해당하는 문구와 시각 정보를 빠짐없이, 보이는 그대로 옮겨 적으세요.
- 메인 카피·슬로건, 핵심 컨셉
- 임상·효능 수치와 그 조건(측정 시점, 시험 방식, 대상 수, 시험 기관, 각주의 작은 글씨까지)
- 기능성·인증 표시(미백·주름·SPF/PA, 피부 자극 테스트 등)
- 효능 주장과 그 근거로 내세운 성분·기술
- 제형·텍스처·공법 설명 및 사진에서 확인되는 제형 외관(투명 젤·불투명 크림·이층상·캡슐·거품 등)·용기 형태(스포이드·에어리스 펌프·튜브·패드 등)
- 성분·원료 이름과 함량 표기, 그 설명
- 브랜드 소개 문구, 소구 방식(사용 전후 비교 사진, 사용법 안내, 인증·테스트 배지, Free of 표기)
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
    chunk_height: int = 2000         # 조각 최대 높이(px). GPT 긴 변 한도 2048 바로 아래
    overlap: int = 120               # 경계를 못 찾아 그냥 자를 때만 겹치는 높이
    max_chunks: int = 200            # 상품 하나에서 보낼 최대 조각 수 (안전장치)
    gallery_max: int = 12            # 함께 분석할 상품 사진(캐러셀) 최대 장 수
    gallery_side: int = 1500         # 상품 사진 긴 변(px)
    review_chars: int = 45000        # 리뷰 분석에 넣을 최대 글자 수
    max_tokens: int = 4000
    report_max_tokens: int = 16000   # 상세 이미지 분석의 마지막 정리. 묶음 상품은 제품마다 칸을 채워 길다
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
            choice = data["choices"][0]
            text = choice["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise AIError(f"AI 응답 모양이 예상과 달라요: {str(data)[:200]}") from e
        if not text.strip():
            why = choice.get("finish_reason")
            hint = " 출력 한도에 걸렸어요(max_tokens·report_max_tokens 를 올려 주세요)." if why == "length" else ""
            raise AIError(f"AI 응답이 비어 있어요 (finish_reason={why}).{hint}")
        return text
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


# 경계 찾기 기준. 행을 폭 _PROBE_W 로 줄여서 본다.
_PROBE_W = 64
_SECTION_JUMP = 28    # 위아래 행의 배경색(행 색의 중앙값) 차이(0-255)가 이보다 크면 섹션 경계
_FLAT_SPREAD = 12     # 한 행 안 밝기 차이가 이보다 작으면 글자 없는 여백 행
_FLAT_RUN = 6         # 여백 행이 이만큼 이어져야 자를 자리로 본다


def _row_profile(img):
    """행마다 (배경색, 밝기 편차). 배경색은 행 색의 채널별 중앙값이라 흩어진 글자에 흔들리지 않는다."""
    small = img.resize((_PROBE_W, img.height))
    px = list(small.getdata())
    mid = _PROBE_W // 2
    rows = []
    for y in range(img.height):
        row = px[y * _PROBE_W:(y + 1) * _PROBE_W]
        bg = tuple(sorted(c[k] for c in row)[mid] for k in range(3))
        lum = [(r * 3 + g * 6 + b) // 10 for r, g, b in row]
        rows.append((bg, max(lum) - min(lum)))
    return rows


def find_cut(img, lo: int, hi: int) -> tuple[int, str]:
    """[lo, hi] 안에서 자를 행과 이유. 섹션 경계(배경색이 확 바뀜) → 여백 행 → 없으면 hi.
    아래쪽(hi 쪽) 후보를 고른다. 조각 수를 줄이고 한 장에 최대한 담기 위해서다."""
    rows = _row_profile(img.crop((0, lo - 1, img.width, hi + 1)))
    best_jump, flat_run, best_flat = None, 0, None
    for i in range(1, len(rows)):
        (prev, _), (cur, spread) = rows[i - 1], rows[i]
        if sum(abs(a - b) for a, b in zip(prev, cur)) / 3 >= _SECTION_JUMP:
            best_jump = lo - 1 + i
        flat_run = flat_run + 1 if spread < _FLAT_SPREAD else 0
        if flat_run >= _FLAT_RUN:
            best_flat = lo - 1 + i - flat_run // 2     # 여백 띠의 가운데
    if best_jump is not None and best_jump <= hi:
        return best_jump, "section"
    if best_flat is not None and best_flat <= hi:
        return best_flat, "blank"
    return hi, "hard"


def image_chunks(files: list[Path], width: int = 1000, max_height: int = 2000, overlap: int = 120,
                 limit: int = 200, stats: dict | None = None) -> Iterator:
    """조각 그림들을 세로로 이어 붙였다고 보고, 한 장이 max_height 를 넘지 않게 잘라 낸다.
    GPT 계열은 긴 변 2048px 안쪽이면 줄이지 않고 읽으므로 그보다 조금 작게 둔다(예전 수집기 ai_service 2000px).
    자르는 자리는 예전 수집기처럼 배경색이 확 바뀌는 섹션 경계를 먼저 찾고(product_detail_crawler
    _split_images_by_context), 없으면 글자 없는 여백 행, 그것도 없으면 max_height 에서 겹치게 자른다.
    섹션·여백에서 자르면 문장이 끊기지 않으니 겹치지 않는다. 긴 그림 전체를 메모리에 올리지 않고 흘려 보낸다."""
    from PIL import Image
    min_height = max_height // 2       # 이보다 짧게는 자르지 않는다 (조각이 너무 잘게 나뉘지 않게)
    stats = stats if stats is not None else {}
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
            joined.paste(piece, ((w - piece.width) // 2, buf.height))
            buf = joined
        while buf.height > max_height:
            cut, why = find_cut(buf, min_height, max_height)
            stats[why] = stats.get(why, 0) + 1
            yield buf.crop((0, 0, buf.width, cut))
            made += 1
            if made >= limit:
                stats["truncated"] = True
                return
            back = overlap if why == "hard" else 0
            buf = buf.crop((0, cut - back, buf.width, buf.height))
    if buf is not None and made < limit and buf.height > overlap:
        yield buf


def image_files(folder: Path) -> tuple[list[Path], list[Path]]:
    """분석할 그림: (상세 이미지 조각(화면 순서), 상품 사진(캐러셀)). 둘 다 분석한다(2026-12-14 사용자 요청).
    예전에는 상세 조각이 있으면 사진을 건너뛰었는데, 아마존·세포라는 캐러셀 사진에 핵심 소구가 많다."""
    manifest = folder / "images.json"
    if not manifest.exists():
        return [], []
    m = json.loads(manifest.read_text(encoding="utf-8"))
    pieces = [folder / r["file"] for r in m.get("pieces") or [] if r.get("file")]
    gallery = [folder / r["file"] for r in m.get("gallery") or [] if r.get("file")]
    return [p for p in pieces if p.exists()], [p for p in gallery if p.exists()]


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


# 상품 정보 표에서 분석에 넣지 않는 칸(전성분은 따로 넣고, 나머지는 판매·연락처 정보)
_INFO_SKIP = re.compile(r"성분|ingredient|전화|품질보증|^asin$|^item$|package dimension|best sellers rank|^size$", re.I)
# extra 에서 분석에 넣는 글: 올리브영 상품 설명 글, 세포라 하이라이트·핵심 성분 설명, 아마존 'Customers say' 요약
_INFO_EXTRA = (("description_text", "상품 설명"), ("highlights", "하이라이트"),
               ("ingredient_highlights", "핵심 성분 설명"), ("customers_say", "구매자 요약(사이트 제공)"))


def product_info_text(product: dict, budget: int = 6000) -> str:
    """'상품 정보' 탭의 글(한국 상품정보 고시, 서양 사이트 Details·How To Use 등)을 분석 입력용 한 덩이로.
    서양 사이트는 효능 주장이 이미지보다 이 글에 많다(2026-12-14 사용자 요청으로 이미지 분석 입력에 넣음)."""
    lines: list[str] = []
    for table in product.get("notice") or []:
        for k, v in (table.get("items") or {}).items():
            text = " ".join(str(v).split())
            if text and not _INFO_SKIP.search(k.strip()):
                lines.append(f"- {k.strip()}: {text[:2000]}")
    extra = product.get("extra") or {}
    for key, label in _INFO_EXTRA:
        v = extra.get(key)
        if isinstance(v, list):
            v = " / ".join(" ".join(str(x).split()) for x in v if x)
        text = " ".join(str(v or "").split())
        if text:
            lines.append(f"- {label}: {text[:2000]}")
    out, used = [], 0
    for line in lines:
        if used + len(line) > budget:
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(out)


def _product_facts(product: dict) -> str:
    """AI 에 주는 상품 정보 한 덩이: 이름, 가격, 용량, 카테고리, 평점. 슬라이드 제목 줄에 쓴다."""
    lines = [f"상품: {_product_line(product)}"]
    cur = product.get("currency") or ""
    if product.get("price") is not None:
        lp = product.get("list_price")
        lines.append(f"판매가: {product['price']:,} {cur}".rstrip()
                     + (f" (정가 {lp:,} {cur})".rstrip() if lp and lp != product["price"] else ""))
    for table in product.get("notice") or []:
        for k, v in (table.get("items") or {}).items():
            if "용량" in k or "중량" in k:
                lines.append(f"용량: {' '.join(str(v).split())[:80]}")
                break
    if product.get("category"):
        lines.append(f"카테고리: {product['category']}")
    if product.get("rating") is not None:
        lines.append(f"사이트 평점: {product['rating']} (리뷰 {product.get('review_count') or '?'}개)")
    return "\n".join(lines)


def _digest(parts) -> str:
    h = hashlib.sha1()
    for part in parts:
        h.update(str(part).encode("utf-8")); h.update(b"\0")
    return h.hexdigest()[:16]


def norm_prompt(text: str) -> str:
    """줄바꿈(브라우저는 CRLF 로 보낸다)과 앞뒤 공백만 다르면 같은 지시문."""
    return "\n".join(line.rstrip() for line in (text or "").replace("\r\n", "\n").strip().split("\n"))


def image_inputs(product: dict, folder: Path) -> dict:
    """이미지 분석에 들어가는 재료의 지문. 다시 분석할 때 지난번과 무엇이 바뀌었는지 비교한다(2026-12-15 사용자 요청)."""
    detail, gallery = image_files(folder)
    files = detail + gallery
    ings = " ".join((product.get("ingredients") or "").split())
    return {"images": _digest(f"{f.relative_to(folder)}:{f.stat().st_size}" for f in files),
            "n_images": len(files), "info": _digest([product_info_text(product), ings])}


def review_inputs(reviews: list[dict]) -> dict:
    """리뷰 분석 재료의 지문. 순서와 상관없이 같은 리뷰 묶음이면 같다."""
    return {"reviews": _digest(sorted(f"{r.get('review_id')}:{r.get('text') or ''}" for r in reviews)),
            "n_reviews": len(reviews)}


def input_changes(kind: str, prev: dict, now: dict, prompt: str, model: str) -> tuple[list[str], bool]:
    """지난 분석(prev: analyses 한 줄)과 지금 재료(now: image_inputs·review_inputs)·지시문·모델을 비교한다.
    (바뀐 것 목록, 내용까지 비교했는지). 지문이 없는 예전 결과는 장수·개수와 지시문·모델만 비교한다."""
    meta = prev.get("meta") or {}
    was = meta.get("inputs") or {}
    out: list[str] = []
    if kind == "image":
        a, b = was.get("n_images", meta.get("files")), now["n_images"]
        if a is not None and a != b:
            out.append(f"이미지 {a}→{b}장")
        elif was and was.get("images") != now["images"]:
            out.append("이미지")
        if was and was.get("info") != now["info"]:
            out.append("상품 정보·전성분")
    else:
        a, b = was.get("n_reviews", meta.get("reviews_total")), now["n_reviews"]
        if a is not None and a != b:
            out.append(f"리뷰 {a}→{b}개")
        elif was and was.get("reviews") != now["reviews"]:
            out.append("리뷰 내용")
    if norm_prompt(prev.get("prompt") or "") != norm_prompt(prompt):
        out.append("지시문")
    if model and prev.get("model") and prev["model"] != model:
        out.append(f"모델 {prev['model']}→{model}")
    return out, bool(was)


def analyze_images(chat_fn: Callable, conf: AIConfig, product: dict, folder: Path, prompt: str,
                   progress: Callable[[str], None] = lambda _t: None) -> tuple[str, dict]:
    detail, gallery = image_files(folder)
    if not detail and not gallery:
        raise ValueError("받아 둔 이미지가 없어요. 수집에서 '상세 이미지 · 사진'을 켜고 먼저 받아 주세요.")
    progress("이미지 자르는 중")
    photos = _gallery_images(gallery, conf.gallery_side, min(conf.gallery_max, conf.max_chunks))   # 캐러셀 먼저
    cuts: dict = {}
    pieces = list(image_chunks(detail, conf.image_width, conf.chunk_height, conf.overlap,
                               max(0, conf.max_chunks - len(photos)), cuts)) if detail and len(photos) < conf.max_chunks else []
    chunks = photos + pieces
    source = "+".join(x for x, n in (("gallery", photos), ("detail", pieces)) if n)
    if not chunks:
        raise ValueError("이미지를 열지 못했어요.")
    n = max(1, conf.images_per_call)
    batches = [chunks[i:i + n] for i in range(0, len(chunks), n)]
    head = _product_facts(product) + "\n\n"
    ings = " ".join((product.get("ingredients") or "").split())
    info = product_info_text(product)
    tail = (f"\n\n[상품 정보]\n{info}" if info else "") + (f"\n\n[전성분]\n{ings}" if ings else "\n\n[전성분]\n수집되지 않음")
    meta = {"source": source, "files": len(detail) + len(gallery), "photos": len(photos), "chunks": len(chunks),
            "inputs": image_inputs(product, folder), "calls": 0, "truncated": bool(cuts.get("truncated")) or len(chunks) >= conf.max_chunks}
    if pieces:
        meta["cuts"] = {k: v for k, v in cuts.items() if k != "truncated"}

    def content(text: str, imgs: list) -> list[dict]:
        return [{"type": "text", "text": text}] + [
            {"type": "image_url", "image_url": {"url": _jpeg_data_url(im), "detail": "high"}} for im in imgs]

    if len(batches) == 1:
        progress(f"이미지 {len(chunks)}장 읽는 중")
        meta["calls"] = 1
        return chat_fn([{"role": "user", "content": content(head + prompt + tail, batches[0])}],
                       max_tokens=conf.report_max_tokens), meta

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
                             "이 메모와 아래 상품 정보·전성분만 근거로 다음 요청에 답하세요.\n\n" + prompt + tail
                             + "\n\n---\n\n" + "\n\n".join(notes)}], max_tokens=conf.report_max_tokens)
    meta["calls"] += 1
    meta["notes"] = notes
    return final, meta


def review_text(reviews: list[dict], budget: int) -> tuple[str, int]:
    """저장된 리뷰를 글자 수 한도까지 담는다. (글, 담은 리뷰 수)"""
    lines, used = [], 0
    for r in reviews:
        t = " ".join((r.get("text") or "").split())
        if not t:
            continue
        star = f"★{r['rating']:g} " if r.get("rating") is not None else ""
        helpful = f"도움 {r['helpful']}" if r.get("helpful") else ""
        extra = " · ".join(x for x in (helpful, r.get("skin_info"), r.get("option")) if x)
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
    head = (_product_facts(product) + "\n"
            f"저장된 리뷰 {len(reviews)}개 중 {used}개를 넣었습니다"
            f" ({stats.get('oldest') or '?'} - {stats.get('latest') or '?'})."
            + (f" 표본의 평점 분포: {dist}." if dist else "")
            + " 이 리뷰는 낮은 평점을 일부러 더 모은 표본이라 분포가 실제와 다릅니다."
              " 전체 만족도는 위 사이트 평점으로 보고, 표본 분포나 평균으로 판단하지 마세요.\n\n")
    progress(f"리뷰 {used}개 읽는 중")
    out = chat_fn([{"role": "system", "content": "당신은 화장품 제형 연구원을 돕는 리뷰 분석가입니다. 한국어로 답합니다."},
                   {"role": "user", "content": head + prompt + "\n\nReviews:\n" + text}])
    return out, {"reviews_total": len(reviews), "reviews_used": used, "inputs": review_inputs(reviews)}
