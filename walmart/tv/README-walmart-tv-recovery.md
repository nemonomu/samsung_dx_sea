# 미국 Walmart TV 수집 및 복구

신규 배치는 고정 페이지 제한 없이 MAIN 300개와 BSR 100개를 수집합니다. 중복·중고·비제품 등을 제외하고 각 목표에 도달하면 저장을 멈춥니다. MAIN에 이미 있는 상품도 BSR 순위에 포함합니다. DB에서 두 목록의 상품과 순위를 검증한 뒤 상세 수집을 시작합니다.

**한쪽이라도 미달하면 상세 수집과 복구가 모두 차단됩니다.** 사이트의 마지막 페이지, 반복 페이지, 차단 등으로 목표를 채우지 못하면 기존 배치를 그대로 두고 새 배치로 처음부터 수집하세요. 재개 시 기존 목록을 추가하거나 변경하지 않습니다. DB 검증에 실패하면 상세 작업을 진행하지 않습니다.

요청별 1차 접속은 Scrapling → curl_cffi Chrome → 격리 SeleniumBase Chrome 순서이며, 각 경로를 최대 한 번 사용합니다. 1차 전체 최대 세 번은 기존 실험본의 경로별 최대 세 번과 다릅니다. 요청 시작 간격은 기본 5초이며, 401·403·429 응답이 확인되면 실행이 끝날 때까지 10.1초로 늘어납니다.

## 다른 Windows PC에서 준비

배포 ZIP 전체를 압축 해제하고 `walmart/tv/setup_windows.bat`을 한 번 실행합니다. 대상 PC에는 기존 64비트 Python 3.11과 Chrome이 필요합니다. 설치기는 두 프로그램의 존재만 확인하고, 접속용 `.venv`와 별도 `seleniumbase-venv`에 수집 도구 의존성을 설치합니다. 도구 설치와 SeleniumBase의 드라이버 준비에는 인터넷 연결이 필요합니다. 이미 있는 설정 파일은 건드리지 않습니다.

대상 PostgreSQL 설정이 없다면 최초 `run_walmart_tv.bat` 실행 시 압축 해제한 루트에 예제 `config.py`가 자동 생성되고 실행이 멈춥니다. 그 파일의 DB 접속 정보를 실제 값으로 수정한 뒤 다시 실행하세요. 기존 `config.py`는 덮어쓰지 않습니다. 예제에는 `DB_CONFIG`와 비어 있는 `EMAIL_CONFIG`가 있습니다. 메일을 사용할 때만 기존 프로젝트의 메일 설정을 추가합니다. ZenRows 키는 대상 PC의 `ZENROWS_API_KEY` 환경 변수 또는 `walmart/config.py`에 설정합니다. DB 계정과 ZenRows 키는 배포 ZIP에 들어 있지 않으므로 대상 PC에서 별도로 등록해야 합니다. 설정값은 공유 저장소나 로그에 넣지 마세요.

설치 상태만 다시 확인하려면 PowerShell에서 `walmart/tv/setup_windows.ps1 -CheckOnly`를 실행합니다. 환경 변수 `WALMART_SELENIUMBASE_PYTHON`으로 별도 SeleniumBase Python을 지정할 수도 있습니다. 운영 적재에는 DB 연결이 필요합니다.

## 배포 ZIP 만들기

개발 저장소에서 `walmart/tv/build_distribution.ps1`을 실행하면 `dist`에 단독 배포 ZIP이 생성됩니다. ZIP에는 `common`과 Walmart TV의 실행 파일·고정 의존성 목록이 포함됩니다. `config.py`, API 키, 가상환경, 로그, 기존 수집 결과와 쿠키는 포함하지 않습니다. `walmart/tv` 폴더만 따로 복사하면 공통 코드가 없어 실행되지 않으므로 ZIP 전체 구조를 유지해야 합니다.

## 실행

- `run_walmart_tv.bat`: 새 배치를 실행합니다.
- `run_walmart_tv_recovery.bat`은 이 실행기가 기록한 최근 배치의 상세 작업만 재개합니다.
- `run_walmart_tv_zenrows_recovery.bat [batch_id]`: 기록된 상세 실패를 ZenRows로 복구합니다. 두 복구 BAT 모두 실행 전에 DB의 MAIN 300개와 BSR 100개를 검증합니다.

