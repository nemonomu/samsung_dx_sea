"""Export an exact-product Best Buy title to DX column monitoring."""

from collections import defaultdict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urlsplit


def capture_binding(path, batch_id, finished_at):
    if not os.getenv("DX_COLUMN_EVIDENCE_DIR"):
        return {}
    try:
        observed_at = datetime.fromisoformat(finished_at).astimezone().isoformat()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except (OSError, TypeError, ValueError):
        return {}
    return {"batch_id": batch_id, "sha256": digest, "observed_at": observed_at}


def capture_titles(products, row, sku_id, observed_at, normalize):
    item = row.get("item")
    url = row.get("product_url")
    if not isinstance(item, str) or not item or not isinstance(url, str) or not str(sku_id).isdigit():
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.netloc != "www.bestbuy.com" or parsed.fragment:
        return None
    query_skus = parse_qs(parsed.query).get("skuId", [])
    path_skus = re.findall(r"/sku/([0-9]+)(?=/|$)|/([0-9]+)\.p$", parsed.path)
    url_skus = {*query_skus, *(value for pair in path_skus for value in pair if value)}
    if url_skus and url_skus != {str(sku_id)}:
        return None
    values = set()
    for product in products:
        if str(product.get("skuId") or "") != str(sku_id) or product.get("bsin") != item:
            continue
        if not url_skus:
            source_url = product.get("url")
            if not isinstance(source_url, dict):
                continue
            public_paths = {address.split("?", 1)[0].removeprefix("https://www.bestbuy.com").rstrip("/")
                            for address in (source_url.get("pdp"), source_url.get("skuSpecificUrl"))
                            if isinstance(address, str)}
            if parsed.path.rstrip("/") not in public_paths:
                continue
        names = product.get("name")
        title = names.get("short") if isinstance(names, dict) else None
        if isinstance(title, str) and title.strip() and len(title) <= 400:
            values.add(title)
    if len(values) != 1:
        return None
    (title,) = values
    value = normalize(title)
    if not value.strip():
        return None
    return {"item": item, "product_url": url, "field": "retailer_sku_name",
            "value": value, "quote": json.dumps({"name": {"short": title}}, ensure_ascii=False),
            "observed_at": observed_at, "stage": "captured_field"}


def publish_titles(category, rows, observations):
    root = os.getenv("DX_COLUMN_EVIDENCE_DIR")
    if not root or category not in {"TV", "REF", "LDY", "DRYER"}:
        return
    category = "LDY_DRYER" if category == "DRYER" else category
    groups = defaultdict(list)
    for row, observation in zip(rows, observations, strict=True):
        batch = row.get("batch_id")
        if not isinstance(batch, str) or not re.fullmatch(r"b_[0-9]{8}_[0-9]{6}", batch):
            continue
        try:
            day = datetime.fromisoformat(row.get("crawl_datetime")).date().isoformat()
        except (TypeError, ValueError):
            continue
        records = groups[day, batch]
        if observation:
            records.append(observation)
    for (day, batch), records in groups.items():
        folder = Path(root) / "SEA" / category / "bestbuy" / day
        destination = folder / f"{batch}.json"
        doc = {"country": "SEA", "product": category, "retailer": "Bestbuy",
               "data_date": day, "batch_id": batch, "observations": records}
        temporary = None
        try:
            if not records and not destination.exists():
                continue
            folder.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(doc, stream, ensure_ascii=False)
            try:
                os.link(temporary, destination)
            except FileExistsError:
                if temporary.read_bytes() != destination.read_bytes():
                    destination.with_suffix(".invalid").touch(exist_ok=True)
        except OSError as error:
            print(f"[Bestbuy] Column evidence unavailable for {category} {batch}: {type(error).__name__}")
        finally:
            if temporary:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
