"""Replay saved SEA batches and master snapshots without network or database access."""

import argparse
import csv
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


SCOPE = {
    "TV": ("Amazon", "Bestbuy", "Costco", "Walmart"),
    "REF": ("Bestbuy", "Costco", "HomeDepot", "Lowes"),
    "LDY": ("Bestbuy", "Costco", "HomeDepot", "Lowes"),
    "LDY_DRYER": ("Bestbuy", "Costco", "HomeDepot", "Lowes"),
}
FIELDS = {
    "TV": ("sku", "screen_size", "model_year"),
    "REF": ("sku", "ref_capacity", "ref_refrigerator_type"),
    "LDY": ("sku", "ldy_capacity", "ldy_loading_type"),
    "LDY_DRYER": ("sku", "capacity", "loading_type"),
}
DOMAINS = {
    "Amazon": "amazon.com",
    "Bestbuy": "bestbuy.com",
    "Costco": "costco.com",
    "HomeDepot": "homedepot.com",
    "Lowes": "lowes.com",
    "Walmart": "walmart.com",
}
MASTER_TABLES = {"TV": "public.tv_item_mst", "REF": "public.ref_item_mst"}
SOURCE_KINDS = {
    "retail_snapshot", "retail_row_export", "captured_batch_output", "master_snapshot",
    "amazon_diff_log", "amazon_detail_html", "seller_observation",
}
COLUMNS = (
    "category", "retailer", "batch_id", "item", "field", "status", "reason",
    "master_table", "master_id", "old_value", "observed_value", "proposed_value",
    "retail_value", "product_url", "evidence_quote", "batch_source", "batch_kind",
    "master_source", "evidence_source", "observed_at", "retail_row_ids", "source_occurrences",
)
REASONS = {
    "no_saved_batch": "저장된 배치 원본을 찾지 못함",
    "product_option_unverified": "같은 상품·옵션의 독립 원문을 확인하지 못함",
    "source_unavailable": "일부 입력 파일을 찾거나 읽지 못함",
    "batch_observation_unavailable": "상세 사본의 관측값을 해당 운영 배치와 연결하지 못함",
    "master_target_unmapped": "연결된 마스터 테이블 또는 상품 키가 확인되지 않음",
    "master_snapshot_missing": "저장된 마스터 기준본에서 해당 키를 확인하지 못함",
    "master_snapshot_conflict": "마스터 기준본의 동일 키에 복수 행 또는 상충하는 값이 있음",
    "snapshot_field_missing": "저장된 마스터 기준본에 비교할 컬럼이 없음",
    "batch_master_differs": "배치 로그의 당시 마스터값과 제공된 마스터 기준값이 다름",
    "product_excluded": "마스터에서 비제품으로 지정된 상품",
    "manual_year": "수동 관리 모델 연도",
    "unusable_observation": "유효한 제원값을 판독하지 못함",
    "conflicting_observations": "독립 원문 간 값이 다름",
    "saved_copy_missing_identity": "저장본에서 상품 ID와 URL의 연결을 확인하지 못함",
    "batch_redirect": "배치에서 URL 이동이 기록돼 상품·옵션을 확인해야 함",
    "retail_copy_only": "적재 사본만 확보됨. 배치 상세 원문 또는 독립 관측값이 필요",
    "blank_master_field": "같은 상품의 원문으로 마스터 빈값 보완 검토",
    "different_master_field": "같은 상품의 원문과 마스터가 달라 정정 검토",
    "new_master_item": "완전한 마스터 기준본에 해당 상품 키가 없어 신규 등록 검토",
    "same_value": "원문 관측값과 마스터 기준값이 일치",
}
MISSING = {"", "-", "n/a", "na", "none", "null", "no sku", "sorry", "redirect"}
INCHES = re.compile(r'(?<![\d.])(\d{1,3}(?:\.\d+)?)\s*[-–]?\s*(?:inches\b|inch\b|["″])', re.I)
MODEL_YEAR = re.compile(r"(?:19|20)\d{2}")
SPEC_DIFF = re.compile(r"^(sku|screen_size|model_year): mst=(.+?) / (?:page|extracted)=(.+)$")
AMAZON_BATCH = re.compile(r"^batch_id:\s*(a_\d{8}_\d{6})\s*$", re.M)


