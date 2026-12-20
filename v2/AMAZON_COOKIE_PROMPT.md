# 아마존 로그인 쿠키를 apsim-01 에 넣고 리뷰 수집 확인하기 (맥에서 에이전트에게 주는 지시문)

쿠키 파일(`~/Downloads/cookies.txt`)이 있는 맥에서 도는 Claude 세션에 아래 블록 전체를 붙여 넣으면 됩니다.
맥에서 apsim-01 로 쿠키 파일을 옮기고, 브랜치 `feat/amazon-cookie-reviews` 코드로 IOPE·medicube 리뷰를 받아 개수만 돌려줍니다.
아마존 요청은 모두 합쳐 80번 안팎입니다(하루 한도 200).

```text
아마존 리뷰를 로그인 쿠키로 받는 새 수집기 코드를 회사 리눅스 서버 apsim-01 에서 확인해 줘.
너는 지금 내 맥에 있고, 서버 작업은 이 맥에서 ssh 로 apsim-01 에 접속해서 해.
쿠키 파일은 이 맥의 ~/Downloads/cookies.txt 야. 이 파일은 아마존 계정 열쇠라서 아래 '지켜 줄 것'을 꼭 지켜 줘.

0. 접속 확인
   ssh -o BatchMode=yes apsim-01 'hostname; python3 --version'
   - 안 되면 ~/.ssh/config 의 Host 이름들만 보고(내용 중 키·비밀번호 줄은 출력하지 마) 경유 서버를 찾아
     ssh -o BatchMode=yes -o ProxyJump=ap494181 apsim-01 'hostname' 처럼 다시 해 봐. 경유가 두 단계면 -o ProxyJump=맥미니이름,ap494181.
   - 그래도 안 되거나 비밀번호·키를 물으면 다른 방법을 찾지 말고 멈추고 알려 줘.
   - 아래에서 ssh/scp 는 여기서 된 방법(옵션 포함)으로 써. 아래 예시는 ssh apsim-01 로 적었어.

1. 쿠키 파일 확인 (맥, 내용은 보지 않음)
   ls -l ~/Downloads/cookies.txt && wc -l < ~/Downloads/cookies.txt
   grep -c 'amazon\.com' ~/Downloads/cookies.txt
   - 파일이 없거나 amazon.com 줄이 0이면 멈추고 알려 줘. cat, head, less 로 열지 마.

2. 서버로 옮기기 (기본 자리 ~/.config/beautyscope/amazon-cookies.txt)
   ssh apsim-01 'mkdir -p ~/.config/beautyscope && chmod 700 ~/.config/beautyscope'
   scp ~/Downloads/cookies.txt apsim-01:.config/beautyscope/amazon-cookies.txt
   ssh apsim-01 'chmod 600 ~/.config/beautyscope/amazon-cookies.txt && ls -l ~/.config/beautyscope/'
   - apsim-01 에 맥에서 바로 못 보내고 맥미니를 거쳐야 하면, 맥미니의 /tmp/amz-cookies.txt 로 먼저 보내고 맥미니에서 apsim-01 로 보낸 뒤
     맥미니의 /tmp/amz-cookies.txt 를 지워 줘.
   - 권한이 -rw------- 인지 알려 줘.

3. 코드 받기 (서버의 ~/beautyscope-verify 폴더, 운영 중인 ~/Developer/oliveyoung-crawler 는 건드리지 마)
   ssh apsim-01 'mkdir -p ~/beautyscope-verify && cd ~/beautyscope-verify && (test -d oliveyoung-crawler || git clone https://github.com/arimons/oliveyoung-crawler.git) && cd oliveyoung-crawler && git fetch origin feat/amazon-cookie-reviews && git checkout -B feat/amazon-cookie-reviews origin/feat/amazon-cookie-reviews && git log --oneline -1'
   - 서버에서 GitHub 접속이나 인증이 안 되면, 맥에서 받은 뒤 v2 폴더만 복사해 줘.
     git clone -b feat/amazon-cookie-reviews https://github.com/arimons/oliveyoung-crawler.git /tmp/oy-amz
     rsync -a --exclude data --exclude .venv --exclude __pycache__ /tmp/oy-amz/v2/ apsim-01:~/beautyscope-verify/oliveyoung-crawler/v2/
   - 마지막 커밋 번호를 기록해 줘.

4. 설치와 오프라인 테스트 (서버 v2 폴더)
   cd ~/beautyscope-verify/oliveyoung-crawler/v2 && (test -d .venv || python3 -m venv .venv) && . .venv/bin/activate && pip install -q -r requirements.txt
   python -m unittest tests.test_amazon_cookies tests.test_sites tests.test_basic
   - 통과 수를 알려 줘. pip 가 인터넷에 못 나가면 다른 경로를 찾지 말고 오류만 알려 줘.

5. 쿠키 확인 (아마존 요청 1번). 서버 v2 폴더, 가상환경 켠 상태. 모든 명령에 --db data/verify.db --no-browser 를 붙여.
   python -m beautyscope --db data/verify.db --no-browser cookie-check "https://www.amazon.com/dp/B0GMRSG6YF"
   - 출력의 ok, private, amazon_cookies(개수), login_cookies(이름 목록), signed_in, reviews_on_first_page, reviews_total 을 알려 줘.
   - signed_in 이 false 이거나 ok 가 false 면 여기서 멈추고 message 를 그대로 알려 줘. 다시 시도하지 마.

6. 리뷰 수집 (명령 사이 30초 쉬기)
   a. python -m beautyscope --db data/verify.db --no-browser product "https://www.amazon.com/dp/B0GMRSG6YF"
      - 이름, 가격·통화, 평점, review_count
   b. python -m beautyscope --db data/verify.db --no-browser reviews "https://www.amazon.com/dp/B0GMRSG6YF" --sort stars --max 1000
      - 마지막 줄의 가져온 수·새로 저장 수, 로그의 '아마존 리뷰 …/… : 해당 리뷰 N개' 줄들과 '아마존 리뷰 별점별 전부: N개'
   c. python -m beautyscope --db data/verify.db --no-browser reviews "https://www.amazon.com/dp/B0GMRSG6YF" --sort latest
      - 이어 받기 확인. 새로 저장 0개 근처여야 해.
   d. python -m beautyscope --db data/verify.db --no-browser product "https://www.amazon.com/dp/B0HC75TBFX"
   e. python -m beautyscope --db data/verify.db --no-browser reviews "https://www.amazon.com/dp/B0HC75TBFX" --max 250
      - 기본 방식(balanced: 유용 40%·낮은평점 40%·최신 20%). 가져온 수, 묶음별 개수 줄
   f. python -m beautyscope --db data/verify.db stats "https://www.amazon.com/dp/B0GMRSG6YF"
      python -m beautyscope --db data/verify.db stats "https://www.amazon.com/dp/B0HC75TBFX"
      python -m beautyscope --db data/verify.db cooldown
   g. 상품별 최신 3개 (날짜·평점·본문 앞부분)
      python -c "import sqlite3,sys;db=sqlite3.connect('data/verify.db');[print(r) for r in db.execute(\"select date,rating,substr(text,1,40) from reviews where site='amazon' and product_id=? order by date desc limit 3\",(sys.argv[1],))]" B0GMRSG6YF
      (B0HC75TBFX 도 같은 식으로)
   - 어느 명령이든 '멈춤(로그인 필요)' (종료 코드 6)이 나오면 바로 멈추고 그 문장을 그대로 알려 줘. 다시 시도하거나 로그인 화면을 채우지 마.
     '추가 확인(인증 코드 등)' 이면 아마존이 서버 위치를 보고 다시 확인하려는 거라, 내가 브라우저에서 처리하고 쿠키를 다시 내보내야 해.
   - Robot Check(사람 확인 화면)나 차단으로 멈추면 풀거나 우회하지 말고 멈춘 뒤 알려 줘.
   - data/debug/ 에 새 파일이 생기면 이름만 알려 줘(내용은 출력하지 마. 아마존 화면 맨 위에 계정 이름이 있을 수 있어).

7. 마지막에 아래 표로 정리해 줘.
   | 단계 | 결과 | 숫자 | 메모 |
   단계: 접속, 쿠키 옮기기(권한), 코드 버전, 테스트, cookie-check, IOPE 상품, IOPE 리뷰(stars), IOPE 재실행, medicube 상품, medicube 리뷰(balanced), stats/cooldown.
   그리고 상품마다 '상품 페이지 리뷰 수(review_count)' 와 '저장된 리뷰 수' 를 나란히 적어 줘.
   그 뒤 맥의 ~/Downloads/cookies.txt 를 지울지 나에게 물어봐(지우는 건 내가 좋다고 한 뒤에만).

지켜 줄 것
- 쿠키 파일 내용(값)을 출력·복사·요약하지 마. cat/head/less/grep 결과로 값이 보이는 명령도 쓰지 마. 다룰 땐 ls -l, wc, scp, chmod 만.
- 쿠키 파일을 서버의 ~/.config/beautyscope/ 말고 다른 곳(저장소 폴더, /tmp, 채팅, 메일)에 두거나 보내지 마.
- 아마존에 직접 로그인하거나 로그인 화면·인증 코드 화면을 채우지 마.
- 위에 적은 명령 말고 다른 수집 명령은 실행하지 마. --max 를 더 키우거나 반복 실행하지 마.
- 코드 수정, git commit, git push, sudo 는 하지 마. 고칠 게 보이면 무엇을 왜 고쳐야 하는지만 적어 줘.
- 서버의 ~/beautyscope-verify 와 ~/.config/beautyscope 말고 다른 폴더는 건드리지 마. 운영 중인 웹 화면 서비스도 건드리지 마.
- 결과는 이 대화에만 적어 줘.
```

## 웹 화면에서도 쓰려면 (나중에, 이 브랜치를 병합한 뒤)

웹 화면 서비스(`beautyscope-web`)가 같은 사용자로 돈다면 기본 자리 `~/.config/beautyscope/amazon-cookies.txt` 를 그대로 읽어요. 병합하고 서비스를 다시 띄운 뒤, 수집 화면에서 아마존 상품을 넣고 '리뷰 방식'을 고르면 돼요. 쿠키가 만료되면 작업 목록에 '로그인 쿠키가 만료돼 멈춤' 으로 나와요(README '아마존 리뷰: 로그인 쿠키' 5번).
