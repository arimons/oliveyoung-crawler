# beautyscope (oliveyoung-crawler v2)

화장품 상품 정보와 리뷰를 모으는 수집기입니다. 지금은 올리브영 어댑터가 들어 있고, Amazon, Sephora 같은 사이트는 같은 틀(`beautyscope/sites/base.py`)에 어댑터 파일 하나씩만 추가하면 됩니다.

## 예전 구조와 달라진 점

| | 예전 (oliveyoung-crawler) | 지금 (beautyscope) |
|---|---|---|
| 기본 수집 방식 | 크롬을 띄워 화면을 읽음 (Selenium) | 브라우저 없이 HTTP 요청 (크롬 접속 지문 흉내, curl_cffi) |
| 브라우저 | 항상 필요 | 리뷰 데이터 주소를 찾을 때 한 번, 또는 대체 수단으로만 (Playwright, 선택) |
| 저장 | 엑셀/이미지 파일 | SQLite 한 파일 (상품, 리뷰, 요청 기록) |
| 이어서 수집 | 없음 | 이미 모은 리뷰 날짜 이후만 가져옴, 중복 자동 제거 |
| 분석 | 수집 코드와 섞여 있음 | `stats`, `export` 로 분리 (AI 분석은 내보낸 파일을 읽어서) |
| 사이트 확장 | 올리브영 전용 | 사이트별 어댑터 |

## 조심해서 요청하는 장치 (기본값)

- 요청 사이 4초 + 무작위 0-2초 쉬기
- 사이트별 하루 200회까지만
- 429/503(너무 많은 요청) 응답이면 30초, 60초, 120초 쉬었다가 재시도, 그래도 안 되면 멈춤
- 봇 확인 화면(퍼즐, 체크박스 등)이 보이면 **풀지 않고 즉시 멈추고**, 그 사이트는 12시간 쉬도록 기록
- 값은 `beautyscope.json` 의 `fetch` 에서 바꿀 수 있어요 (`beautyscope.example.json` 참고)

## 리눅스 서버에 설치

