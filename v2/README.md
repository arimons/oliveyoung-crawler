# beautyscope (oliveyoung-crawler v2)

화장품 상품 정보와 리뷰를 모으는 수집기입니다. 지금은 올리브영 어댑터가 들어 있고, Amazon, Sephora 같은 사이트는 같은 틀(`beautyscope/sites/base.py`)에 어댑터 파일 하나씩만 추가하면 됩니다.

## 예전 구조와 달라진 점

| | 예전 (oliveyoung-crawler) | 지금 (beautyscope) |
|---|---|---|
| 기본 수집 방식 | 크롬을 띄워 화면을 읽음 (Selenium) | 브라우저 없이 HTTP 요청 (크롬 접속 지문 흉내, curl_cffi) |
| 브라우저 | 항상 필요 | 리뷰 데이터 주소를 찾을 때 한 번, 또는 대체 수단으로만 (Playwright, 선택) |
| 저장 | 엑셀/이미지 파일 | SQLite 한 파일 (상품, 리뷰, 요청 기록) |
| 이어서 수집 | 없음 | 최신순으로 읽다가 이미 모은 리뷰에 닿으면 멈춤, 중복 자동 제거 |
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
python -m beautyscope images A000001004778      # 상세 설명 이미지 받기 + 이어 붙이기
python -m beautyscope reviews A000001004778 --max 100
python -m beautyscope reviews A000001004778 --since 2026-12-01
```

`reviews` 는 같은 상품을 다시 돌리면 최신순으로 읽다가 이미 저장된 리뷰에 닿는 순간 멈춥니다. 그래서 그 사이 새로 달린 리뷰만 가져옵니다. `--since` 를 직접 주면 예전 리뷰를 더 채우는 용도라 저장된 리뷰에서 멈추지 않고 그 날짜까지 내려갑니다.

## 검색 목록은 어디서 오나

올리브영 검색 페이지는 틀만 먼저 보내고, 상품 목록은 페이지가 뜬 뒤 `NewMainSearchApi.do` 라는 주소로 따로 받아 채웁니다 (2026-12-13 평소 크롬의 개발자 도구로 확인). `search` 는 처음부터 이 주소로 바로 받아서 브라우저가 필요 없어요. 한 번에 24개씩, 모자라면 다음 페이지를 받아요.

이 주소에서 상품을 하나도 못 읽으면 받은 응답을 `data/debug/` 에 저장해요. 그 파일을 보내 주면 요청을 더 보내지 않고 읽는 방법을 맞출 수 있어요. 주소나 보내는 값이 바뀌면 `beautyscope.json` 의 `oliveyoung.search_api` 로 덮어쓸 수 있고 (`beautyscope.example.json` 참고), `false` 로 두면 예전처럼 검색 페이지나 브라우저로 읽어요.

### 데이터 주소를 직접 찾는 방법

`discover` 가 띄우는 자동 브라우저는 Cloudflare 확인 화면에 막힐 수 있어요 (2026-12 맥에서 실제로 막힘). 그럴 때는 평소 쓰는 브라우저로 직접 찾아요. 확인 화면을 풀거나 피해 가는 게 아니라, 사람이 페이지를 한 번 여는 것과 같아요.

1. 평소 쓰는 크롬에서 찾을 페이지를 열기 (검색이면 `선크림` 검색, 리뷰면 상품 페이지의 리뷰 탭)
2. 개발자 도구(⌥⌘I) > Network 탭 > `Fetch/XHR` 만 보기
3. 페이지를 한 번 새로 고친 뒤, Response 탭에 상품 이름이나 리뷰 글이 보이는 요청을 찾기 (collect, conversion, event 같은 줄은 광고와 방문 통계라 건너뛰기)
4. 그 요청을 오른쪽 클릭 > Copy > Copy as cURL 로 복사

복사한 내용에는 로그인 쿠키가 들어 있을 수 있어요. 남에게 보내거나 파일에 적기 전에 `-b '...'` 부분이나 `cookie:` 줄은 지워 주세요. 주소와 보낸 값만 있으면 충분합니다.

랭킹과 상품 상세는 브라우저 없이 바로 읽힙니다. 상세의 평점과 리뷰 수는 페이지가 뜬 뒤 따로 오기 때문에 HTML 만으로는 비어 있고, 리뷰 데이터 주소를 찾으면 함께 채워집니다.

## 상세 설명 이미지와 전성분은 어디서 오나

새 디자인 상품 페이지는 '상품설명' 칸과 '상품정보 제공고시' 칸을 페이지가 뜬 뒤 따로 받아 채웁니다. 주소는 상품 페이지 자체 스크립트(정적 파일)에서 확인했어요 (2026-12-13).

- 상품설명: `GET www.oliveyoung.co.kr/goods/api/v1/description?goodsNumber=상품번호`. 이미지형이면 조각 이미지 목록(순서 번호 포함)이, HTML 형이면 편집기로 만든 HTML 이 와요. 둘 다 화면 순서대로 이미지 주소를 뽑아요.
- 상품정보 제공고시: `POST www.oliveyoung.co.kr/goods/api/v1/article` (상품번호와 옵션의 표준코드를 보냄). '화장품법에 따라 기재해야 하는 모든 성분' 칸이 전성분이에요.

`product` 는 상세 페이지 1번 + 이 두 주소 1번씩, 모두 3번 요청해서 `detail_images`(이미지 주소), `notice`(고시 표 전체), `ingredients`(전성분)를 채워요. `--basic` 을 주면 예전처럼 상세 페이지만 읽어요. 응답을 못 읽으면 `data/debug/` 에 저장해요. 주소가 바뀌면 `beautyscope.json` 의 `oliveyoung.description_api` / `article_api` 로 덮어쓸 수 있어요.

`images` 는 저장된 이미지 주소를 받아 `data/images/oliveyoung/상품번호/` 아래에 둡니다.

- `pieces/001.jpg …`: 조각 원본, 화면 순서대로. 이미 받은 조각은 다시 받지 않아요.
- `상품번호_part1.jpg …`: 조각을 세로로 이어 붙인 것. 한 장 높이가 `--max-height`(기본 65,000px)를 넘으면 조각 경계에서 나누고, 조각 하나가 그보다 길면 그 조각을 잘라요.
- `images.json`: 조각과 이어 붙인 파일 목록. 이미지 분석 단계는 이 파일을 읽어요 (수집과 분리).

이미지 서버(image.oliveyoung.co.kr) 요청은 수가 많아서 0.5초 간격으로 보내고, 하루 한도는 `oliveyoung_img` 로 따로 세요. AI 로 글자를 읽힐 거면 `--max-height 4000` 처럼 짧게 나누는 게 좋아요. 아주 긴 그림은 AI 가 줄여서 보기 때문에 작은 글자가 뭉개져요.

## 리뷰는 어디서 오나

올리브영 리뷰는 페이지가 뜬 뒤 `m.oliveyoung.co.kr/review/api/v2/reviews/cursor` 라는 주소로 따로 받아 보여 줍니다 (2026-12-13 평소 크롬의 개발자 도구로 확인). `reviews` 는 처음부터 이 주소로 최신순 10개씩 받아서 브라우저가 필요 없어요. 화면은 스크롤 끝에 닿을 때마다 다음 10개를 부르는데, 이때 페이지 번호 대신 직전 묶음의 위치 값(cursorId)을 보내요. 수집기도 같은 방식으로 다음 묶음을 불러요.

이 주소에서 리뷰를 하나도 못 읽으면 받은 응답을 `data/debug/` 에 저장해요. 주소나 보내는 값이 바뀌면 `beautyscope.json` 의 `oliveyoung.review_api` 로 덮어쓸 수 있고 (`beautyscope.example.json` 참고), `false` 로 두면 예전처럼 브라우저로 리뷰 탭을 열어 모아요. 주소를 다시 찾아야 하면 위의 '데이터 주소를 직접 찾는 방법'을 따라 하세요.

## 세포라·얼타·아마존 (2026-12-13 추가)

상품 주소를 그대로 주면 주소의 사이트로 알아서 나뉘어요 (URL 분기, `--site` 생략 가능). 상품번호만 줄 때는 `--site sephora` 처럼 붙여요.

```bash
URL="https://www.sephora.com/product/stem-clinical-recovery-serum-P521628?skuId=2966935"
python -m beautyscope --no-browser product "$URL"     # 상품 정보 + 사진 주소 + 전성분
python -m beautyscope --no-browser images "$URL"      # 사진(gallery/) + 상세 이미지(이어 붙임)
python -m beautyscope --no-browser reviews "$URL" --max 100
python -m beautyscope --no-browser export "$URL"
```

| 사이트 | 사진 | 상세 설명 이미지 | 전성분 | 리뷰 |
|---|---|---|---|---|
| 세포라 | 상품 사진 전부(가장 큰 크기) | 없음(글로 된 설명) | Ingredients 칸 (핵심 성분 설명은 따로) | Bazaarvoice, 최신순 전체 |
| 얼타 | 상품 사진 전부 | 없음(글로 된 설명) | Ingredients 칸 | PowerReviews, 최신순 전체 |
| 아마존 | 상품 사진 전부(hiRes) | A+ 이미지('From the brand', 'Product description'), 이어 붙임 | Important information 의 Ingredients (이 상품은 페이지에 전성분이 없고 A+ 이미지 안에만 있을 수 있음) | 리뷰 글 목록은 로그인해야 보여서 안 감. 대신 별점 분포, 'Customers say' 요약, 항목별 언급 수(긍정/부정)와 발췌문을 `extra` 에 저장 |

- 상품 사진은 `images/<사이트>/<상품번호>/gallery/` 에 한 장씩, 상세 설명 이미지는 올리브영처럼 `pieces/` 에 받고 이어 붙여요.
- 전성분 칸에 핵심 성분 설명 줄(예: "-PDRN: …")이 섞여 있으면 전성분은 `ingredients`, 설명 줄은 `extra.ingredient_highlights` 로 나눠요.
- 리뷰 서비스의 공개 열쇠는 수집기가 스스로 찾아요. 세포라는 예전 수집기처럼 상품 페이지 안의 `bvApi_rwdRating_desktop_read` 의 token 을 읽고(브라우저 안 씀, 세포라는 화면 없는 브라우저를 Access Denied 로 막음), 없으면 페이지가 불러오는 스크립트 몇 개를 봐요. 얼타는 페이지 → 스크립트 → (`--no-browser` 없을 때) 화면 없는 브라우저 순. 찾은 값은 `data/site_keys.json` 에 저장돼요. 직접 넣고 싶으면 `beautyscope.json` 의 `sephora.bv_passkey` / `ulta.pr_merchant_id`, `ulta.pr_api_key`.
- 아마존은 한국에서 열면 가격을 원화로 보여 줘요. 수집기는 달러로 달라고 요청하고(`i18n-prefs=USD`), 그래도 다른 통화면 `currency` 칸에 그 통화를 적고 경고를 띄워요. 원래 글자는 `extra.price_text`.
- 세포라·얼타는 상품 설명이 글이라 '상세 설명 이미지'가 없어요(0장이 정상). 사진은 `gallery/`.
- 세포라 사진은 예전 수집기가 캐러셀(사진을 누르면 열리는 확대 보기)에서 모으던 것과 같은 묶음(main, av-01, av-02 …)이에요. 상품 JSON 목록과 페이지 글자 안의 사진을 합쳐서 모으고, 크기 지정 없이 원본 크기(-zoom)로 받아요. 캐러셀 속 영상은 주소만 `extra.videos` 에 저장해요(파일은 안 받음). 세포라 영상은 Brightcove 에 올라가 있어서, 같은 영상이 여러 주소로 나와도 영상 번호로 묶어 한 번만, 모두 Brightcove 플레이어 주소(`players.brightcove.net/.../index.html?videoId=번호`)로 저장하고, 번호는 `extra.video_ids` 에 따로 적어요.
- 이름을 못 읽으면 받은 응답을 `data/debug/` 에 저장해요. 그 파일로 읽는 규칙을 고칩니다.
- 아마존 'Robot Check' 화면도 다른 확인 화면처럼 풀지 않고 멈춰요.

## 다이소몰 (2026-12-22 추가)

다이소몰은 화면이 쓰는 JSON 주소에서 바로 받아요. 브라우저·로그인·쿠키가 필요 없고, 클라우드에서도 막히지 않았어요(2026-12-22 확인).

```bash
URL="https://www.daisomall.co.kr/pd/pdr/SCR_PDR_0001?pdNo=1088116"
python -m beautyscope --no-browser --site daisomall search 선크림 --limit 20
python -m beautyscope --no-browser product "$URL"                     # 요청 3번: 기본 정보 · 상세 설명 · 상품정보 고시
python -m beautyscope --no-browser images "$URL" --max-height 4000    # 상세 이미지 조각을 이어 붙임 + 상품 사진(gallery/)
python -m beautyscope --no-browser reviews "$URL" --max 250
python -m beautyscope --no-browser export "$URL"
```

| 받는 것 | 어디서 | 메모 |
|---|---|---|
| 검색 | `/ssn/search/SearchGoods` (GET) | 이름·가격·브랜드·평점·리뷰 수·분류. 한 번에 60개 |
| 기본 정보 | `/api/pd/pdr/pdDtl/selPdDtlInfo` (POST) | 브랜드(영문)·바코드·분류 순위·상품 사진·영상 주소 |
| 상세 이미지 | `/api/pd/pdr/pdDtl/selPdDtlDesc` (POST) | 새 상품은 잘린 조각 여러 장(`cms`), 예전 상품은 긴 이미지 한두 장(`html`). 화면용 줄임 꼬리(`/dims/…`)는 떼고 원본을 받아요 |
| 이미지 글자 | 같은 응답의 `vsipPdDtl` | 다이소몰이 상세 이미지를 글자로 읽어 둔 것(OCR). `extra.description_text` 에 저장. 오타나 빠진 줄이 있을 수 있어요 |
| 전성분 | 고시 표 → 없으면 위 이미지 글자 | 화장품 고시 표는 대부분 '상세페이지 참조'라, 이미지 글자의 '전성분' 칸을 읽어요. 어디서 왔는지는 `extra.ingredients_source`. 틴트처럼 색상별 전성분이 한 페이지에 같이 있으면 상품 이름의 색상 것을 고르고, 전부는 `extra.ingredients_by_variant` |
| 리뷰 | `/api/pd/pds/revw/selRevwList` (POST) | 로그인 없이 끝까지 넘어가요. 정렬: 추천순(도움순 자리) · 별점 낮은순 · 최신순. 피부타입·보습력·자극도 같은 응답은 `skin_info` |

- 전성분이 이미지 글자에도 없으면 `extra.ingredients_missing` 에 그렇게 적어요. 이때는 상세 이미지 AI 분석으로 채울 수 있어요.
- 별점만 남긴 리뷰(글 없음)는 리뷰 수에는 들어가지만 저장하지 않아요. 몇 개 뺐는지 실행 끝에 알려 줘요.
- 색상이 다른 틴트는 옵션이 아니라 상품번호가 따로예요.

## 3단계: 분석용으로 꺼내기

```bash
python -m beautyscope stats A000001004778       # 리뷰 수, 평균 평점, 별점 분포, 월별 리뷰 수
python -m beautyscope export A000001004778      # exports/ 에 리뷰 CSV·텍스트, 상품 JSON(고시 표 포함), 전성분 CSV
python -m beautyscope cooldown                  # 쉬는 중인지, 오늘 요청 수
python -m beautyscope cooldown --clear          # 쉬는 시간 직접 해제
```

전성분 CSV(`…_ingredients.csv`)는 한 줄에 한 성분이고 `section, order, ingredient` 칸이 있어요. 기획세트처럼 고시 표가 구성품별로 여러 개면 section 에 구성품 이름이 들어가요. `1,2-헥산다이올` 처럼 이름 안의 쉼표와 괄호 안 쉼표는 나누지 않아요.

## 웹 화면 (수집 · DB · AI 분석 보고서, 2026-12-13 추가)

명령줄 대신 화면에서 쓰는 방법입니다. 일정관리(Schedule Manager) 상단바의 "상품 수집기 ↗"가 이 화면을 엽니다.

```bash
pip install -r requirements.txt -r requirements-web.txt
python -m beautyscope serve            # http://127.0.0.1:8030
```

- **수집**: 상품 주소나 상품번호를 한 줄에 하나씩 넣고 "수집 시작". 상품 정보 → 상세 이미지·사진 → 리뷰 순서로 받고, 작업은 뒤에서 한 건씩 차례로 돌아요(창을 닫아도 계속). 검색·랭킹으로 목록만 담을 수도 있어요. 오른쪽에 사이트별 오늘 요청 수와 쉬는 중(쿨다운) 표시가 있어요.
- **DB**: 저장된 상품을 이름·브랜드·성분으로 찾아요. 상품을 고르면 이어 붙인 상세 이미지, 사진·영상, 전성분 표, 정보 고시, 리뷰 통계와 목록을 봐요. "다시 수집", "내려받기(zip)"도 여기 있어요.
- **AI 분석 · 보고서**: 상세 이미지 분석과 리뷰 분석을 돌리고, 기본 정보·두 분석·리뷰 통계·전성분·정보 고시를 묶은 보고서를 보거나 `.md`로 내려받아요. 분석 지시문은 화면에서 고칠 수 있고 마지막에 쓴 것이 남아요. 왼쪽 목록에서 여러 상품을 골라 PPTX 한 파일이나 상품별 보고서 zip으로 한 번에 받을 수 있어요(최대 100개).

AI 분석은 OpenAI 호환 주소를 씁니다. `beautyscope.json`의 `"ai"` 칸(예시는 `beautyscope.example.json`)에 `base_url`(…/v1 까지)과 `model`을 적거나, 환경변수 `BEAUTYSCOPE_AI_BASE_URL`·`BEAUTYSCOPE_AI_MODEL`·`BEAUTYSCOPE_AI_KEY`로 줍니다. 이미지 분석은 이미지 입력을 받는 모델이어야 해요. 긴 상세 이미지는 1600px 높이 조각으로 나눠 6장씩 보내고, 묶음이 여럿이면 묶음별 메모를 받은 뒤 마지막에 한 번 정리합니다.

- 기본은 `127.0.0.1`에서만 열려요. 이 화면에는 로그인이 없으니 바깥에 직접 열지 말고 일정관리 화면을 거쳐 쓰세요. 일정관리가 `X-Forwarded-Prefix: /tools/collector`를 보내면 모든 주소 앞에 그 경로가 붙어요.
- 작업 기록·분석 결과·설정은 같은 SQLite 파일(`data/beautyscope.db`)의 `jobs`·`analyses`·`settings` 표에 들어가요. 서버가 꺼지면 돌던 작업은 다음에 켤 때 "중단됨"으로 표시돼요.
- 서버에 상시로 띄우는 예시는 `deploy/beautyscope-web.service`에 있어요.

## 테스트 (인터넷 없이)

```bash
python -m unittest discover -s tests -t .
```

가짜 응답으로 요청 간격, 하루 한도, 429 재시도, 봇 확인 화면 감지와 멈춤, 중복 제거, 검색/상세/리뷰 읽기, probe 명령을 확인합니다.

## 새 사이트 추가하기

`beautyscope/sites/` 에 파일을 하나 만들고 `SiteAdapter` 를 상속해서 `parse_id`, `search`, `product`, `reviews` 네 가지를 채운 뒤, `beautyscope/sites/__init__.py` 의 `ADAPTERS` 에 등록하면 `--site 이름` 으로 같은 명령을 모두 쓸 수 있어요. 클래스에 `hosts = ("사이트.com",)` 를 적으면 상품 주소만으로도 그 사이트로 나뉘어요.

## 사용 전 확인할 것

회사 서버에서 외부 사이트를 자동으로 수집하기 전에 사내 정책과 해당 사이트의 이용 약관을 먼저 확인해 주세요.
