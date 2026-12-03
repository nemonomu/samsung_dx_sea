# Amazon TV GUI 장애 대응 검토 (2026-12-03)

## 현재 상태

후속 변경: TV 상세 수집에 `continue_shopping.py`를 연결했다. 기존 DrissionPage 세션에서 일반 버튼을 클릭하고 같은 ASIN과 상품 제목을 확인한다. 아래 수동 대응 모듈에 관한 내용은 별도 시제품이다. 후속 테스트는 로컬 장애 화면 재현에서 감지·클릭·같은 상품 확인·상세 가격 추출을 통과했고, 실제 Amazon 상품 B0FV57TPWT는 버튼 없이 열려 가격 $149.99를 확인했다. 실제 Amazon 장애 화면에서 클릭과 수집 재개, 원격 RDP 및 BAT 실행은 미확인이다.

로컬 브라우저 반복 실행 중 한 차례 클릭 후 페이지 전환이 발생하지 않았고, 타임아웃과 스크린샷 저장으로 실패 처리됐다. 원인은 확인되지 않았다. 이후 수정본의 로컬 재실행은 통과했다. 테스트의 다른 상세 필드 및 저장은 모의 처리했으며 가격 추출만 실제 상세 메서드로 확인했다. 보안 확인을 모두 식별한다는 보장은 없다.

실험 단계다. `manual_challenge.py`는 크롤러에서 아직 호출하지 않는다. ENV만 설정해도 운영에 적용되지 않는다. 관리자 알림과 정상 페이지·요청 대상 일치 검증을 호출자가 제공해야 한다. 운영 경로의 호출 지점, 통지 수신 및 실제 브라우저 접근 조건을 검증하기 전에는 운영 재개 기능으로 취급할 수 없다.

로컬 기준 코드 `60e0853`에서 TV 기본 경로는 DrissionPage `self.page`, 별도 UC 경로는 동일한 표면의 `UCPage`다. `recover_amazon_pages()`는 MAIN/BSR/상세와 장바구니에서 호출되며 일반 오류 페이지도 다룬다. 초기 브라우저 설정 및 로그인 등의 모든 탐색을 이 함수가 다루는 것은 아니다. 챌린지 해제 후에는 해당 호출의 기대 URL/상품 및 페이지 종류에 맞는 긍정 검증이 필요하며, 단순 챌린지 문구 부재는 정상 접근의 증거가 아니다. 운영 AWS의 실제 실행 파일과 배포 커밋, 알림 수신 및 GUI 접근 가능성은 미확인이다.

## 소스 및 라이선스

| 도구 | 확인한 구현 | 라이선스 | 적용 판단 |
|---|---|---|---|
| OpenCV + PyAutoGUI | [템플릿 매칭](https://github.com/opencv/opencv/blob/4.x/modules/imgproc/src/templmatch.cpp), [마우스 다운](https://github.com/asweigart/pyautogui/blob/master/pyautogui/__init__.py) | [OpenCV 4.x Apache-2.0](https://github.com/opencv/opencv/blob/4.x/LICENSE), [PyAutoGUI BSD-3-Clause](https://github.com/asweigart/pyautogui/blob/master/LICENSE.txt) | 이미지와 물리 화면 입력. DPI·화면 가림·포커스·다중 모니터 영향을 실제 환경에서 확인해야 한다. 소스 파일과 의존성별 고지도 확인한다. |
| SeleniumBase | [BaseCase와 클릭](https://github.com/seleniumbase/SeleniumBase/blob/master/seleniumbase/fixtures/base_case.py) | [MIT](https://github.com/seleniumbase/SeleniumBase/blob/master/LICENSE) | WebDriver 중심. 현재 DrissionPage 세션을 그대로 공유하는 경로는 미검증이며 별도 브라우저를 생성할 수 있다. |
| OculiX | [Screen](https://github.com/oculix-org/Oculix/blob/master/API/src/main/java/org/sikuli/script/Screen.java), [Region mouseDown/mouseUp](https://github.com/oculix-org/Oculix/blob/master/API/src/main/java/org/sikuli/script/Region.java) | [MIT](https://github.com/oculix-org/Oculix/blob/master/LICENSE) | 화면 인식과 입력, Java 런타임 필요. 현재 Java 실행 파일 PATH에서 발견되지 않았다. |
| CDPilot | [Node 런처와 Python 위임](https://github.com/mehmetnadir/cdpilot/blob/main/bin/cdpilot.js), [패키지](https://github.com/mehmetnadir/cdpilot/blob/main/package.json) | [MIT](https://github.com/mehmetnadir/cdpilot/blob/main/LICENSE) | CDP 기반 브라우저 조작. 기존 탭과 세션에 안전하게 연결되는지 미검증. 자동 챌린지 해결 기능은 수동 처리 요구와 별개다. |
| Airtest | [Template·touch API](https://github.com/AirtestProject/Airtest/blob/master/airtest/core/api.py) | [Apache-2.0](https://github.com/AirtestProject/Airtest/blob/master/LICENSE) | 이미지와 기기 입력 중심. Windows 세션 및 누르기 동작은 실측하지 않았다. |

라이선스는 연결한 저장소의 최상위 라이선스 기준이며 배포물 및 하위 의존성 라이선스 전체 감사는 아니다.

## 실행한 검증

- 일반 Python에서 `python -m unittest amazon.tv.test.test_manual_challenge -v`: 4/4. 모의 페이지에서 비활성, 일반 오류, 확인 화면 제거 후 긍정 검증, 타임아웃을 확인했다. 실제 관리자 처리와 크롤러 호출 경로는 아니다.
- `gui_fixture_test.py`: 격리 Chrome headless, 900×500, 배율 1, 자체 HTML, 기존 실험실 Playwright와 임시 설치 OpenCV 5.1.0.95. 버튼 이미지는 같은 화면의 요소 캡처다. OpenCV 매칭 1.0000으로 두 좌표를 찾고 Playwright 브라우저 입력으로 click 1/1 및 0.8초 hold 1/1을 확인했다. 입력부터 결과 확인까지 각각 0.030초, 0.818초. 브라우저 시작·인식 시간은 제외했다.
- 위 측정은 샘플 한 회이고 각 후보 도구의 성공률·처리시간·CPU·메모리 비교가 아니다. PyAutoGUI, SeleniumBase, OculiX, CDPilot, Airtest 실행과 실제 마우스 제어는 확인하지 않았다. OpenCV는 운영 설치본이 아니라 `tmp/gui-eval-deps`에 설치해 시험했다. 운영 DB에 연결하지 않았다.

## 남은 작업

실제 운영 진입점·환경과 브라우저 세션 연결을 확인하고, 각 경로에서 기대 대상 및 정상 페이지 검증을 정한 뒤 모듈을 연결해야 한다. 같은 세션에서 관리자가 처리할 수 있는 접근 방법과 실제 알림 수신을 검증해야 한다. 모든 후보를 동일한 독립 환경의 자체 페이지에서 반복 실행해 시간과 리소스를 측정하고, 실패·미설치도 별도로 기록해야 한다. 실제 BAT/스케줄러 경로와 변경된 재개 흐름 검증은 수행하지 않았다.
