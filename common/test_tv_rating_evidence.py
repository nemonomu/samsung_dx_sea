import ast
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lxml import html

from common.tv_rating_evidence import TVRatingEvidence, amazon_observation, walmart_observation


class TVRatingEvidenceTests(unittest.TestCase):
    def test_walmart_retains_positive_source_only_for_the_exact_item(self):
        url = "https://www.walmart.com/ip/tv/887711"
        product = {"usItemId": "887711", "averageRating": 4.8, "numberOfReviews": 11}
        valid = walmart_observation(product, url, url)
        self.assertEqual((valid["comparison"], valid["value"]), ("presence", "4.8"))
        self.assertIsNone(walmart_observation(product, url, url.replace("887711", "887722")))
        self.assertIsNone(walmart_observation({**product, "numberOfReviews": 0}, url, url))
        with TemporaryDirectory() as root, patch.dict(os.environ, DX_COLUMN_EVIDENCE_DIR=root):
            evidence = TVRatingEvidence()
            evidence.record({"item": valid["item"], "product_url": url, "_column_rating_observation": valid},
                            "2026-12-01 01:52:28")
            evidence.publish("Walmart", "w_20261201_014144")
            path = Path(root) / "SEA/TV/walmart/2026-12-01/w_20261201_014144.json"
            self.assertEqual(json.loads(path.read_bytes())["observations"], [valid])

    def test_amazon_save_records_only_after_commit_and_rejects_redirect(self):
        asin = "B0ZYXWVU71"
        url = f"https://www.amazon.com/Example/dp/{asin}"
        markup = '<input id="ASIN" value="B0ZYXWVU71"><a id="acrPopover" title="4.4 out of 5 stars">Details</a>'
        tree = html.fromstring(markup)
        valid = amazon_observation(tree, asin, url, url)
        self.assertEqual(valid["quote"], "4.4 out of 5 stars")
        self.assertIsNone(amazon_observation(tree, asin, url, url.replace(asin, "B0ZYXWVU72")))
        self.assertIsNone(amazon_observation(html.fromstring(markup.replace(asin, "B0ZYXWVU72")), asin, url, url))

        path = Path(__file__).resolve().parents[1] / "amazon/tv/amazon_tv_dt.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        crawler_class = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                             and any(isinstance(member, ast.FunctionDef) and member.name == "save_to_retail_com"
                                     for member in node.body))
        method = next(node for node in crawler_class.body if isinstance(node, ast.FunctionDef)
                      and node.name == "save_to_retail_com")
        ns = {"datetime": datetime, "build_amazon_extracted_data": lambda row, fields: {},
              "traceback": Mock(), "print": Mock()}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), ns)
        db = Mock()
        evidence = Mock(spec=TVRatingEvidence)
        crawler = SimpleNamespace(db_conn=db, test_mode=False, _column_ratings=evidence,
                                  ensure_listing_item=Mock(), ensure_db_connection=lambda: True,
                                  safe_rollback=Mock(), EXTRACTED_FIELDS=[], PASSTHROUGH_FIELDS=[],
                                  SAVE_META_FIELDS={"crawl_datetime": "CURRENT_TIMESTAMP"})
        row = {"item": asin, "product_url": url, "_column_rating_observation": valid}
        save = ns["save_to_retail_com"]
        db.commit.side_effect = RuntimeError("mock commit failure")
        self.assertFalse(save(crawler, row))
        evidence.record.assert_not_called()
        db.commit.side_effect = None
        self.assertTrue(save(crawler, row))
        evidence.record.assert_called_once()
        self.assertIs(evidence.record.call_args.args[0], row)
