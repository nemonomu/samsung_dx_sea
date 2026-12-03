"""Keep positive exact-product TV rating observations with confirmed writes."""

from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit


def product_id(url, host, pattern):
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.netloc not in (host, "www." + host):
        return None
    match = re.search(pattern, parsed.path)
    return match.group(1) if match else None


def rating_observation(item, url, rating, quote):
    return {"field": "star_rating", "item": item, "product_url": url,
            "value": rating, "quote": quote, "stage": "captured_field", "comparison": "presence",
            "observed_at": datetime.now(timezone.utc).isoformat()}


def walmart_observation(product, url, final_url):
    item = str(product.get("usItemId") or "")
    pattern = r"/ip/(?:[^/]+/)?([0-9]+)(?:/|$)"
    if (not item or product_id(url, "walmart.com", pattern) != item
            or product_id(final_url, "walmart.com", pattern) != item):
        return None
    rating = product.get("averageRating")
    count = product.get("numberOfReviews")
    if (type(rating) not in (int, float) or not 0 < rating <= 5
            or type(count) is not int or count <= 0):
        return None
    quote = json.dumps({"averageRating": rating, "numberOfReviews": count})
    return rating_observation(item, url, str(rating), quote)


def amazon_observation(tree, item, url, final_url):
    pattern = r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:/|$)"
    if (tree is None or not item or product_id(url, "amazon.com", pattern) != item
            or product_id(final_url, "amazon.com", pattern) != item):
        return None
    asin = set(tree.xpath('//input[@id="ASIN"]/@value'))
    if asin != {item}:
        return None
    labels = {label.strip() for label in tree.xpath('//*[@id="acrPopover"]/@title')}
    if len(labels) != 1:
        return None
    (label,) = labels
    match = re.fullmatch(r"([0-5](?:\.[0-9])?) out of 5 stars", label)
    if match and 0 < float(match[1]) <= 5:
        return rating_observation(item, url, match[1], label)
    return None


class TVRatingEvidence:
    def __init__(self):
        self.rows = defaultdict(dict)

    def record(self, row, saved_timestamp):
        observation = row.get("_column_rating_observation")
        if not observation or any(row.get(key) != observation[key] for key in ("item", "product_url")):
            return
        try:
            day = datetime.fromisoformat(saved_timestamp).date().isoformat()
        except (TypeError, ValueError):
            return
        self.rows[day][(observation["item"], observation["product_url"])] = observation

    def publish(self, retailer, batch_id):
        root = os.getenv("DX_COLUMN_EVIDENCE_DIR")
        if not root or not isinstance(batch_id, str) or not re.fullmatch(r"[aw]_[0-9]{8}_[0-9]{6}", batch_id):
            return
        for day, rows in self.rows.items():
            folder = Path(root) / "SEA" / "TV" / retailer.lower() / day
            destination = folder / f"{batch_id}.json"
            document = {"country": "SEA", "product": "TV", "retailer": retailer,
                        "data_date": day, "batch_id": batch_id}
            temporary = None
            try:
                folder.mkdir(parents=True, exist_ok=True)
                with NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as stream:
                    temporary = Path(stream.name)
                    json.dump(dict(document, observations=list(rows.values())), stream, ensure_ascii=False)
                try:
                    os.link(temporary, destination)
                except FileExistsError:
                    if temporary.read_bytes() != destination.read_bytes():
                        destination.with_suffix(".invalid").touch(exist_ok=True)
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
                print(f"[{retailer}] Column evidence unavailable for {batch_id}: {type(error).__name__}")
            finally:
                if temporary:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass
