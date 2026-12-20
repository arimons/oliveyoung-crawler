# 실제 사이트 검증 목록 (2026-12-12 작성)

이 코드는 가짜 응답 테스트 16개만 통과한 상태예요. 만든 세션에서는 www.oliveyoung.co.kr 접속이 네트워크 설정으로 거절돼서, 실제 사이트에서는 아직 한 번도 돌려 보지 못했어요. 아래를 순서대로, 소량으로 확인해 주세요. 봇 확인 화면이 나오면 풀지 말고 멈춥니다.

준비
- pip install -r requirements.txt, 그리고 python -m unittest discover -s tests -t . 가 통과하는지
- 검증용 DB 는 따로: --db data/verify.db

1. 차단 여부: python -m beautyscope --db data/verify.db probe --compare
   - 결과 ok 인지, 각 단계 HTTP 상태와 바이트 수
   - 크롬 흉내(chrome)와 평범한 접속(plain) 차이가 있는지
2. 검색: search 선크림 --limit 5
   - 상품번호, 브랜드, 이름, 판매가, 정가가 화면과 맞는지 (카드 HTML 의 .tx_brand/.tx_name/.tx_cur/.tx_org 가 아직 맞는지)
3. 랭킹: ranking --limit 5 (같은 항목 확인)
4. 상품 상세: product A000001004778 --no-browser 먼저, 이름/가격/평점/리뷰 수를 HTML 만으로 읽는지
   - 못 읽으면 어떤 칸이 비는지, 페이지 HTML 에 JSON-LD 나 __NEXT_DATA__ 가 있는지 확인해서 parse_product 보완
5. 리뷰 데이터 주소: Playwright 설치 후 discover A000001004778
   - best_review_candidate 의 주소, 방식(GET/POST), 페이지 번호/크기/정렬 파라미터 이름
   - 그 값으로 beautyscope.json 의 oliveyoung.review_api 채우기
6. 리뷰(브라우저 없이): reviews A000001004778 --max 40 --no-browser
   - 최신순인지, 날짜/별점/본문/피부 정보가 제대로 들어오는지, 두 번째 실행에서 새로 저장 0개인지
7. 분석: stats, export 결과 확인
8. 요청 수: cooldown 으로 오늘 요청 수가 예상과 맞는지

모르는 것 / 의심 지점
- 리뷰 JSON 구조는 추정 규칙(jsonscan.py)으로 읽음. 실제 키 이름이 다르면 jsonscan.py 의 키 목록에 추가
- 상세 페이지는 새 디자인이라 HTML 만으로 가격을 못 읽을 수 있음 (그 경우 브라우저 대체가 동작)
- 검색 카드 클래스 이름은 예전 레포 기준

## 세포라·얼타·아마존 확인 (2026-12-13 추가, 아직 실제 사이트에서 안 돌려 봄)

만든 세션에서는 세 사이트 모두 직접 요청이 네트워크 설정으로 막혀 있었어요(아마존은 클라우드 브라우저도 막힘). 그래서 세포라·얼타는 브라우저 화면, 아마존은 상품 페이지의 일반 구조를 보고 만들었고, 가짜 페이지 테스트만 통과했어요. 사이트마다 명령 사이 30초 이상 두고, 확인 화면이 나오면 멈춥니다.

목표 상품
- 세포라: https://www.sephora.com/product/stem-clinical-recovery-serum-P521628?skuId=2966935 (화면 기준 $59, 리뷰 322개, 사진 10장 + 영상 2개, 전성분 한 줄)
- 아마존: https://www.amazon.com/IOPE-Stem-Clinical-Recovery-Serum/dp/B0GMRSG6YF
- 얼타: 이 세럼은 얼타에 없음(세포라 'Only at Sephora'). 구조 확인용 https://www.ulta.com/p/pdrn-pink-peptide-serum-pimprod2053536?sku=2645357