```bash
cd oliveyoung-crawler/v2   # beautyscope-v2 브랜치의 v2 폴더
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

브라우저 기능(`discover`, 리뷰 대체 수집, `probe --browser`)까지 쓰려면 추가로:

```bash
pip install playwright
python -m playwright install --with-deps chromium
```

`--with-deps` 는 시스템 패키지를 설치하므로 서버 관리자 권한(sudo)이 필요할 수 있어요.

## 맥에서 먼저 해 보기

맥에서도 명령은 똑같아요. 브라우저 기능을 쓸 때 `--show-browser` 를 붙이면 크롬 창이 떠서 프로그램이 무엇을 누르고 스크롤하는지 눈으로 볼 수 있어요.

```bash
python -m beautyscope --show-browser discover A000001004778
```

화면 없는 리눅스 서버에서는 이 옵션을 쓰지 마세요. 집이나 사무실 네트워크와 서버 네트워크는 차단 결과가 다를 수 있어서, 서버에서 돌릴 거라면 서버에서도 `probe` 를 한 번 돌려 보는 게 정확해요.

## 1단계: 서버에서 막히는지 먼저 확인

```bash
python -m beautyscope probe
```

메인, 랭킹, 검색("선크림"), 상품 상세 1개, 이렇게 4번만 5초 이상 간격으로 요청합니다. 랭킹과 검색은 실제로 상품을 몇 개 읽었는지와 첫 상품을 보여 줘요. 결과는 화면과 `data/probe_report.json` 에 남아요.

- `결과: ok` 이면 수집을 시작해도 됩니다.
- `suspect` 이면 차단 화면은 아니지만 정상 페이지로 보이지 않는 응답이 있었어요 (너무 작은 페이지, 상품 0개 등). 보고서의 `suspect_reason` 을 보고, `--save-raw` 로 다시 돌려 받은 HTML 을 확인하세요.
- `blocked` 이면 이 서버에서는 수집하지 마세요. 차단으로 판정한 그 화면은 요청을 더 보내지 않고 `data/blocked_pages/` 에 저장되니, 진짜 확인 화면이었는지 나중에 열어 볼 수 있어요.
- `rate_limited` 이면 간격을 늘려 나중에 다시 확인하세요.
- `error` 이면 서버의 외부 접속(프록시, 방화벽) 설정을 먼저 확인하세요.

옵션: `--compare` (크롬 흉내 없는 평범한 접속과 비교), `--browser` (화면 없는 브라우저로도 한 번 확인), `--keyword 토너`, `--product A000000184228`, `--save-raw` (각 단계에서 받은 HTML 을 `data/probe_raw/` 에 저장, 원인 확인용).

## 2단계: 수집

```bash
python -m beautyscope search 선크림 --limit 20
python -m beautyscope ranking --limit 20
python -m beautyscope product "https://www.oliveyoung.co.kr/store/goods/getGoodsDetail.do?goodsNo=A000001004778"
python -m beautyscope reviews A000001004778 --max 100
python -m beautyscope reviews A000001004778 --since 2026-12-01
```

`reviews` 는 같은 상품을 다시 돌리면 마지막으로 모은 날짜 이후만 가져옵니다.

## 검색을 브라우저 없이 바꾸는 방법 (한 번만)

올리브영 검색 페이지는 틀만 먼저 보내고, 상품 목록은 페이지가 뜬 뒤 따로 불러와서 채웁니다 (2026-12 확인). 그래서 설정이 없으면 `search` 는 브라우저로 한 번 그려서 읽어요. 목록 주소를 한 번 찾아 두면 그다음부터는 브라우저 없이 됩니다.

```bash
python -m beautyscope discover --search 선크림
```

`data/discover_oliveyoung_search.json` 의 `best_search_candidate` 에 목록을 불러온 주소, 방식(GET/POST), 보낸 값이 나옵니다. 그 값을 `beautyscope.json` 의 `oliveyoung.search_api` 에 적어 주세요 (`beautyscope.example.json` 참고). 검색어 자리에는 `{query}`, 건너뛸 개수에는 `{start}`, 한 번에 받을 개수에는 `{size}` 를 넣어요.

`discover` 의 브라우저가 Cloudflare 확인 화면에 막히면 (2026-12 맥에서 실제로 막힘) 평소 쓰는 브라우저로 직접 찾는 방법이 있어요. 확인 화면을 풀거나 피해 가는 게 아니라, 사람이 페이지를 한 번 여는 것과 같아요.

1. 평소 쓰는 크롬에서 올리브영 검색 페이지를 열고 `선크림` 을 검색
2. 개발자 도구(⌥⌘I) > Network 탭 > `Fetch/XHR` 만 보기
3. 페이지를 한 번 새로 고친 뒤, 상품 목록이 담긴 요청을 찾기 (Response 탭에 상품 이름이 보이는 것)
4. 그 요청을 오른쪽 클릭 > Copy > Copy as cURL 로 복사해서 붙여 주기

복사한 내용에는 로그인 쿠키가 들어 있을 수 있어요. 붙이기 전에 `-b '...'` 나 `cookie:` 줄은 지워 주세요. 주소와 보낸 값만 있으면 충분합니다. 리뷰 데이터 주소도 상품 페이지의 리뷰 탭을 열고 같은 방법으로 찾을 수 있어요.

랭킹과 상품 상세는 브라우저 없이 바로 읽힙니다. 상세의 평점과 리뷰 수는 페이지가 뜬 뒤 따로 오기 때문에 HTML 만으로는 비어 있고, 리뷰 데이터 주소를 찾으면 함께 채워집니다.

## 리뷰 수집을 브라우저 없이 바꾸는 방법 (한 번만)

올리브영 리뷰는 페이지가 뜬 뒤 따로 데이터(JSON)를 받아와서 보여 줍니다. 그 데이터 주소를 한 번 찾아 두면 그다음부터는 브라우저 없이 가볍게 모을 수 있어요.

```bash
python -m beautyscope discover A000001004778
```

`data/discover_oliveyoung_A000001004778.json` 에 페이지가 받아온 데이터 주소 목록이 리뷰처럼 보이는 순서로 정리됩니다. 맨 위 후보의 주소와 페이지 번호 이름을 `beautyscope.json` 의 `oliveyoung.review_api` 에 적으면 됩니다 (`beautyscope.example.json` 참고). 주소 안의 상품번호, 페이지 번호, 페이지 크기 자리에는 `{goods_no}`, `{page}`, `{size}` 를 넣어요.

설정이 없으면 `reviews` 는 브라우저로 리뷰 탭을 열어 스크롤하면서 모으고, 찾은 주소 후보를 `data/oliveyoung_review_api_hint.json` 에 남깁니다. `--no-browser` 를 붙이면 브라우저를 쓰지 않아요.

## 3단계: 분석용으로 꺼내기

```bash
python -m beautyscope stats A000001004778       # 리뷰 수, 평균 평점, 별점 분포, 월별 리뷰 수
python -m beautyscope export A000001004778      # exports/ 에 CSV 와 텍스트 파일
python -m beautyscope cooldown                  # 쉬는 중인지, 오늘 요청 수
python -m beautyscope cooldown --clear          # 쉬는 시간 직접 해제
```

## 테스트 (인터넷 없이)

```bash
python -m unittest discover -s tests -t .
```

가짜 응답으로 요청 간격, 하루 한도, 429 재시도, 봇 확인 화면 감지와 멈춤, 중복 제거, 검색/상세/리뷰 읽기, probe 명령을 확인합니다.

## 새 사이트 추가하기

`beautyscope/sites/` 에 파일을 하나 만들고 `SiteAdapter` 를 상속해서 `parse_id`, `search`, `product`, `reviews` 네 가지를 채운 뒤, `beautyscope/sites/__init__.py` 의 `ADAPTERS` 에 등록하면 `--site 이름` 으로 같은 명령을 모두 쓸 수 있어요.

## 사용 전 확인할 것

회사 서버에서 외부 사이트를 자동으로 수집하기 전에 사내 정책과 해당 사이트의 이용 약관을 먼저 확인해 주세요.
