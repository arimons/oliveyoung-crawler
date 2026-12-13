# 수집기 웹 화면을 apsim-01에 띄우고 일정관리에 연결하기 (에이전트에게 주는 지시문)

이 글을 회사 맥에서 도는 코딩 에이전트에게 그대로 붙여 넣으면 된다.

1. apsim-01 에 ssh 로 들어가(맥미니 → ap494181 → apsim-01, 기존 방식) oliveyoung-crawler 작업본에서
   `git fetch && git checkout collector-web && git pull` 한다. 작업본이 없으면 `~/Developer/oliveyoung-crawler` 에 받는다.
2. `cd v2 && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-web.txt`
3. `beautyscope.json` 이 없으면 `beautyscope.example.json` 을 복사한다. 이미 있으면 `"ai"` 칸만 예시에서 가져와 붙인다.
   - `ai.base_url` 은 apsim-01 의 llama-server 주소(…/v1 까지). 일정관리 서버가 쓰는 `MEETING_LOCAL_LLM_URL` 과 같은 서버다.
     값만 확인하고 대화에 다른 환경변수나 열쇠를 옮겨 적지 않는다.
   - `ai.model` 은 llama-server 가 알려 주는 모델 이름(`curl -s <base_url>/models`).
4. 기존 수집 데이터가 있으면 같은 `data/beautyscope.db` 를 쓴다(웹 화면이 jobs·analyses·settings 표를 덧붙일 뿐 기존 표는 그대로).
5. `deploy/beautyscope-web.service` 를 경로에 맞게 고쳐 사용자 서비스로 등록하고 켠다.
   확인: `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8030/collect` 가 200.
6. 일정관리 저장소에서 `feature/product-collector` 브랜치를 확인하고 테스트(`scripts/test_summary.sh`)를 돌린 뒤,
   평소 방식(main 병합 → `scripts/deploy.sh`)으로 반영한다. 수집기 주소가 8030 이 아니면 일정관리 환경에
   `SCHEDULE_COLLECTOR_URL` 을 준다.
7. 일정관리에 로그인해 상단바 "상품 수집기 ↗" → 수집·DB·AI 분석 세 화면이 열리는지, 이미 받아 둔 상품 하나로
   보고서가 보이는지, AI 분석 한 번이 끝나는지 확인하고 결과를 짧게 알려 준다.
