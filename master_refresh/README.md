# SEA 상품 마스터 변경 후보 재생

저장된 배치·판매자 응답·마스터 사본을 읽어 변경 후보와 보류 사유를 CSV로 만든다. 실행 중 사용하는 입력과 출력은 로컬 파일이다. 운영 프로그램과 별도로 실행한다.

```cmd
python -B master_refresh\replay.py --manifest "C:\path\입력_목록.json" --output "C:\path\변경_후보와_보류.csv"
```

출력 경로는 새 CSV 파일이어야 한다. Excel에서 한글을 바로 읽을 수 있도록 UTF-8 BOM으로 저장한다.

| 제품군 | 판매처 | 대상 필드 |
|---|---|---|
| TV | Amazon, Best Buy, Costco, Walmart | `sku`, `screen_size`, `model_year` |
| 냉장고 | Best Buy, Costco, Home Depot, Lowe’s | `sku`, `ref_capacity`, `ref_refrigerator_type` |
| 세탁기 | Best Buy, Costco, Home Depot, Lowe’s | `sku`, `ldy_capacity`, `ldy_loading_type` |
| 건조기 | Best Buy, Costco, Home Depot, Lowe’s | `sku`, `capacity`, `loading_type` |

## 입력

입력 목록 JSON의 `sources`에 저장 파일을 등록한다. `path`는 절대 경로 또는 목록 파일 기준 상대 경로이고, 같은 폴더의 파일은 `*.json`처럼 지정할 수 있다. `category`는 `TV`, `REF`, `LDY`, `LDY_DRYER` 중 하나다. 판매처가 생략된 입력은 행의 `account_name` 또는 판매자 URL로 식별한다. 배치가 파일에 기록됐으면 해당 ID를 사용하고, 파일 전체가 한 배치인 경우 목록에서 `batch_id`를 보완할 수 있다. `batches` 배열로 읽을 배치를 지정할 수 있다.

| `kind` | 입력과 용도 |
|---|---|
| `retail_snapshot`, `retail_row_export`, `captured_batch_output` | 배치 CSV, JSON 행 또는 `columns` + `rows`. 배치와 상품 식별에 쓴다. |
| `master_snapshot` | 마스터 CSV 또는 JSON 사본. 한 판매처의 완전한 단일 파일임을 확인한 경우에만 `complete: true`를 지정한다. |
| `amazon_diff_log`, `amazon_detail_html` | Amazon TV 운영 로그 `SPEC DIFF`와 저장된 상세 HTML. 상세는 상품 제목, canonical ASIN, 본문 ASIN을 확인한다. |
| `seller_observation` | 판매자 상세 원본에서 분리해 저장한 필드 관측 JSON. 아래 항목을 사용한다. |

`seller_observation`의 각 행에 `item`, 원래 `product_url`, 관측한 `observed_url`, 같은 옵션이 입증된 경우 `option_match: true`, `batch_id`, 실제 확인한 제원 필드와 판매자 원문 `source_quote`를 함께 넣는다. 배치 ID는 관측의 실제 배치를 기록한다. 기존 적재값을 이 형식에 옮기면 원문을 잃으므로 적재 자료는 위의 배치 입력으로만 연결한다.

기본 마스터 키는 SEA TV의 `account_name + item`과 Lowe’s 냉장고의 `account_name + sku`다. 다른 조합에 마스터 사본을 연결하려면 목록의 `master_targets`에 `category`, `retailer`, `table`, `key`를 지정한다. `key`는 검증한 `item` 또는 `sku`를 쓴다. 대상 연결이나 마스터 사본이 없으면 해당 상품을 보류로 남긴다.

## 결과 해석

- **변경 후보**는 같은 상품과 옵션의 원문, 해당 배치의 관측, 마스터 사본을 대조한 결과다. Amazon TV의 별도 상세 사본은 같은 운영 배치 로그의 추출값을 독립적으로 확인할 때 사용한다. 실제 반영 전에 현재 마스터 값을 확인해야 한다.
- **보류**에는 마스터 미연결, 기준 행 부재, 원문 부재, 상품·옵션 미확인, 수동 관리 필드 등 원인이 적힌다. 부분 마스터 사본에서 빠진 상품은 신규 상품으로 분류하지 않는다.
- **일치**는 실제 비교값이 일치한 경우다. 배치 사본에 제원이 채워져 있어도 독립 원문이 없다면 보류한다. `source_occurrences`는 해당 배치·상품을 담은 입력 행 수다. 배치 ID가 없는 발췌본은 수집 날짜와 파일 경로를 남긴다.
