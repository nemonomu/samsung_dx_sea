# Amazon TV 실행 및 상세 백업

작업 스케줄러는 `amazon\tv\run_amazon_tv.bat`을 실행한다. BAT는 기존
`amazon_tv_crawl.py`를 실행하며 인수를 그대로 전달한다. 운영 Python이 PATH에
없으면 스케줄러 환경에서 `AMAZON_TV_PYTHON`을 해당 python.exe의 전체 경로로
지정한다.

최초 실행 시 `amazon\tv\.scrapling-venv`에 Scrapling 0.5.1을 설치한다.
설치에 실패해도 기존 수집은 계속된다. 설치와 주 Python 의존성을 점검하려면
`amazon\tv\run_amazon_tv.bat --check-env`를 실행한다. 네트워크, Python 버전,
쓰기 권한 등에 따라 설치가 실패할 수 있다. 기본 백업을 끄려면
`AMAZON_SCRAPLING_BACKUP=0`을 지정한다.

상세 수집에서 일반 오류가 발생하고 기존 브라우저 재시도 2회가 모두 실패한
경우에만 같은 상품을 HTTP로 추가 요청한다. 기존 값은 보존하고 같은 상품임을
확인한 응답에서 일부 상세 필드만 보완한다. 이는 전체 상세·리뷰 복구가 아니다.
명시적인 접근 제한이나 보안 검증은 우회하지 않는다. 초기화, 목록, BSR,
DOM 타임아웃, 복구 불가 화면 등 기존 전용 처리 분기는 이 백업 대상이 아니다.
로그의 `partial:`은 부분 수집이며 전체 상세 수집 성공을 뜻하지 않는다.

실제 Amazon 실패 항목의 백업 인계 및 운영 PC 설치는 아직 검증되지 않았다.
사이트 응답과 네트워크 조건에 따라 백업도 실패할 수 있다.
