"""Batch-bound Lowes source observations consumed by DX change monitoring."""

from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit


def capture_model(payload, item, product_url, listing_model=None):
    """Keep the observed source model, only for the exact product URL and item."""
    item = str(item)
    if not isinstance(product_url, str) or not item.isdecimal() or not isinstance(payload, dict):
        return None
    try:
        url = urlsplit(product_url)
    except ValueError:
        return None
    if (url.scheme != "https" or url.netloc not in {"www.lowes.com", "lowes.com"}
            or not url.path.startswith("/pd/") or url.path.rstrip("/").split("/")[-1] != item
            or url.query or url.fragment):
        return None
    entries = payload.get("productDetails")
    entry = entries.get(item) if isinstance(entries, dict) else None
    product = entry.get("product") if isinstance(entry, dict) else None
    if not isinstance(product, dict):
        return None
    value = product.get("modelId")
    if (product.get("omniItemId") is not None and str(product["omniItemId"]) != item
            or not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._/#()+-]{0,99}", value)
            or (listing_model and listing_model != value) or value != " ".join(value.split())):
        return None
    return {
        "field": "sku",
        "item": item,
        "product_url": product_url,
        "value": value,
        "quote": json.dumps({"modelId": value}, ensure_ascii=False),
        "stage": "captured_field",
        "observed_at": datetime.now(timezone.utc).isoformat(),
    }


def publish_models(product, finalized_rows, observations):
    root = os.getenv("DX_COLUMN_EVIDENCE_DIR")
    if not root or product not in {"REF", "LDY", "DRYER"}:
        return
    product = "LDY_DRYER" if product == "DRYER" else product
    by_batch = defaultdict(list)
    for row, observation in zip(finalized_rows, observations, strict=True):
        batch = row.get("batch_id")
        stamp = row.get("crawl_strdatetime") or row.get("crawl_datetime")
        if not isinstance(batch, str) or not re.fullmatch(r"l_[0-9]{6}_[0-9]{6}", batch):
            continue
        try:
            day = datetime.fromisoformat(stamp).date().isoformat()
        except (TypeError, ValueError):
            continue
        records = by_batch[day, batch]
        if isinstance(observation, dict) and all(row.get(key) == observation.get(key) for key in ("item", "product_url")):
            records.append(observation)
    for (day, batch), records in by_batch.items():
        folder = Path(root) / "SEA" / product / "lowes" / day
        destination = folder / f"{batch}.json"
        document = {"country": "SEA", "product": product, "retailer": "Lowes",
                    "data_date": day, "batch_id": batch, "observations": records}
        temporary = None
        try:
            if not records and not destination.exists():
                continue
            folder.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(document, stream, ensure_ascii=False)
            try:
                os.link(temporary, destination)
            except FileExistsError:
                if temporary.read_bytes() != destination.read_bytes():
                    destination.with_suffix(".invalid").touch(exist_ok=True)
        except OSError as error:
            print(f"[Lowes] Column evidence unavailable for {product} {batch}: {type(error).__name__}")
        finally:
            if temporary:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
