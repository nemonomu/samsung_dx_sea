import ast
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bestbuy.column_evidence import capture_binding, capture_titles, publish_titles
from bestbuy.step00_dryer import text


SKU = "4057761"
BATCH = "b_20261130_010203"
DAY = "2026-11-30"
ROW = {"sku_id": SKU, "item": "BB-PUBLIC-A75", "product_url": f"https://www.bestbuy.com/site/-/{SKU}.p?skuId={SKU}",
       "batch_id": BATCH, "crawl_datetime": f"{DAY} 01:21:04"}
PRODUCT = {"skuId": SKU, "bsin": ROW["item"], "name": {"short": "Example 7-cu ft Dryer &amp; Stand"}}


class ColumnEvidenceTests(unittest.TestCase):
    def test_batch_and_original_apollo_bytes_bound_in_regular_route(self):
        with tempfile.TemporaryDirectory() as scratch, patch.dict(os.environ, DX_COLUMN_EVIDENCE_DIR=scratch):
            source = Path(scratch) / "apollo.json"
            body = [{"events": [{"productBySkuId": PRODUCT}]}]
            source.write_text(json.dumps(body), encoding="utf-8")
            meta = {"success": True, "column_source": capture_binding(source, BATCH, f"{DAY}T01:03:05")}
            code = Path(__file__).resolve().parents[1] / "bestbuy/step08_detail_enrichment.py"
            function = next(node for node in ast.parse(code.read_text(encoding="utf-8")).body
                            if isinstance(node, ast.FunctionDef) and node.name == "detail_title_observation")
            ns = {"detail_paths": lambda sku: {"apollo": source, "meta": None},
                  "read_json": lambda path: meta, "event_data": lambda event: event,
                  "products_from_detail": lambda sku: [PRODUCT],
                  "first_path": lambda products, path: products[-1][path[0]][path[1]],
                  "json": json, "hashlib": hashlib, "capture_titles": capture_titles}
            exec(compile(ast.Module(body=[function], type_ignores=[]), str(code), "exec"), ns)
            observe = ns["detail_title_observation"]
            self.assertIsNone(observe({**ROW, "batch_id": "b_20261130_010204"}))
            for category in ("TV", "REF", "LDY"):
                publish_titles(category, [ROW], [observe(ROW)])
                output = Path(scratch) / f"SEA/{category}/bestbuy/{DAY}/{BATCH}.json"
                data = json.loads(output.read_bytes())
                self.assertEqual(data["observations"][0]["value"], PRODUCT["name"]["short"])
            source.write_text(json.dumps(body) + "\n", encoding="utf-8")
            self.assertIsNone(observe(ROW))

    def test_dryer_capture_rejects_conflicting_identity_and_titles(self):
        at = datetime.now().astimezone().isoformat()
        self.assertIsNone(capture_titles([PRODUCT], {**ROW, "item": "wrong"}, SKU, at, text))
        self.assertIsNone(capture_titles([PRODUCT], {**ROW, "product_url": ROW["product_url"] + "8"}, SKU, at, text))
        self.assertIsNone(capture_titles([PRODUCT, {**PRODUCT, "name": {"short": "Conflicting"}}], ROW, SKU, at, text))
        observation = capture_titles([PRODUCT], ROW, SKU, at, text)
        self.assertEqual(observation["value"], "Example 7-cu ft Dryer & Stand")
        self.assertIn("&amp;", observation["quote"])
        with tempfile.TemporaryDirectory() as scratch, patch.dict(os.environ, DX_COLUMN_EVIDENCE_DIR=scratch):
            output = Path(scratch) / f"SEA/LDY_DRYER/bestbuy/{DAY}/{BATCH}.json"
            publish_titles("DRYER", [ROW], [observation])
            doc = json.loads(output.read_bytes())
            self.assertEqual(doc["product"], "LDY_DRYER")
            self.assertEqual(doc["observations"], [observation])
            publish_titles("DRYER", [ROW], [None])
            self.assertEqual(json.loads(output.read_bytes())["observations"], [observation])
            self.assertTrue(output.with_suffix(".invalid").is_file())
