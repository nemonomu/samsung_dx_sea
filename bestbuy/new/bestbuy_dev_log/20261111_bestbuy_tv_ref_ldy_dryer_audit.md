# BESTBUY TV·REF·LDY·DRYER 검증

- 실행 시각 2026-11-11 13:53~14:18 KST. 작업 폴더 `output/bestbuy_audit_20261111`. 소스 개정 `06147a77`.
- 독립 수집은 Scrapling과 Playwright의 분리된 Chrome 세션에서 진행했다. 광고·리소스 필터를 적용하지 않았다. 초기 HTTP 요청은 TLS 신뢰 오류가 있었고, Chrome에서 목록 URL에 HTTP 200 또는 403이 섞여 나왔다. VPN 직후 10개 URL이 22초 안에 로딩되지 않았다. 재확인에서 TV 목록은 200, 상세 링크 한 건은 HTTP/2 오류였다. 이어 사용자가 열어둔 Chrome 탭 한 개에서 일반·판매순 첫 화면 8개와 프로모션 상세 SKU 16개를 확인했다.
- 기존 코드 실행 경로는 `python -m bestbuy.bestbuy_orchestrator --category <category> <step>`와 DRYER `step17_dryer --no-load`의 내부 진입점이다. 시작 URL은 운영 설정 조회 결과를 전달하고 TV 프로모션·트렌드는 로컬 CSV 설정을 사용했다. 최초 실행에 부족한 Beautiful Soup과 ZenRows 라이브러리는 검증 폴더에 설치했다. ZenRows 요청이나 DB/S3 쓰기, 알림 전송은 수행하지 않았다.
- 첫 실행은 운영 기본값이 headed라 Chrome 창이 열렸다. 사용자 요청 이후 검증 프로세스를 종료하고 독립 수집은 Playwright headless, 기존 크롤러도 검증 실행에 한해 headless로 바꿨다. 일반 검색 3개는 VPN 후 첫 페이지 fetch 오류가 각각 4회 반복됐다. 다음 600초 대기 전에 검증 프로세스를 종료했다. DRYER는 GraphQL 요청에서 실패했다. 원본과 오류는 작업 폴더에 있다.
- TV·REF 판매순은 기존 경로로 6페이지 수집 및 상위 100개씩 저장했다. 독립 첫 페이지 자연 노출 SKU는 두 품목 각 18개 전부 일치했다. 후속 페이지 전체 독립 대조는 미확인이다.
- TV 프로모션 수집은 33.79초, 16행이었다. SKU와 순서 16/16 일치. 제목 16/16은 크롤러가 카드 제목 대신 이미지 alt를 저장했다. 실제 추출 JSON을 기존 파서에 다시 입력해 16개를 재현했다. 프로모션 CSV 가격은 4개 기재, 12개 공란이었고 공란 12개는 상세에서 가격을 확인했다. 기존 크롤러 상세는 main·bsr 완료 조건에서 멈췄다. TV 트렌드는 SpotlightProduct 입력을 찾지 못해 0행으로 건너뛰었다.
- 감사 대상 크롤러 코드 변경 없음. 검증 결과와 위치별 원본은 작업 폴더의 `evidence.md`에 기록했다.

## 추가 검증

- 14:23~14:46 KST에 Playwright headless 독립 목록을 실제 페이지 번호로 수집했다. 일반과 판매순 108페이지를 보존했다. HTML 카드 103페이지 2,396회는 같은 입력으로 기존 DOM 파서를 재실행해 전부 일치했다. 나머지 5페이지는 응답 내 목록 데이터와 카드 근거를 구분했다.
- TV와 냉장고 판매순은 기존 크롤러의 실제 GraphQL 응답, 파싱, 상위 100개 결과까지 대조했다. 양쪽 전용 SKU 0개였다. 일반 및 다른 품목의 전체 실시간 크롤러 산출물은 확보하지 못했다.
- 독립 모집단에서 시드 20261111로 TV·냉장고·세탁기 30개씩 뽑아 사용자 Chrome 탭에서 동일 SKU 90개를 확인했다. Chromium headless는 TV·냉장고 각 30개에 HTTP/2 오류가 있었다. 별도의 기존 상세 진입점은 GraphQL 요청에서 실패했다. 두 경로 상세 대조는 0/90이다. 건조기는 상품명과 상세가 없는 카드의 적격을 확정할 수 없어 상세 모집단을 확정하지 못했다.
- 페이지별 원본, 파싱 재실행, 최종 상위 100개, 표본별 상태는 작업 폴더의 `evidence_followup.md`에 연결했다.

## 상세 GraphQL 전송 진단 및 저장 입력 재실행

- 14:57 KST 이후 현재 요청 생성기·전송 함수의 SKU 6673185 단일 재현에서 홈페이지 HTTP 200 뒤 GraphQL POST가 HTTP/2 상태 헤더 수신 전에 RST_STREAM INTERNAL_ERROR로 끊겼다. 단일 객체도 동일했다. Chrome HTTP/1.1은 16초, curl HTTP/1.1은 TLS 연결 뒤 38초에 첫 바이트 없이 만료됐다. 근거는 감사 폴더의 detail_transport 아래에 저장했다.
- 열린 탭의 상품 3개에서 같은 SKU의 표시값과 페이지 내 상품 GraphQL 필드를 보존해 기존 상세 출력 함수를 재실행했다. 21개 항목 중 20개 일치와 TV 모델명 1개 공란을 확인했다. TV 모델 공란은 출력 분기에 재현된다. 냉장고 6618988의 제목과 Total Capacity 사양 차이는 사이트 원본에 있다.
- 현재 연결의 실제 상세 GraphQL 실패와 저장 입력의 재실행을 분리했다. 크롤러 소스와 운영 DB·S3는 변경하지 않았다.

