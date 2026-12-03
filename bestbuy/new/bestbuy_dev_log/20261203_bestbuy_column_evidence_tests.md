# 2026-12-03 Best Buy TV·REF·LDY·DRYER 변경감시 원문 연결

- 작업 시각은 15:55–16:00 KST. SEA 기준 Git의 bestbuy/new에서 구현하고 임시 디렉터리에서 합성 응답을 재생했다.
- TV·REF·LDY는 bby3_lowes2.bat → bestbuy/new/_bby_daily_task.bat → run_bestbuy_fullrun.bat → bestbuy_orchestrator → step08 상세 및 최종 출력 → step14 배치 적재 경로다. 실제 BAT는 각 실행의 날짜별 고유 run root와 b_YYYYMMDD_HHMMSS 배치를 설정한다. 상세 진입점은 단건·묶음 성공 Apollo 원본의 SHA-256과 종료 시각을 해당 배치에 결합한다. 최종 행의 SKU·BSIN·URL을 같은 원문에 대조한다.
- DRYER는 bby_dryer_daily_task.bat → step17_dryer의 browser_graphql → dryer_manifest.json의 batch_id → 캐시와 최종 CSV → 기존 dryer 적재 경로다. 재개 시 원래 매니페스트의 배치와 수집 조건을 유지하고 새로 승인한 응답만 배치 바인딩을 기록한다. 최종화 준비가 확인되면 그 배치의 검증된 캡처만 처리한다.
- DX_COLUMN_EVIDENCE_DIR를 지정하면 SEA/<제품군>/bestbuy/<data_date>/<batch_id>.json에 retailer_sku_name의 name.short 원문 인용과 관측 시각을 원자 저장한다. 서로 다른 제목, 식별 불일치, 배치 불일치, 변경된 Apollo 바이트, 배치 소속이 없는 예전 캐시, 상세 실패 시 대체 행은 원문 관측으로 사용하지 않는다. 제조사 모델 번호와 가격 등은 이번 관측 대상에 포함하지 않았다.
- 파일은 column_evidence.py, step08_detail_enrichment.py, step17_dryer.py, tests/test_column_evidence.py를 변경했다. py_compile과 git diff --check를 통과했다.
- py -3.11 -X utf8 -m unittest discover -s tests -p test_column_evidence.py에서 신규 테스트 2개를 통과했다. TV·REF·LDY 임시 배치 파일과 DRYER 임시 배치 파일을 검증했다. 기존 test_dryer.py는 설치된 ZenRows 의존성이 없어 일반 진입점 로딩에서 실패했다. ZenRows 생성 시 예외를 내는 오프라인 대역을 주입하여 같은 테스트 파일 95개를 모두 통과했다. 라이브 요청, HTTP 상태 실측, 운영 DB/S3/예약/외부 알림은 실행하지 않았다.