순서 (사이트마다, --db data/verify.db)
1. probe --product "<주소>" : main, search, product 가 ok 인지
2. product "<주소>" : 이름, 가격, 평점, 리뷰 수, 사진 수, 전성분 개수가 화면과 맞는지 (안 맞거나 비면 data/debug/ 파일)
3. images "<주소>" --max-height 4000 : gallery/ 사진 수와 순서, 아마존은 이어 붙인 A+ 이미지
4. reviews "<주소>" --max 40 : 최신순, 날짜·별점·본문. 열쇠 오류가 나면 메시지대로 beautyscope.json 에 적고 다시
5. reviews 다시 : 새로 저장 0개
6. export "<주소>" : 상품 JSON 과 전성분 CSV

## 아마존 전성분 확인 (2026-12-20 추가, 브랜치 feat/amazon-ingredients)

만든 세션에서는 amazon.com 이 네트워크 설정으로 막혀 있어서, 2026-12-13 맥에서 수집기가 받은 IOPE 상품 페이지(HTML 그대로)와 가짜 페이지 테스트로만 확인했어요.

받아 둔 IOPE 페이지에서 확인한 것
- 처음 받는 HTML 에는 아래쪽 'Important information' 칸(#important-information)이 없어요. 화면을 내리면 불러오는 칸이라서예요. 대신 위쪽 '빠른 보기' 사본(#pqv-important-information)에 같은 글이 있어요. 예전 코드는 아래 칸만 봐서, 전성분이 있는 상품도 비었을 가능성이 커요.
- IOPE 세럼은 그 사본에도 Safety Information, Directions 만 있고 Ingredients 가 없어요. 'Product specifications' 표의 'Active Ingredients: Retinol'(판매자가 채운 칸, 실제와 다름)과 A+ 질문 답의 핵심 성분 소개(PDRN, 히알루론산, Allanto complex)뿐이라 이 상품은 페이지 글로는 전성분을 얻을 수 없어요.

바뀐 것
- 전성분을 찾는 곳: 'Important information'(아래 칸, 빠른 보기 사본, 식품형 성분 칸) → 상품 정보 표의 Ingredients 줄 → 'Ingredients' 라고 적힌 그 밖의 칸 → About this item·상품 설명·A+ 글 속 'Ingredients: …'. 리뷰 칸, 'Key Ingredients' 는 뺌
- 쉼표로 나뉜 성분이 5개 이상일 때만 전성분으로 봄. 선크림 같은 OTC 는 '[Active] …' '[Inactive] …' 두 묶음
- 상품 extra: ingredients_source(찾은 곳), ingredients_missing(글에 없음), active_ingredients, ingredient_image_hints(설명 이름에 ingredient 가 든 A+ 그림)
- 상품 정보 탭에 Directions·Safety Information 과 오른쪽 'Product specifications' 표(Skin Type, Item Form …)도 들어감
- 웹 화면 전성분 탭: 글에 없으면 "이 상품 페이지 글에는 전성분이 없어요" 안내

순서 (맥 또는 apsim-01, v2 폴더, 명령 사이 30초 이상, 확인 화면이 나오면 멈춤)
```
git fetch origin && git checkout feat/amazon-ingredients && git pull
python -m beautyscope --no-browser --db data/verify.db product "https://www.amazon.com/dp/B0GMRSG6YF"
python -m beautyscope --no-browser --db data/verify.db product "https://www.amazon.com/dp/B0HC75TBFX"
python -m beautyscope --no-browser --db data/verify.db product "https://www.amazon.com/dp/B0BBSP2JNQ"
```
1. IOPE(B0GMRSG6YF): 마지막 줄에 "이 상품 페이지 글에는 전성분이 없어요 … 'Active Ingredients' 칸: Retinol" 이 나오면 정상
2. medicube(B0HC75TBFX), SimplyVital(B0BBSP2JNQ): "전성분 N개"와 "전성분 찾은 곳" 이 나오는지, 아마존 화면(Product information > Ingredients)의 성분과 첫·끝 성분이 같은지
3. 아마존 화면에는 Ingredients 가 보이는데 수집기가 "글에 없어요"라고 하면, 그 상품으로 아래를 돌려 data/probe_raw/ 의 product HTML 을 보내 주세요
```
python -m beautyscope --no-browser probe --product "https://www.amazon.com/dp/<ASIN>" --save-raw
```

## 진행 기록

2026-12-12 맥(가정 네트워크)에서 probe --compare 결과
- 평범한 접속: 메인에서 403, 차단 화면으로 판정
- 크롬 흉내 접속: 메인 200 이지만 2,498 bytes 로 너무 작음, 랭킹 200 (370 KB), 검색 200 이지만 상품 0개
- 같은 맥의 브라우저로는 메인이 정상
- 클라우드 서버(데이터센터)에서는 첫 요청부터 Cloudflare 확인 화면 ("잠시만 기다려 주세요 - 올리브영", 응답 머리말 cf-mitigated: challenge)

이에 따라 고친 것
- 차단 판정 보강: cf-mitigated 머리말, 확인 화면 제목, 페이지 끝의 확인 스크립트까지 본다
- 작은 페이지나 상품 0개는 ok 대신 suspect 로 표시 (이유를 suspect_reason 에 적음)
- 랭킹도 상품을 읽어서 개수와 첫 상품을 보여 줌
- 목록 읽기: data-goodsno 같은 다른 속성 이름, 페이지 안 JSON(__NEXT_DATA__, 새 디자인 스크립트)에서도 상품을 찾음
- probe --save-raw: 각 단계 HTML 을 data/probe_raw/ 에 저장

다음에 맥에서 돌릴 것
- python -m beautyscope --db data/verify.db probe --save-raw
- 결과 요약과 data/probe_raw/chrome_main.html, chrome_search.html 의 앞부분(처음 3,000자 정도)을 붙여 주면 검색 읽기를 맞춘다

2026-12-13 맥에서 probe --save-raw 결과와 받은 HTML 로 확인한 것
- 메인: 접속 대기열(NetFunnel) 중간 페이지. 차단 아님, 데이터 없음 → probe 에서 '대기열 페이지'로 따로 표시, 다음 단계로 진행
- 랭킹: 5개 정상
- 검색: 페이지는 정상인데 상품 목록 칸(id="ajaxList")이 비어 있음. 목록은 스크립트가 나중에 불러옴
  → search 는 search_api 설정이 있으면 그 주소로, 없으면 브라우저로 읽도록 바꿈. 주소 찾기: discover --search 선크림
- 상세: 가격 3,390 은 '10ml당 가격'을 잘못 잡은 것 → 화면 표시(data-qa-name)와 페이지 안 데이터(finalPrice 판매가, salePrice 정가)로 읽도록 고침. 받은 HTML 로 33,900 / 51,000 / 달바 / 기초화장품 > 선케어 > 선블록 확인
- 평점과 리뷰 수는 상세 HTML 에 없음 (나중에 불러옴)

다음에 맥에서 돌릴 것 (Playwright 필요)
- python -m beautyscope --db data/verify.db probe
- python -m beautyscope --db data/verify.db discover --search 선크림
- python -m beautyscope --db data/verify.db discover A000001004727
- 두 보고서(data/discover_oliveyoung_search.json, data/discover_oliveyoung_A000001004727.json)를 붙여 주면 search_api, review_api 를 채운다

2026-12-13 맥에서 discover --search 선크림 → 브라우저에서 'challenge-platform' 표시로 차단 판정, 멈춤
- 같은 맥 브라우저로는 확인 화면이 없었고, 받은 검색/상세 HTML 에도 그 글자가 없었음
- Cloudflare 는 정상 페이지에도 감시용 스크립트(/cdn-cgi/challenge-platform/scripts/jsd/...)를 끼워 넣는다 → 잘못된 판정으로 봄
- 고친 것: 그 글자만으로는 차단으로 보지 않음. 진짜 확인 화면 표시(window._cf_chl_opt, /orchestrate/ 스크립트, 제목, cf-mitigated 머리말)만 봄
- 고친 것: 차단으로 판정하면 그 화면을 data/blocked_pages/ 에 저장 (요청 추가 없음)

2026-12-13 01:04 맥에서 고친 코드로 discover --search 선크림 → 이번에는 진짜 확인 화면
- 저장된 화면(data/blocked_pages/20261213_010403_browser.html): 제목 '잠시만 기다리십시오…', window._cf_chl_opt, challenge-error-text 있음 → 실제 Cloudflare 확인 화면 맞음
- 화면은 풀지 않았고, 상품 페이지 discover 는 돌리지 않음
- 앞서 같은 맥에서 브라우저 없이(HTTP) 받은 검색·상세·랭킹 페이지는 막히지 않았음 → 자동으로 띄운 브라우저가 확인 대상이 되는 것으로 보임
- 정리: 목록·리뷰 주소는 자동 브라우저 대신 평소 크롬의 개발자 도구로 한 번 찾는다 (README '검색을 브라우저 없이 바꾸는 방법' 참고). 찾고 나면 수집은 브라우저 없이 한다
- 같은 밤에 여러 번 요청했으므로, 다음 시도는 시간을 두고 한다

2026-12-13 01:14 평소 크롬 개발자 도구로 검색 목록 요청 확인 (사용자)
- 목록: POST /store/search/NewMainSearchApi.do, 폼 값 query, listnum=24, startCount=0, sort=RANK/DESC, goods_sort=WEIGHT/DESC,RANK/DESC, collection=OLIVE_GOODS,... 등
- 함께 오는 NewCateSearchApi.do 는 카테고리별 결과(같은 검색어, collection=ALL)
- 고친 것: search 가 기본으로 NewMainSearchApi.do 를 쓴다 (브라우저 없음). 24개보다 적게 오면 다음 페이지를 묻지 않음. 상품을 못 읽으면 응답을 data/debug/ 에 저장
- 아직 모르는 것: 응답의 정확한 모양 (JSON 인지, HTML 조각인지), startCount 가 건너뛸 개수인지 페이지 번호인지

다음에 맥에서 돌릴 것 (브라우저 필요 없음, 요청 1-2번)
- python -m beautyscope --db data/verify.db --no-browser search 선크림 --limit 5
- 상품이 나오면 결과를, 0개면 data/debug/ 에 저장된 파일을 붙여 준다

2026-12-13 09:09 맥에서 --no-browser search 선크림 (요청 1번, 확인 화면 없음)
- 응답은 JSON. 상품은 Data[] 중 CollName=OLIVE_GOODS 의 Result[] 에 24개, 전체 594개
- 이름이 대문자(GOODS_NO, GOODS_NM, SALE_PRC ...)라 읽지 못해 0개 → 응답이 data/debug/ 에 저장돼서 그 파일로 고침
- 고친 것: 상품번호, 상품명, 브랜드, 판매가(SALE_PRC), 정가(SUP_PRC, 상세 화면의 51,000 과 같음), 평점(10점 만점 값을 5점 만점으로), 리뷰 수(PRMUM_GDAS_TOT_CNT), 썸네일, 표준 카테고리
- 받은 파일로 확인: 24개 모두 읽힘, 달바 퍼플 톤업 33,900 / 51,000 / 4.9 / 리뷰 16,119
- 아직 확인 안 한 것: 다음 페이지(startCount 가 건너뛸 개수인지), 평점을 반으로 나누는 게 화면 별점과 같은지

다음에 맥에서 돌릴 것
- python -m beautyscope --db data/verify.db --no-browser search 선크림 --limit 5 (이번엔 5개가 나와야 함)
- 리뷰: 상품 페이지 리뷰 탭에서 개발자 도구로 리뷰 목록 요청을 Copy as cURL (쿠키 지우고)

2026-12-13 09:30 검색 5개 확인 (맥, 브라우저 없이). 리뷰 목록 요청 확인 (사용자, 평소 크롬 개발자 도구)
- 리뷰: POST https://m.oliveyoung.co.kr/review/api/v2/reviews/cursor, JSON 본문 goodsNumber, page=0, size=10, sortType=DATETIME_DESC(최신순), reviewType=ALL
- 고친 것: reviews 가 기본으로 이 주소를 쓴다 (브라우저 없음). 10개보다 적게 오면 멈춤. 못 읽으면 응답을 data/debug/ 에 저장
- 아직 모르는 것: 응답 모양, 다음 페이지가 page 숫자로 넘어가는지 (주소 이름이 cursor 라서 응답의 다른 값이 필요할 수도 있음)

다음에 맥에서 돌릴 것 (브라우저 필요 없음)
- python -m beautyscope --db data/verify.db --no-browser reviews A000001004727 --max 40
- 40개가 나오면 다시 한 번 돌려서 새 리뷰 0개인지 확인. 0개면 data/debug/ 에 저장된 파일을 붙여 준다

2026-12-13 09:40 맥에서 reviews --max 40 → 10개만 수집, 그 뒤로는 같은 10개만 옴
- 화면은 스크롤 끝에 닿을 때마다 다음 10개를 부르고, 그때 page 대신 cursorId 를 보낸다 (사용자 확인: 72507464 → 72507183, cursorScore/cursorCount 는 null)
- 고친 것: 두 번째 요청부터 page 를 빼고 cursorId 를 보낸다. 값은 응답의 next 커서가 있으면 그것, 없으면 직전 묶음 마지막 리뷰 번호
- 커서 값을 못 찾으면 멈추고 응답을 data/debug/ 에 저장
- 예전 페이지 번호 방식 화면과 지금 스크롤 방식 화면이 같이 있었던 것(A/B 테스트)은 수집기와 상관이 없다. 화면을 그리지 않고 데이터 주소로 바로 받기 때문. 다만 올리브영이 이 주소를 바꾸면 다시 찾아야 한다

2026-12-13 09:50 맥에서 리뷰 40개 성공 (커서 방식), CSV 확인
- 40개 모두 날짜 2026-12-13, 평점 5.0. 피부 정보·옵션은 비어 있음 → 받은 원본으로 날짜·평점을 읽은 자리가 맞는지 확인 필요
- 같은 글이 여러 개: 사이트에서도 같은 사용자가 여러 번 단 것으로 확인(사용자). 리뷰 번호가 달라서 따로 저장되는 게 맞음
- 고친 것: 같은 날짜 안에서는 리뷰 번호가 큰(나중에 쓴) 것이 위로. CSV 에 review_id 칸 추가


2026-12-13 09:56 날짜·평점·피부 정보 확인 (사용자가 사이트 화면과 대조)
- 사이트도 12/13 리뷰는 모두 5점이고, 첫 4점 리뷰는 12/12 → 수집된 날짜·평점이 맞다
- 올리브영 리뷰 화면에는 피부 타입이나 구매 옵션이 표시되지 않는다(아이디, 별점, 날짜, 글, 사진, 도움돼요만). 그래서 CSV 의 skin_info, option 이 빈 것은 정상. 다른 사이트(해외 리뷰 사이트 등)를 붙일 때 채워질 칸이다
- 남은 것: 같은 명령 재실행 시 새 리뷰 0개, stats, cooldown 출력

2026-12-13 09:57 stats, cooldown 확인 (맥)
- stats: 상품 정보(가격 33,900원, 평점 4.9, 리뷰 수 16,119)와 저장 리뷰 40개, 평균 5.0, 분포 5점 40개, 월별 2026-12 40개가 맞게 나옴
- cooldown: 쉬는 중 아님, 오늘 요청 24회로 기록됨
- 남은 것: 같은 리뷰 명령을 다시 돌려 새 리뷰 0개 확인

2026-12-13 10:03 같은 명령 재실행 → 40개 가져와 15개 새로 저장 (전체 55개, review_id 기준 모두 다름)
- 원인: 이어서 수집이 "마지막 날짜 이후" 기준이라, 날짜가 전부 오늘이면 오늘 리뷰를 처음부터 다시 40개 읽었다. 이 상품은 리뷰가 많아 그 사이 새 리뷰가 달렸을 가능성이 크다 (review_id 가 모두 달라 같은 리뷰를 두 번 저장한 것은 아님)
- 고친 것: 다시 돌릴 때는 최신순으로 읽다가 이미 저장된 리뷰 번호에 닿으면 바로 멈춘다. --since 를 직접 주면 예전 리뷰 채우기용이라 멈추지 않는다
- 확인 방법: 맥에서 새 코드로 한 번 더 돌리면 "가져온 리뷰 N개, 새로 저장 N개" 로 두 숫자가 같고, N 은 그 사이 새로 달린 수(0 이거나 아주 적음)여야 한다

2026-12-13 10:08 재실행 확인 끝 (맥, 05412ec)
- DB 확인: 10:00 에 저장된 15개의 가장 작은 번호(72509571)가 앞선 실행의 가장 큰 번호(72509453)보다 큼 → 처음 실행 뒤에 새로 달린 리뷰
- 새 코드로 재실행: 가져온 리뷰 0개, 새로 저장 0개, "이미 저장된 리뷰에 닿아서 멈춤". 테스트 35개 통과
- 뜻: 최신 쪽에 새 리뷰가 없다는 것. 더 오래된 리뷰는 --since YYYY-MM-DD 로 따로 채운다

맥 검증 결과: probe, 검색, 상품 정보, 리뷰(커서 방식), 이어서 수집, stats, export, cooldown 모두 브라우저 없이 동작
다음: 회사 리눅스 서버에서 같은 순서로 확인 (probe --compare 부터)

2026-12-13 10:15 회사 리눅스 서버 apsim-01 (Ubuntu 24.04, Python 3.12.3, 맥미니 → ap494181 → apsim-01 경유)
- 코드 76a24ea, 테스트 35개 통과, PyPI 설치 문제 없음
- probe --compare: 크롬 흉내 네 단계 모두 ok (메인 대기열 페이지, 랭킹 5개, 검색 5개, 상세 18,900원). 평범한 접속만 403 Cloudflare 확인 화면 → 맥과 같은 결과
- 고친 것: 최종 결과는 실제로 쓰는 크롬 흉내 방식으로만 판정. 평범한 접속 결과는 compare_plain 으로 따로 보여 줌 (전에는 비교용이 막혀도 최종 결과가 blocked 로 나와 검증이 멈췄음)
- 남은 것: 서버에서 3-b 부터(검색, 상품, 리뷰 2회, stats/export/cooldown)

2026-12-13 10:21 apsim-01 3-b 에서 멈춤 (요청 0건)
- 원인: probe --compare 의 비교용 평범한 접속이 받은 Cloudflare 확인 화면 때문에, 수집기가 사이트 전체를 1시간 쉬는 상태(11:15까지)로 걸어 둠. 크롬 흉내 방식은 막힌 적 없음
- 고친 것: 비교용 접속에서 걸린 쉬는 시간은 probe 가 끝날 때 지운다. 크롬 흉내 방식이 막히면 지금처럼 쉰다
- 이미 걸린 쉬는 시간은 11:15까지 기다리거나 cooldown --clear 로 푼다 (비교용 때문이라 풀어도 됨)

2026-12-13 10:30 apsim-01 검증 끝 (코드 76a24ea, cooldown --clear 후 3-b 부터, 명령 사이 30초, 확인 화면 없음)
- 검색 5개 (첫 상품 메이크프렘 수딩 핑크 톤업 선크림, 20,800원 / 30,000원 / 4.8 / 리뷰 5,835)
- 상품: 달바 퍼플 톤업 선크림 33,900원 / 51,000원, 카테고리 기초화장품 > 선케어 > 선블록 (맥과 같음)
- 리뷰 1회: 20개 가져와 20개 저장 (요청 2번). 재실행: 0 / 0, 저장된 리뷰에서 멈춤 (요청 1번)
- stats: 20개, 평균 4.8 (5점 16개, 4점 4개). export CSV·TXT 생성. cooldown: 오늘 요청 10회
- 앞부분이 같은 리뷰 2건은 번호와 길이가 달라 서로 다른 리뷰
- 서버 세션이 제안한 두 가지(최종 판정은 크롬 방식 기준, 비교용 차단은 쉬는 시간에 넣지 않기)는 e6cbee3, f5700f4 에서 이미 고침

결론: 맥과 회사 리눅스 서버 모두 브라우저 없이 검색, 상품, 리뷰, 이어서 수집, 통계, 내보내기, 쿨다운이 동작

2026-12-13 10:50 맥에서 상세 설명 이미지·전성분 확인 (코드 8656a67, 상품 A000001004727)
- product: 요청 3번 (상품 페이지, 상품설명, 고시). 상세 설명 이미지 52장(HTML 형), 상품정보 고시 표 1개, 전성분 66개
- images --max-height 4000: 조각 52장을 16장(part1-part16)으로 이어 붙임. 사이트 상세 화면과 순서가 같은 것을 사용자가 눈으로 확인
- 남은 것: 이어 붙인 이미지를 AI 로 읽는 분석 단계 (예전 ai_service), 회사 서버에서 같은 명령 확인

2026-12-13 17:09 맥에서 세포라·아마존 첫 확인 (코드 ccd656d, --no-browser)
- 세포라: probe 메인 915KB 정상, 검색은 2.5KB 작은 응답이라 0개(suspect). product 이름·가격 $59 읽음, 평점·리뷰 수 비어 있음. images 사진 10장, 상세 조각 0장(세포라는 글 설명이라 정상). reviews 는 공개 열쇠를 못 찾아 멈춤
- 아마존: probe 메인 HTTP 202 2KB(suspect), 검색 5개. product 평점 4.3, 리뷰 108, 가격 77941(통화 불명, 한국 접속이라 원화로 보임). images 상세 조각 26장 → 3장, 사진 9장. reviews 0개
- 고친 것: 세포라 열쇠를 스크립트·브라우저로 스스로 찾고 data/site_keys.json 에 저장, 평점·리뷰 수는 화면 글자와 리뷰 서비스 통계로 채움, 세포라 검색은 브라우저로 다시 시도. 아마존은 달러 요청 쿠키와 통화 표시, 리뷰 0개면 원인 기록 후 브라우저로 다시 읽기. 얼타도 같은 열쇠 찾기
- 다시 볼 것: --no-browser 없이 product / reviews / search

### 2026-12-13 17:16 맥 두 번째 실행 결과와 고친 것
- 세포라: 화면 없는 브라우저가 Access Denied 를 받아 멈춤(우회하지 않음). → 세포라는 브라우저를 쓰지 않고, 예전 sephora.py 가 쓰던 자리(상품 페이지의 `bvApi_rwdRating_desktop_read` token)에서 리뷰 열쇠를 읽게 바꿈. 예전 코드의 undetected_chromedriver 방식은 봇 확인을 피해 가는 방식이라 가져오지 않음.
- 아마존: 이름, 59 USD, 평점 4.3, 리뷰 108개 정상. 리뷰 글 목록은 'Sign in to see customer reviews' 로 로그인 필요 → 로그인하지 않음. 로그인 없이 보이는 별점 분포, 요약, 항목 5개(보습 14/12/2 등)와 발췌문 4개씩을 `extra` 에 저장. 이 페이지엔 전성분(INCI)이 없고 핵심 성분(PDRN, 히알루론산)만 있음.
- 다음 확인: 맥에서 `git pull` 후 세포라 `--no-browser product`, `--no-browser reviews`.


### 2026-12-14 09:30 apsim-01 세포라 확인 (코드 6ee9ec8, --no-browser, 명령 사이 30초, 확인 화면 없음)
- probe --product: 메인 200(907KB) ok, 상품 ok(XMD Stem III Clinical Recovery, $59, 평점 4.90, 리뷰 322). 상품 페이지에서 리뷰 서비스 열쇠를 찾아 data/site_keys.json 에 저장, 리뷰 서비스(api.bazaarvoice.com) 200
- 검색은 여전히 2.5KB 작은 응답이라 0개(suspect). 이번 확인 범위 밖
- reviews --max 20: 20개 가져와 20개 저장(요청 2번). 날짜 2026-10-01 - 11-26 최신순, 별점 1·3·5, 본문은 제목+내용, 빈 본문 0
- skin_info 에 skinType·skinConcerns 와 IncentivizedReview(협찬)·StaffContext(직원) 표시가 들어옴. 협찬 리뷰는 분석 때 노이즈로 거를 수 있음
- 재실행: 0 / 0 (저장된 리뷰에 닿아서 멈춤)
- 결론: 세포라 상품·리뷰는 브라우저 없이 동작. 남은 것: 세포라 검색, 얼타·아마존 리뷰

### 2026-12-14 14:20 apsim-01 아마존 이미지·검색 확인 (사용자 보고: B0BBSP2JNQ 이미지가 안 됨)
- 원인: 그 상품은 수집 작업이 돈 적이 없고 검색 결과로만 담겨 있었음. 같은 날 수집한 medicube(B0HC75TBFX)는 상세 10장·사진 10장 정상
- images B0BBSP2JNQ --max-height 4000: 상세 조각 19/19장 → 3장, 상품 사진 12/12장. 상품 이름·가격(SimplyVital Face Moisturizer …, $18.18) 정상
- 검색 카드에 h2 가 둘(브랜드 a-size-mini, 제품명 a-text-normal)이라 이름이 브랜드만 들어가던 것을 고침(53802d4). 실제 검색 4개에서 브랜드·제품명·광고 표시 확인
- 아마존 리뷰 본문은 여전히 로그인이 필요해 받지 않음(로그인 없이 보이는 별점 분포·요약만)

### 2026-12-14 22:45-23:30 apsim-01 얼타 전 과정 (medicube PDRN Pink Peptide Serum, pimprod2053536)
- probe: 메인·상품 ok(가격 $21, 평점 4.0, 리뷰 99). 검색은 페이지(1.2MB)에 상품번호가 0개 → 결과를 스크립트가 나중에 불러옴. 검색 요청 주소를 평소 크롬 개발자 도구로 찾아야 함(미해결)
- 수집: 사진 4장, 리뷰 99개 전부(5점 66·4점 7·2점 14·1점 12, 날짜 2025-08 - 2026-12, 빈 본문 0). 상세 이미지는 글 설명이라 0장
- 전성분: 닫힌 Ingredients 칸은 HTML 에 없음 → 구조화 데이터 'Product Ingredients' 에서 38개(쪼개진 1,2-Hexanediol 다시 붙임) (c3f19de)
- 리뷰 정렬: PowerReviews sort MostHelpful·LowestRating·Newest 실제 확인(낮은 별점순 첫 10개 모두 1점). 균형 수집 지원 (c3f19de)
- 사고: DB 화면 '다시 수집'은 상품번호만 넘기는데 얼타는 이름 없는 주소(/p/pimprod…)에 'We can't load this page' 를 200 으로 줘서 이름이 덮어써짐 → 저장된 원래 주소로 읽고, 오류 문구+가격 없음이면 실패로 끝내고, 빈 껍데기가 정보 있는 상품을 덮어쓰지 못하게 막음 (959b3f1, 19b4ac7)
- 분석: 이미지(사진 4장)·리뷰(99개 중 약 79개 사용) 정상. 이미지 결과 절 제목이 ### 로 나와 PPT 칸이 비던 것을 고침 (e876e29). PPTX 모든 칸·대표 사진 확인
