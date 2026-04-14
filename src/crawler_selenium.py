"""
Oliveyoung 크롤러 - Selenium 버전
"""
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager
import time
import json
from datetime import datetime
from typing import List, Dict
import tempfile
import shutil
import os

class OliveyoungCrawler:
    """올리브영 웹사이트 크롤러"""

    def __init__(self, headless: bool = False):
        """
        크롤러 초기화

        Args:
            headless: 브라우저를 백그라운드에서 실행할지 여부 (False면 브라우저가 보임)
        """
        self.headless = headless
        self.base_url = "https://www.oliveyoung.co.kr"
        self.driver = None
        self.temp_user_data = None  # 임시 User Data 디렉토리

    def start(self):
        """브라우저 시작"""
        print("🚀 브라우저 시작 중...")

        # 프로세스별 고유 User Data 디렉토리 사용 (병렬 크롤링 지원)
        import os
        import multiprocessing
        process_id = multiprocessing.current_process().pid
        
        self.temp_user_data = os.path.abspath(f"chrome_profile_{process_id}")
        if not os.path.exists(self.temp_user_data):
            os.makedirs(self.temp_user_data)
        print(f"🔧 User Data 디렉토리: {self.temp_user_data} (PID: {process_id})")

        # ── Undetected ChromeDriver로 Cloudflare 봇 감지 우회 ──────────────
        # UC는 ChromeDriver 바이너리 자체를 패치하여 자동화 지문 제거
        try:
            import undetected_chromedriver as uc
            import time as perf_time
            total_start = perf_time.time()

            print("⏳ [1/2] Undetected ChromeDriver 초기화 중...")

            uc_options = uc.ChromeOptions()

            # 기본 안정성 옵션
            uc_options.add_argument('--no-sandbox')
            uc_options.add_argument('--disable-dev-shm-usage')
            uc_options.add_argument('--disable-gpu')
            uc_options.add_argument('--window-size=1920,1080')

            # 영구 프로필 사용 (로그인 세션 유지)
            uc_options.add_argument(f'--user-data-dir={self.temp_user_data}')

            if self.headless:
                # UC는 headless=True 인자로 처리 (--headless 직접 추가 금지)
                headless_flag = True
            else:
                uc_options.add_argument('--window-position=1850,1000')
                headless_flag = False

            print("⏳ [2/2] 브라우저 실행 중...")
            step_start = perf_time.time()

            self.driver = uc.Chrome(
                options=uc_options,
                headless=headless_flag,
                use_subprocess=False,
            )

            elapsed = perf_time.time() - total_start
            print(f"⏱️  UC Chrome 총 시작 시간: {elapsed:.2f}초")

        except ImportError:
            # UC 설치 안 된 경우 기존 방식으로 fallback
            print("⚠️ undetected-chromedriver 미설치 — 기본 Selenium으로 대체 시작...")
            import time as perf_time
            from webdriver_manager.chrome import ChromeDriverManager

            options = webdriver.ChromeOptions()
            options.page_load_strategy = 'eager'
            options.add_argument('--no-sandbox')
            options.add_argument('--disable-dev-shm-usage')
            options.add_argument('--disable-gpu')
            options.add_argument('--disable-blink-features=AutomationControlled')
            options.add_experimental_option("excludeSwitches", ["enable-automation"])
            options.add_experimental_option('useAutomationExtension', False)
            options.add_argument(f'--user-data-dir={self.temp_user_data}')
            options.add_argument('--window-size=1920,1080')
            if self.headless:
                options.add_argument('--headless=new')
            else:
                options.add_argument('--window-position=1850,1000')

            try:
                driver_path = ChromeDriverManager().install()
                driver_dir = os.path.dirname(driver_path)
                exe = os.path.join(driver_dir, "chromedriver.exe")
                valid_path = exe if os.path.exists(exe) else (driver_path if driver_path.endswith('.exe') else None)
                if valid_path:
                    self.driver = webdriver.Chrome(service=Service(valid_path), options=options)
                else:
                    self.driver = webdriver.Chrome(options=options)
            except Exception as fe:
                print(f"⚠️ WebDriver Manager 실패, 시스템 PATH 사용: {fe}")
                self.driver = webdriver.Chrome(options=options)

            # 공통 후처리
            if self.driver:
                try:
                    self.driver.execute_script(
                        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
                    )
                except Exception:
                    pass
                self.driver.implicitly_wait(10)
                print("✅ 브라우저 시작 완료")
            else:
                print("❌ 브라우저 드라이버가 생성되지 않았습니다.")

        except Exception as e:
            print(f"❌ 브라우저 시작 실패: {e}")
            # 드라이버 종료 시도
            if self.driver:
                try:
                    self.driver.quit()
                except:
                    pass
                self.driver = None
            raise e

    def stop(self):
        """브라우저 종료"""
        if self.driver:
            try:
                self.driver.quit()
            except:
                pass
            print("🛑 브라우저 종료")
        self.driver = None
        
        # 프로세스별 프로파일 폴더 삭제
        if self.temp_user_data and os.path.exists(self.temp_user_data):
            try:
                import shutil
                shutil.rmtree(self.temp_user_data)
                print(f"🗑️  프로파일 폴더 삭제: {self.temp_user_data}")
            except Exception as e:
                print(f"⚠️  프로파일 폴더 삭제 실패: {e}")


    def login(self, user_id: str, password: str) -> bool:
        """
        올리브영 로그인 수행 (로그인 성공 시 True 반환)
        - 실제 로그인 URL: /store/login/loginForm.do
        - 쿠키(MBR_CD 또는 redirectUrl 소실)로 로그인 상태 판단
        """
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC

        if not user_id or not password:
            print("⚠️  올리브영 ID/PW가 설정되지 않아 로그인을 건너뜁니다.")
            return False

        LOGIN_URL = "https://www.oliveyoung.co.kr/store/login/loginForm.do"
        MAIN_URL  = "https://www.oliveyoung.co.kr"

        def is_logged_in() -> bool:
            """쿠키로 로그인 상태 판단 (MBR_CD, OLVTR_SID, OLV_SESSION 중 하나)"""
            try:
                cookies = {c['name']: c['value'] for c in self.driver.get_cookies()}
                return bool(
                    cookies.get('MBR_CD') or
                    cookies.get('OLVTR_SID') or
                    cookies.get('OLV_SESSION')
                )
            except Exception:
                return False

        # ── 이미 로그인 상태 확인 ─────────────────────────────────────
        try:
            self.driver.get(MAIN_URL)
            time.sleep(1)
            if is_logged_in():
                print("✅ 이미 로그인된 상태입니다.")
                return True
        except Exception:
            pass

        # ── 로그인 시도 ───────────────────────────────────────────────
        try:
            print("🔐 올리브영 로그인 시도 중...")
            self.driver.get(LOGIN_URL)
            time.sleep(2)

            wait = WebDriverWait(self.driver, 10)

            # ID 입력 — 올리브영 실제 폼: id="loginId", name="loginId"
            id_input = wait.until(EC.presence_of_element_located(
                (By.CSS_SELECTOR,
                 "input#loginId, input[name='loginId'], input[name='userId'], input#userId")
            ))
            id_input.clear()
            id_input.send_keys(user_id)
            print(f"  📝 아이디 입력 완료 (field: {id_input.get_attribute('id') or id_input.get_attribute('name')})")

            # PW 입력 — 올리브영 실제 폼: id="password", name="password"
            pw_input = self.driver.find_element(
                By.CSS_SELECTOR,
                "input#password, input[name='password'], input[name='userPasswd'], input[type='password']"
            )
            pw_input.clear()
            pw_input.send_keys(password)
            print(f"  🔑 비밀번호 입력 완료 (field: {pw_input.get_attribute('id') or pw_input.get_attribute('name')})")


            # 로그인 버튼 클릭 (여러 방식 시도)
            clicked = False
            for btn_sel in ["button.btn_login", ".login-btn", "button[type='submit']", "input[type='submit']"]:
                try:
                    btn = self.driver.find_element(By.CSS_SELECTOR, btn_sel)
                    btn.click()
                    clicked = True
                    print(f"  🖱️ 로그인 버튼 클릭 ({btn_sel})")
                    break
                except Exception:
                    continue

            if not clicked:
                # JS로 폼 직접 submit
                print("  ⚠️ 버튼 미발견 — JS 폼 submit 시도")
                self.driver.execute_script(
                    "document.querySelector('form').submit();"
                )

            time.sleep(3)

            # 성공 여부 확인
            if is_logged_in():
                print("✅ 올리브영 로그인 성공!")
                return True
            if "loginForm" not in self.driver.current_url:
                print("✅ 올리브영 로그인 성공! (URL 이탈 확인)")
                return True

            print(f"❌ 로그인 실패 — 현재 URL: {self.driver.current_url}")
            print("   ID/PW를 확인하거나 브라우저에서 수동 로그인 후 재시도하세요.")
            return False

        except Exception as e:
            print(f"❌ 로그인 중 오류 발생: {e}")
            return False

    def is_alive(self) -> bool:
        """브라우저 세션이 유효한지 확인"""
        if not self.driver:
            return False
        try:
            # 가벼운 명령으로 세션 확인
            _ = self.driver.window_handles
            return True
        except Exception:
            return False

    def search_product(self, keyword: str):
        """
        제품 검색

        Args:
            keyword: 검색할 제품명
        """
        print(f"🔍 '{keyword}' 검색 중...")

        try:
            # 검색창 찾기 및 클릭
            wait = WebDriverWait(self.driver, 10)
            search_box = wait.until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "input[placeholder*='검색']"))
            )

            # 검색어 입력
            search_box.clear()
            search_box.send_keys(keyword)
            search_box.send_keys(Keys.RETURN)

            time.sleep(3)  # 검색 결과 로딩 대기
            print(f"✅ 검색 완료: {self.driver.title}")

        except Exception as e:
            print(f"❌ 검색 중 오류: {e}")
            raise

    def extract_product_info(self, max_products: int = 10) -> List[Dict]:
        """
        상품 정보 추출

        Args:
            max_products: 추출할 최대 상품 개수

        Returns:
            상품 정보 리스트
        """
        print(f"📊 상품 정보 추출 중 (최대 {max_products}개)...")
        products = []

        try:
            # 상품 정보 컨테이너 찾기
            wait = WebDriverWait(self.driver, 10)
            product_elements = wait.until(
                EC.presence_of_all_elements_located((By.CSS_SELECTOR, ".prd_info"))
            )

            print(f"   찾은 상품 개수: {len(product_elements)}개")

            for idx, product in enumerate(product_elements[:max_products]):
                try:
                    # 상품명
                    try:
                        name_elem = product.find_element(By.CSS_SELECTOR, ".prd_name")
                        name = name_elem.text.strip()
                    except:
                        name = "상품명 없음"

                    # 가격
                    try:
                        price_elem = product.find_element(By.CSS_SELECTOR, ".prd_price")
                        price = price_elem.text.strip()
                    except:
                        price = "가격 정보 없음"

                    # 브랜드 (상품명에서 추출 시도)
                    try:
                        brand_elem = product.find_element(By.CSS_SELECTOR, ".tx_brand")
                        brand = brand_elem.text.strip()
                    except:
                        # 브랜드 정보가 별도로 없으면 상품명의 첫 부분을 브랜드로 사용
                        brand = name.split()[0] if name and name != "상품명 없음" else "브랜드 정보 없음"

                    # 상품 URL
                    try:
                        link_elem = product.find_element(By.CSS_SELECTOR, "a")
                        url = link_elem.get_attribute("href")
                        if not url.startswith("http"):
                            url = self.base_url + url
                    except:
                        url = ""

                    product_data = {
                        "순번": idx + 1,
                        "상품명": name,
                        "브랜드": brand,
                        "가격": price,
                        "URL": url,
                        "수집시각": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    }

                    products.append(product_data)
                    print(f"  {idx+1}. {brand} - {name} ({price})")

                except Exception as e:
                    print(f"  ⚠️  {idx+1}번 상품 추출 실패: {e}")
                    continue

            print(f"✅ 총 {len(products)}개 상품 정보 추출 완료")

        except Exception as e:
            print(f"❌ 상품 정보 추출 중 오류: {e}")
            import traceback
            traceback.print_exc()

        return products

    def save_to_json(self, data: List[Dict], filename: str):
        """
        데이터를 JSON 파일로 저장

        Args:
            data: 저장할 데이터
            filename: 파일명
        """
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filepath = f"data/{filename}_{timestamp}.json"

        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        print(f"💾 데이터 저장 완료: {filepath}")
        return filepath

    def save_to_csv(self, data: List[Dict], filename: str):
        """
        데이터를 CSV 파일로 저장

        Args:
            data: 저장할 데이터
            filename: 파일명
        """
        import pandas as pd

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filepath = f"data/{filename}_{timestamp}.csv"

        df = pd.DataFrame(data)
        df.to_csv(filepath, index=False, encoding='utf-8-sig')

        print(f"💾 데이터 저장 완료: {filepath}")
        return filepath
