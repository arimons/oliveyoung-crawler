# 원격 세션용 설치/확인 지시문

아래 블록 전체를 복사해서 서버(또는 맥)에서 돌아가는 Claude 세션에 붙여 넣으면 됩니다.
설치와 첫 확인(probe)까지만 하고, 수집은 하지 않도록 범위를 정해 두었어요.

```text
arimons/oliveyoung-crawler 저장소의 beautyscope-v2 브랜치에 있는 새 수집기를 이 컴퓨터에 설치하고, 올리브영에 접속이 되는지까지만 확인해 줘.

1. 작업 폴더를 하나 정해서 저장소를 받아 줘.
   git clone -b beautyscope-v2 https://github.com/arimons/oliveyoung-crawler.git
   cd oliveyoung-crawler/v2
   (이미 받아 둔 저장소가 있으면 git fetch 후 beautyscope-v2 브랜치로 바꿔서 v2 폴더로 가 줘.)
2. python3 --version 으로 3.10 이상인지 확인해 줘. 낮으면 멈추고 버전만 알려 줘.
3. 가상환경을 만들고 패키지를 설치해 줘.
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   pip 가 인터넷(PyPI)에 접속하지 못하면 다른 방법을 찾지 말고 오류 메시지만 알려 줘. 회사 프록시 설정 문제일 수 있어.
4. 인터넷 없이 도는 테스트를 실행해 줘.
   python -m unittest discover -s tests -t .
   16개가 모두 통과하는지 알려 줘.
5. 올리브영 접속 확인을 딱 한 번만 실행해 줘. 요청은 10번 이내, 5초 이상 간격으로 알아서 보내.
   python -m beautyscope --db data/verify.db probe --compare
   끝나면 화면에 나온 결과와 data/probe_report.json 의 verdict, 각 단계 결과(HTTP 상태, 바이트 수, 읽은 상품 수, 상품명/가격)를 요약해 줘.

지켜 줄 것
- 사람인지 확인하는 화면(퍼즐, 체크박스 등)이 나오면 절대 풀거나 우회하지 말고 그 자리에서 멈춘 뒤 알려 줘. 프로그램도 그렇게 멈추게 되어 있어.
- probe 가 blocked, rate_limited, error 중 하나면 다시 시도하지 말고 결과만 알려 줘.
- probe 말고 search, reviews 같은 수집 명령은 실행하지 마.
- Playwright 는 설치하지 마. 필요하면 내가 따로 요청할게. (설치하려면 sudo 가 필요할 수 있어.)
- sudo 가 필요한 일, 코드 수정, git push 는 하지 마.
```

## 다음 단계로 이어갈 때 (선택)

probe 결과가 ok 이고 리뷰 데이터 주소 찾기(discover)까지 하고 싶으면, 같은 세션에 이렇게 이어서 요청하면 돼요.

```text
v2 폴더의 가상환경에서 Playwright 를 설치해 줘.
pip install playwright
python -m playwright install chromium
(리눅스 서버에서 시스템 라이브러리가 없다고 나오면 python -m playwright install --with-deps chromium 이 필요하고 sudo 를 쓰게 되니, 실행하기 전에 나한테 먼저 물어봐 줘.)
그다음 VERIFY.md 의 2-6번을 순서대로 소량만 진행하고 결과를 알려 줘. 사람 확인 화면이 나오면 멈춰.
```