@dataclass(frozen=True)
class SavedRow:
    data: dict
    source: str
    kind: str


@dataclass(frozen=True)
class Evidence:
    value: str
    quote: str
    source: str
    batch_id: str = ""


def clean(value):
    return " ".join(str(value).split()) if value is not None else ""


def option_value(field, value):
    value = clean(value)
    if value.casefold() in MISSING:
        return ""
    if field == "screen_size":
        match = INCHES.fullmatch(value)
        if not match or not Decimal(10) <= Decimal(match[1]) <= Decimal(150):
            return ""
        return f"{Decimal(match[1]).normalize():f} inches"
    if field == "model_year" and not MODEL_YEAR.fullmatch(value):
        return ""
    return value


def same_value(field, left, right):
    left_key = option_value(field, left)
    right_key = option_value(field, right)
    if not left_key and not right_key:
        return clean(left).casefold() in MISSING and clean(right).casefold() in MISSING
    return left_key.casefold() == right_key.casefold()


def retailer_for_url(url):
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"}:
            return ""
        host = (parsed.hostname or "").lower()
    except ValueError:
        return ""
    return next((retailer for retailer, domain in DOMAINS.items()
                 if host == domain or host.endswith("." + domain)), "")


def url_item(retailer, url):
    if retailer_for_url(url) != retailer:
        return ""
    path = unquote(urlsplit(url).path).rstrip("/")
    if retailer == "Amazon":
        match = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:/|$)", path, re.I)
        return match[1].upper() if match else ""
    patterns = {
        "Bestbuy": r"/([A-Z0-9]{10})(?:/sku/\d+)?$|/(\d+)\.p$",
        "Costco": r"\.product\.(\d+)\.html$|/(\d+)$",
        "HomeDepot": r"/(\d+)$",
        "Lowes": r"/(\d+)$",
        "Walmart": r"/(\d+)$",
    }
    match = re.search(patterns[retailer], path, re.I)
    return next((part.upper() for part in match.groups() if part), "") if match else ""


def keyed_rows(data):
    if isinstance(data, list):
        for entry in data:
            yield from keyed_rows(entry)
    elif isinstance(data, dict):
        if isinstance(data.get("columns"), list) and isinstance(data.get("rows"), list):
            columns = data["columns"]
            for row in data["rows"]:
                if isinstance(row, list) and len(row) == len(columns):
                    yield dict(zip(columns, row))
                elif isinstance(row, dict):
                    yield row
        elif ("item" in data and "product_url" in data
              or "account_name" in data and ("item" in data or "sku" in data)):
            yield data
        else:
            for key in ("rows", "sample", "data", "original", "matches", "observations"):
                yield from keyed_rows(data.get(key))


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        if path.suffix.lower() == ".csv":
            yield from csv.DictReader(handle)
        else:
            yield from keyed_rows(json.load(handle))


class AmazonProductTitle(HTMLParser):
    def __init__(self):
        super().__init__()
        self.canonical = ""
        self.asins = set()
        self.title = []
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and attrs.get("rel") == "canonical":
            self.canonical = attrs.get("href", "")
        if tag == "input" and attrs.get("id") == "ASIN" and attrs.get("value"):
            self.asins.add(attrs["value"].upper())
        if tag == "span" and attrs.get("id") == "productTitle":
            self.in_title = True

    def handle_endtag(self, tag):
        if tag == "span":
            self.in_title = False

    def handle_data(self, text):
        if self.in_title:
            self.title.append(text)


