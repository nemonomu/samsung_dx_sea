import csv
import json
import logging
import os
import unittest
from unittest.mock import patch

from lowes import step09_finalize
from lowes.lowes_dryer import run_collection
from lowes.test_dryer import FakeAPI, operations, scratch, settings
from lowes.test_step08_fulfillment import parser_functions


BATCH = "l_261014_100000"
DAY = "2026-10-14"
ITEM = "5014905209"
URL = f"https://www.lowes.com/pd/appliance/{ITEM}"


class ColumnEvidenceTests(unittest.TestCase):
    def test_ref_and_ldy_finalize_the_selected_xhr_with_the_csv_batch(self):
        for product in ("REF", "LDY"):
            with self.subTest(product=product), scratch() as root:
                paths = {"DETAIL_CSV": root / "detail.csv", "OUT_CSV": root / "final.csv",
                         "MANIFEST_PATH": root / "manifest.json", "PRODUCT_TYPE": product}
                parse = parser_functions(product)["build_row"]
                source = {"item": ITEM, "product_url": URL, "crawl_strdatetime": f"{DAY} 10:00:00"}
                detail = {"productDetails": {ITEM: {"product": {"modelId": "XYZ-900", "omniItemId": ITEM}}}}
                with patch.dict(os.environ, DX_COLUMN_EVIDENCE_DIR=str(root / "evidence"), LOWES_BATCH_ID=BATCH):
                    valid = parse(source, ITEM, {"productdetail": {"status": 200, "body": json.dumps(detail)}})
                    invalid = parse({**source, "product_url": URL + "?option=unknown"}, ITEM,
                                    {"productdetail": {"status": 200, "body": json.dumps(detail)}})
                    self.assertNotIn("_column_model_observation", invalid)
                    with paths["DETAIL_CSV"].open("w", encoding="utf-8", newline="") as stream:
                        writer = csv.DictWriter(stream, fieldnames=valid.keys())
                        writer.writeheader()
                        writer.writerows((valid, invalid))
                    with patch.multiple(step09_finalize, **paths):
                        step09_finalize.main()
                    archive = root / f"evidence/SEA/{product}/lowes/{DAY}/{BATCH}.json"
                    document = json.loads(archive.read_bytes())
                    self.assertEqual(document["batch_id"], BATCH)
                    self.assertEqual(len(document["observations"]), 1)
                    with paths["OUT_CSV"].open(encoding="utf-8-sig", newline="") as stream:
                        final = next(csv.DictReader(stream))
                    captured = document["observations"][0]
                    for key in ("item", "product_url"):
                        self.assertEqual(captured[key], final[key])
                    self.assertEqual((captured["field"], captured["value"], final["sku"]), ("sku", "XYZ-900", "XYZ-900"))

    def test_dryer_publishes_only_selected_successful_detail_rows(self):
        with scratch() as root, patch.dict(os.environ, DX_COLUMN_EVIDENCE_DIR=str(root / "evidence")):
            api = FakeAPI()
            api.detail_failures.add("1001")
            rows, _ = run_collection(api,
                                     settings(main_limit=3, bsr_limit=1),
                                     logging.getLogger(__name__), root, BATCH,
                                     f"{DAY} 10:00:00", operations(3))
            with (root / f"evidence/SEA/LDY_DRYER/lowes/{DAY}/{BATCH}.json").open(encoding="utf-8") as stream:
                document = json.load(stream)
            self.assertEqual(document["product"], "LDY_DRYER")
            self.assertTrue(document["observations"])
            expected = {row["item"]: row["sku"] for row in rows if row["item"] != "1001"}
            self.assertEqual({obs["item"]: obs["value"] for obs in document["observations"]}, expected)