## 오하이오 VPN 확인 후 재시도

- 15:17~15:24 KST에 headless 단일 전송 및 기본 step08 사전 점검을 다시 실행했다. 오하이오에서도 동일 POST가 HTTP 상태 헤더 수신 전 RST_STREAM INTERNAL_ERROR로 종료됐다. 기본 상세 수집기도 fetch 오류로 종료됐다. 신규 실제 상세 응답 없음.
- TV 모델 필드 저장 영향을 좁혀 운영 PostgreSQL에서 같은 BSIN·SKU의 BESTBUY 이전 저장 행을 세 품목 각각 한 건씩 확인했다. 20개 비교 가능한 저장값은 보존한 원본 관찰값과 일치했고, TV 저장 테이블에는 sku 컬럼이 없었다. 정확한 행·배치·필드별 비교는 detail_transport/stored_batch_adjudication.csv에 있다. 운영 쓰기와 수집기 코드 변경 없음.

## 15:58 KST 재검증

- 출력은 크롤러 작업공간 output/bestbuy_restart_20261111_155820에 격리했다. 기존 수집기는 06147a7, Scrapling은 0.5.1이다. Chrome은 headless, 독립 경로는 광고·리소스 차단 없음, 요청 간 8초로 실행했다.
- TV 프로모션 05 browser_dom은 16행, 양방향 SKU·순위 16개 일치. 자체 HTML의 제목 16개가 추출 결과에서 공란이 되었고 출력은 이미지 alt 16개였다. 대상 배치의 PostgreSQL 대표 행 두 건에는 정상 제목이 저장돼 있었다. 동일 입력 재실행 근거는 promotion_title_trace.csv.
- TV 일반 01은 첫 요청 및 30초 복구 요청에서 HTTP/2 오류. TV 상세 08 단일 점검은 브라우저 GraphQL 2회 복구 후 실패. 건조기 step17 --no-load는 239초 후 browser_api_unavailable. TV 트렌드 06은 SpotlightProduct 요청 입력이 없어 0행. 프로모션 05 browser_graphql 대체 경로는 placement 요청 미발견.
- SKU 6673185는 사용자 Chrome 새로고침 후 열렸고 동일 URL 자동 Chrome에서는 HTTP/2 오류. HTTP/1.1은 무응답, Firefox는 연결 리셋. Windows 인증서 신뢰를 적용한 Scrapling HTTP도 INTERNAL_ERROR. Windows TLS 발급자 Avast Web/Mail Shield Root 확인. 연결 실패 원인 확정에는 동일 요청의 정상 경로와 실패 경로를 같은 조건으로 대조해야 한다.
- 코드는 변경하지 않았다. 운영 DB는 제목 영향의 읽기 전용 조회만 수행했다. 실행별 상태와 원본 파일은 재검증 폴더 evidence.md에 기록했다.

## 16:20~16:24 KST 상품명 수정 및 재검증

- BESTBUY TV 프로모션 05 브라우저 DOM 경로에서 이미지 링크를 먼저 선택해 제목이 공란이 되는 문제를 확인했다. step05_promotion_deals.py에서 SKU가 있는 상품명 링크를 우선 선택한다. 기존 링크 대체 경로를 유지했다.
- 저장된 실제 HTML 재실행은 변경 전 0/16, 변경 후 16/16 SKU·순서·제목 일치. test_promotion_recovery.py 21개 통과. 05 실수집을 headless·CSV 설정·격리 출력으로 실행했으며 16개 SKU·순서·제목이 같은 실행의 원본 HTML과 일치했다. 변경 전후 SKU·순서 차이 0개. 출력은 output/bestbuy_restart_20261111_155820/crawler_promo_fixed, 대조표는 promotion_fixed_reconciliation.csv. 운영 적재는 실행하지 않았다.
- 대표 SKU 6673185의 WebKit 자동 수집은 HTTP/2 스트림 오류였다. 별도 지속 프로필에서 프로모션 목록을 먼저 열고 실제 링크를 따라가는 확인은 목록 탐색 대기에서 시간 초과됐다. TV 판매순의 기존 수집은 설정된 복구 시도 한도에서 종료됐다. 상세 수집 복구는 미확인이다.

## 16:26 이후 KST 상세 접속 대조

- 격리 검증 폴더의 run_detail_probe.ps1로 SKU 6673185의 기존 브라우저 GraphQL 상세 검증을 실행했다. 홈 접속은 성공했고 상세 요청은 2회 복구 후 Failed to fetch로 종료됐다. test_detail_browser_recovery.py의 28개 테스트가 통과했다.
- 상품 페이지에서 시작하는 대체 세션도 홈페이지 탐색 오류를 냈다. 임시 예외 시험과 요청이 겹치지 않도록 후속 복구를 중단했다. 실행 로그는 detail_probe_pdp.log다.
- 같은 PC의 Avast에서 사이트 한정 예외 적용 전후를 비교하기로 했다. AvastUI 실행은 제품 정책에 의해 차단됐다. 사용자 수동 조치 뒤 단일 SKU 요청을 실행할 수 있도록 명령을 준비했다.