def amazon_screen(path):
    page = AmazonProductTitle()
    page.feed(path.read_text(encoding="utf-8-sig", errors="replace"))
    item = url_item("Amazon", page.canonical)
    title = clean("".join(page.title))
    sizes = {option_value("screen_size", match[0]) for match in INCHES.finditer(title)}
    sizes.discard("")
    if item == path.stem.upper() and page.asins == {item} and len(sizes) == 1:
        return item, Evidence(sizes.pop(), title, str(path))
    return None


def amazon_differences(path):
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    batch = AMAZON_BATCH.search(text)
    if not batch or "Amazon TV Integrated Crawler (Production)" not in text:
        raise ValueError("Amazon production batch ID/header missing")
    in_summary = False
    for index, line in enumerate(text.splitlines(), 1):
        if line.startswith("[SPEC DIFF]"):
            in_summary = True
        elif in_summary and line.startswith("  item="):
            item, *fields = line.strip().split(" | ")
            for field in fields:
                match = SPEC_DIFF.fullmatch(field)
                if match:
                    yield batch[1], item[5:], match[1], match[2].strip("'"), match[3].strip("'"), f"{path}:{index}"
        elif in_summary and not line.startswith("="):
            in_summary = False


def joined_sources(paths):
    return " | ".join(sorted(set(paths)))


def read_inputs(manifest_path):
    data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    batches = defaultdict(list)
    snapshots = defaultdict(list)
    evidence = defaultdict(list)
    differences = defaultdict(list)
    missing = defaultdict(list)
    complete = set()
    amazon_diff_items = set()
    targets = {("TV", retailer): (MASTER_TABLES["TV"], "item") for retailer in SCOPE["TV"]}
    targets["REF", "Lowes"] = MASTER_TABLES["REF"], "sku"
    for target in data.get("master_targets", []):
        category, retailer = target["category"], target["retailer"]
        if retailer not in SCOPE[category] or target["key"] not in {"item", "sku"}:
            raise ValueError(f"Unsupported master target: {target}")
        targets[category, retailer] = target["table"], target["key"]

    sources = sorted(data["sources"], key=lambda source: source["kind"] != "amazon_diff_log")
    for source in sources:
        category = source["category"]
        retailers = (source["retailer"],) if source.get("retailer") else SCOPE[category]
        kind = source["kind"]
        if kind not in SOURCE_KINDS:
            raise ValueError(f"Unsupported source kind: {kind}")
        if kind.startswith("amazon_") and (category, retailers) != ("TV", ("Amazon",)):
            raise ValueError(f"Amazon sources require TV/Amazon scope: {source}")
        for retailer in retailers:
            if retailer not in SCOPE[category]:
                raise ValueError(f"Unsupported SEA scope: {category}/{retailer}")
        path = manifest_path.parent / source["path"]
        paths = [path] if path.is_file() else sorted(path.parent.glob(path.name))
        files = [entry.resolve() for entry in paths if entry.is_file()]
        if not files:
            for retailer in retailers:
                missing[category, retailer].append(f"{path} (missing)")
            continue

        for filename in files:
            try:
                if kind == "amazon_diff_log":
                    for batch, item, field, old, new, location in amazon_differences(filename):
                        differences[category, "Amazon", batch, item, field].append((old, new, location))
                        if field == "screen_size":
                            amazon_diff_items.add(item)
                    continue
                if kind == "amazon_detail_html":
                    if filename.stem.upper() not in amazon_diff_items:
                        continue
                    observation = amazon_screen(filename)
                    if observation:
                        item, reading = observation
                        evidence[category, "Amazon", item, "screen_size"].append(reading)
                    continue

                file_rows = list(read_rows(filename))
                for row in file_rows:
                    item = clean(row.get("item")).upper()
                    url = clean(row.get("product_url"))
                    retailer = clean(row.get("account_name")) or source.get("retailer") or retailer_for_url(url)
                    if retailer not in retailers or clean(row.get("country")).upper() not in ("", "SEA", "US"):
                        continue
                    record = SavedRow(row, str(filename), kind)
                    if kind == "master_snapshot":
                        target = targets.get((category, retailer))
                        if not target:
                            continue
                        key = clean(row.get(target[1])).upper()
                        if key:
                            copies = snapshots[category, retailer, key]
                            if not any(copy.data == row for copy in copies):
                                copies.append(record)
                    elif kind == "seller_observation":
                        observed_url = clean(row.get("observed_url"))
                        quote = clean(row.get("source_quote"))
                        if (item and quote and row.get("option_match") is True
                                and url_item(retailer, url) == item == url_item(retailer, observed_url)):
                            for field in FIELDS[category]:
                                if option_value(field, row.get(field)):
                                    evidence[category, retailer, item, field].append(Evidence(
                                        clean(row[field]), quote, str(filename), clean(row.get("batch_id"))))
                    elif kind in {"retail_snapshot", "retail_row_export", "captured_batch_output"}:
                        batch = clean(row.get("batch_id")) or source.get("batch_id", "")
                        if "batches" in source and batch not in source["batches"]:
                            continue
                        if item or url:
                            batches[category, retailer, batch, item or url].append(record)
            except (ValueError, OSError, csv.Error) as exc:
                for retailer in retailers:
                    missing[category, retailer].append(f"{filename} ({type(exc).__name__}: {exc})")
            else:
                if (kind == "master_snapshot" and source.get("complete") is True
                        and len(retailers) == 1 and path.is_file()):
                    retailer = retailers[0]
                    target = targets.get((category, retailer))
                    if target and any(row.get("account_name") == retailer and row.get(target[1])
                                      for row in file_rows):
                        complete.add((category, retailer))
                    else:
                        missing[category, retailer].append(f"{filename} (master completeness unverified)")

    return batches, snapshots, evidence, differences, missing, complete, targets


