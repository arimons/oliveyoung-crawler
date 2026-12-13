# 회사 리눅스 서버(apsim-01) 자동 검증 지시문

회사 맥에서 도는 원격 Claude 세션에 아래 블록 전체를 붙여 넣으면 됩니다.
회사 맥에서 apsim-01 에 ssh 로 들어가서, 맥에서 확인한 것과 같은 순서로 소량만 확인하고 결과를 표로 돌려줍니다.
올리브영 요청은 모두 합쳐 20번 이내입니다.

```text
회사 리눅스 서버 apsim-01 에서 새 올리브영 수집기(beautyscope)가 맥에서처럼 동작하는지 검증해 줘.
너는 지금 회사 맥에 있고, 서버 작업은 모두 이 맥에서 ssh apsim-01 으로 접속해서 해. 서버에서 명령을 실행하고, 결과를 읽고, 마지막에 요약해 주면 돼.

0. 접속 확인
   ssh apsim-01 'hostname; python3 --version; uname -a'
   - 접속이 안 되거나 비밀번호·키를 물으면 다른 방법을 찾지 말고 멈추고 알려 줘.
   - python3 가 3.10 보다 낮으면 멈추고 버전만 알려 줘.

1. 코드 받기 (서버의 ~/beautyscope-verify 폴더)
   ssh apsim-01 'mkdir -p ~/beautyscope-verify && cd ~/beautyscope-verify && git clone -b beautyscope-v2 https://github.com/arimons/oliveyoung-crawler.git || (cd oliveyoung-crawler && git fetch origin && git checkout beautyscope-v2 && git pull)'
   - 서버에서 GitHub 접속이나 인증이 안 되면, 맥에서 같은 브랜치를 받은 뒤 v2 폴더만 서버로 복사해 줘.
     git clone -b beautyscope-v2 https://github.com/arimons/oliveyoung-crawler.git /tmp/oy-v2
     rsync -a --exclude data --exclude .venv --exclude __pycache__ /tmp/oy-v2/v2/ apsim-01:~/beautyscope-verify/oliveyoung-crawler/v2/
   - 받은 코드의 마지막 커밋(git log --oneline -1, 복사한 경우 맥 쪽)을 기록해 줘. 최신 커밋이어야 해 (2026-12-13 기준 probe 판정 수정 이후).

2. 설치와 오프라인 테스트 (서버의 v2 폴더에서)
   python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
   python -m unittest discover -s tests -t .
   - 36개가 모두 통과하는지 알려 줘.
   - pip 가 인터넷(PyPI)에 접속하지 못하면 다른 경로를 찾지 말고 오류 메시지만 알려 줘. 회사 프록시 설정 문제일 수 있어.
   - Playwright 는 설치하지 마. 이번 검증은 브라우저 없이 해.

3. 올리브영 실제 확인. 서버 v2 폴더, 가상환경 켠 상태에서 아래 순서대로, 명령 사이에 30초씩 쉬어 줘.
   검증용 DB 는 data/verify.db 로 따로 써. 모든 명령에 --db data/verify.db --no-browser 를 붙여.
   a. python -m beautyscope --db data/verify.db probe --compare
      - 결과(verdict)와 각 단계의 HTTP 상태, 바이트 수, 읽은 상품 수
      - ok 나 suspect 가 아니고 blocked, rate_limited, error 중 하나면 여기서 멈추고 결과만 알려 줘. 다시 시도하지 마.
   b. python -m beautyscope --db data/verify.db --no-browser search 선크림 --limit 5
      - 5개가 나오는지, 첫 상품의 상품번호·이름·판매가·정가·평점·리뷰 수
   c. python -m beautyscope --db data/verify.db --no-browser product A000001004727
      - 이름, 판매가, 정가, 카테고리 (맥에서는 달바 퍼플 톤업 선크림, 33,900원 / 51,000원)
   d. python -m beautyscope --db data/verify.db --no-browser reviews A000001004727 --max 20
      - 가져온 수와 새로 저장된 수 (20개 근처여야 함)
   e. 30초 뒤 같은 명령을 한 번 더
      - 가져온 수와 새로 저장된 수가 같고 0 이나 몇 개인지, "이미 저장된 리뷰에 닿아서" 멈췄다는 줄이 있는지
   f. stats A000001004727, export A000001004727, cooldown (이 셋은 올리브영에 요청하지 않음)
      - stats 의 저장 리뷰 수·평균 평점·날짜 범위, export 로 생긴 파일 이름, cooldown 의 오늘 요청 수
   g. 리뷰 최신 3개의 날짜·평점·본문 앞부분
      python -c "import sqlite3;db=sqlite3.connect('data/verify.db');[print(r) for r in db.execute(\"select date,rating,substr(text,1,40) from reviews where product_id='A000001004727' order by date desc, cast(review_id as int) desc limit 3\")]"

4. 마지막에 아래 표로 정리해 줘.
   | 단계 | 결과 | 숫자 | 메모 |
   단계는 접속, 코드 버전, 테스트, probe, 검색, 상품, 리뷰 1회, 리뷰 재실행, stats/export/cooldown.
   하나라도 맥 결과와 다르면 그 단계의 오류 메시지와, data/debug/ 나 data/blocked_pages/ 에 새로 생긴 파일 이름을 적어 줘.

지켜 줄 것
- 사람인지 확인하는 화면(퍼즐, 체크박스 등)이 나오면 절대 풀거나 우회하지 말고 그 자리에서 멈춘 뒤 알려 줘.
- 위에 적은 명령 말고 다른 수집 명령은 실행하지 마. 요청 수를 늘리는 옵션(--max 크게, 반복 실행)도 쓰지 마.
- 코드 수정, git commit, git push, sudo 는 하지 마. 고칠 게 보이면 무엇을 왜 고쳐야 하는지만 적어 줘.
- 서버의 다른 폴더나 다른 사람 파일은 건드리지 말고 ~/beautyscope-verify 안에서만 작업해.
- 쿠키, 비밀번호, 토큰은 어디에도 적거나 출력하지 마.
- 결과를 다른 곳에 올리거나 보내지 말고 이 대화에만 적어 줘.
```

## 결과를 받으면

표를 그대로 상품분석기 채널의 검증 작업에 붙여 주세요. 맥과 다른 단계가 있으면 그 오류와 파일로 원인을 찾아서 고칩니다.