기존 통합 크롤러는 프로젝트 루트에서 `python -m walmart.tv.wmart_tv_crawl`로 새 배치를 실행합니다. 목록이 완성된 배치의 상세 재개 명령은 `python -m walmart.tv.wmart_tv_crawl --resume-from detail --batch-id <batch_id>`입니다. 기존 호환 옵션 `--resume-from main`, `--resume-from bsr` 또는 배치 ID만 지정한 경우에도 목록을 재수집하지 않습니다.

화면을 표시할 수 있는 Windows 세션에서는 SeleniumBase 차례에 수집 전용 Chrome 창이 별도 프로필로 자동 실행됩니다. 같은 배치에서는 이 창을 계속 사용합니다. 화면을 표시할 수 없는 세션은 기존 헤드리스 SeleniumBase를 사용합니다.

`[WALMART VERIFICATION]` 로그가 나오면 크롤러가 연 탭에서 수동 확인을 완료하세요. 최대 3분간 같은 탭을 관찰합니다. 상세 복구는 대상 상품 ID, SKU, 상품명, 현재 가격, 화면 크기를 확인하고 기존 응답 검증도 통과했을 때 기록합니다. 목록에서 SKU를 추출할 수 있으면 상세에서 확인한 SKU와 대조합니다. 검증 후에도 상품 정보를 확인할 수 없으면 `product_not_verified`를 기록합니다.

`transport_events.jsonl`에 검증 감지 시각(UTC), 요청·검증 URL, 캡처와 결과를 기록합니다. PNG는 배치의 `evidence/`에 남습니다. `status.json`의 `transport_request_counts`는 이번 실행의 검증 감지·해소·미해소와 상품 상세 요청 실패 **시도**를 따로 집계합니다. 상세 미저장은 기존 적재 결과 기준으로 집계합니다.

실행이 끝나면 텔레그램으로 완료·부분 수집·오류·중단을 한 번 알립니다. `walmart/tv/.env.telegram`이 있으면 파일의 `TELEGRAM_BOT_TOKEN`과 `TELEGRAM_CHAT_ID`를 먼저 사용합니다. 이 파일은 Git과 배포 ZIP에서 제외됩니다. 파일이 없으면 실행하는 Windows 사용자의 Walmart 암호화 설정이나 기존 Carrefour 설정을 사용합니다.

Walmart 암호화 설정을 새로 등록하려면 대상 PC에서 봇에 `/start`를 보낸 뒤 `telegram_setup.bat`을 실행하세요. 개인 대화가 하나만 감지되어야 합니다. 암호화 설정은 등록한 Windows 사용자에게 연결됩니다. 설정이 없거나 알림이 실패해도 수집 결과는 바뀌지 않습니다. Python 시작 전 BAT 오류, 강제 종료, 인자 오류 및 중복 실행으로 시작하지 않은 경우는 알리지 못합니다. 설정 BAT는 메시지를 보내지 않습니다.

배치 상태와 복구 파일은 저장소의 `recovery/walmart_tv_batches/<batch_id>/`에 남습니다. 기존 방식으로 실행된 배치에는 이 실행기의 체크포인트가 없으므로 재개 대상으로 사용하지 않습니다. 상세 복구에 ZenRows 비용이 발생할 수 있습니다. 다른 요청의 배송지 ZIP이 확인되지 않거나 일치하지 않으면 상세 대체 응답을 미확인으로 남깁니다.

유사상품명은 최초 상세 페이지, 페이지의 BTF 추천 응답, 브라우저 추천 영역 순으로 확인합니다. HTTP 상세 후 브라우저를 새로 열 때는 별도 세션이므로 ZIP 일치를 확인해도 동일 세션이나 판매 조건이 증명되지는 않습니다. 기존 브라우저 페이지를 재사용하면 추가 탐색 없이 내용을 기다립니다. 추천이 확인되지 않은 경우 1차 수집 후 ZenRows 복구 대상으로 남깁니다. 응답의 상품 옵션이나 대체 경로의 배송지가 미확인인 경우 기존 경로에서 채택하던 값도 보류될 수 있습니다.

이 BAT는 기존 설정의 실제 DB 저장 경로를 호출합니다. 운영 DB에 연결된 상태에서는 검증용으로 실행하지 마세요. 실접속, 실패 인계 및 저장 검증 여부는 작업 결과를 확인하세요.