def result(row, status, reason, **values):
    return {**row, **values, "status": status, "reason": f"{reason} | {REASONS[reason]}"}


def inspect_field(meta, field, records, matching, readings, diffs, full_snapshot):
    old = clean(matching[0].data.get(field)) if matching else ""
    observed = joined_sources(r.value for r in readings) or joined_sources(new for _, new, _ in diffs)
    latest = readings[0] if readings else None
    master_source = joined_sources(m.source for m in matching)
    locations = joined_sources([r.source for r in readings] + [location for _, _, location in diffs])
    row = {**meta, "field": field, "old_value": old if matching else joined_sources(v for v, _, _ in diffs),
           "observed_value": observed, "master_source": master_source,
           "evidence_source": locations, "evidence_quote": joined_sources(r.quote for r in readings),
           "retail_value": joined_sources(clean(r.data.get(field)) for r in records if clean(r.data.get(field)))}
    if len(matching) > 1:
        return result(row, "보류", "master_snapshot_conflict")
    if matching:
        row["master_id"] = clean(matching[0].data.get("id"))
        if clean(matching[0].data.get("is_product")).lower() in {"false", "f", "0"}:
            return result(row, "보류", "product_excluded")
    if not latest:
        return result(row, "보류", "product_option_unverified" if diffs else "retail_copy_only")
    if any(not same_value(field, latest.value, reading.value) for reading in readings[1:]):
        return result(row, "보류", "conflicting_observations")
    if not any(batch == meta["batch_id"] and batch for batch in (r.batch_id for r in readings)):
        if not diffs or any(not same_value(field, latest.value, new) for _, new, _ in diffs):
            return result(row, "보류", "batch_observation_unavailable")
    if matching and field not in matching[0].data:
        return result(row, "보류", "snapshot_field_missing")
    if matching and any(not same_value(field, old, value) for value, _, _ in diffs):
        return result(row, "보류", "batch_master_differs")
    if not matching and not full_snapshot:
        return result(row, "보류", "master_snapshot_missing")
    proposed = option_value(field, latest.value)
    if not proposed:
        return result(row, "보류", "unusable_observation")
    if matching and same_value(field, old, proposed):
        return result(row, "일치", "same_value")
    if field == "model_year" and meta["retailer"] in ("Bestbuy", "Walmart"):
        return result(row, "보류", "manual_year")
    reason = "new_master_item" if not matching else "different_master_field"
    if matching and old.casefold() in MISSING:
        reason = "blank_master_field"
    return result(row, "변경 후보", reason, proposed_value=proposed)


def replay(manifest_path):
    batches, snapshots, evidence, differences, missing, complete, targets = read_inputs(manifest_path)
    scope_batches = {(category, retailer) for category, retailer, *_ in batches}
    for category, retailers in SCOPE.items():
        for retailer in retailers:
            if (category, retailer) not in scope_batches:
                yield result({"category": category, "retailer": retailer,
                              "batch_source": joined_sources(missing[category, retailer])},
                             "보류", "no_saved_batch")
            elif missing[category, retailer]:
                yield result({"category": category, "retailer": retailer,
                              "batch_source": joined_sources(missing[category, retailer])},
                             "보류", "source_unavailable")

    for (category, retailer, batch, item), records in sorted(batches.items()):
        urls = {clean(r.data.get("product_url")) for r in records if clean(r.data.get("product_url"))}
        ids = {url_item(retailer, url) for url in urls}
        target = targets.get((category, retailer))
        meta = {"category": category, "retailer": retailer, "batch_id": batch, "item": item,
                "product_url": min(urls, default=""), "source_occurrences": len(records),
                "batch_source": joined_sources(r.source for r in records),
                "batch_kind": joined_sources(r.kind for r in records),
                "observed_at": joined_sources(
                    clean(r.data.get("crawl_datetime") or r.data.get("crawl_strdatetime"))
                    for r in records if r.data.get("crawl_datetime") or r.data.get("crawl_strdatetime")),
                "retail_row_ids": joined_sources(clean(r.data.get("id")) for r in records if r.data.get("id")),
                "master_table": target[0] if target else ""}
        if ids != {item}:
            yield result(meta, "보류", "saved_copy_missing_identity")
            continue
        if any(clean(r.data.get("is_redirect", r.data.get("redirect"))).lower()
               in {"true", "t", "1"} for r in records):
            yield result(meta, "보류", "batch_redirect")
            continue
        if not target:
            yield result(meta, "보류", "master_target_unmapped")
            continue
        fields = [field for field in FIELDS[category]
                  if (category, retailer, item, field) in evidence
                  or (category, retailer, batch, item, field) in differences]
        if not fields:
            yield result(meta, "보류", "retail_copy_only")
            continue
        key = item
        if target[1] == "sku":
            models = {clean(record.data.get(target[1])).upper() for record in records}
            models.difference_update({value.upper() for value in MISSING})
            key = next(iter(models)) if len(models) == 1 else ""
            if not key:
                yield result(meta, "보류", "master_target_unmapped")
                continue
        matching = snapshots[category, retailer, key]
        for field in fields:
            readings = [r for r in evidence[category, retailer, item, field]
                        if not r.batch_id or r.batch_id == batch]
            yield inspect_field(meta, field, records, matching, readings,
                                differences[category, retailer, batch, item, field],
                                (category, retailer) in complete)


def spreadsheet_text(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    csv.field_size_limit(16 * 1024 * 1024)
    rows = list(replay(args.manifest))
    with args.output.open("x", encoding="utf-8-sig", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows({key: spreadsheet_text(value) for key, value in row.items()} for row in rows)
    print(f"{len(rows)} rows across {sum(map(len, SCOPE.values()))} SEA scopes: {args.output}")


if __name__ == "__main__":
    main()
