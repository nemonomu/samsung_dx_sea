import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from master_refresh.replay import SCOPE, amazon_screen, replay


class ReplayTest(unittest.TestCase):
    def test_only_same_batch_and_same_product_can_change_master(self):
        batch = "saved-batch"
        item = "5015660303"
        url = f"https://www.lowes.com/pd/appliance/{item}"
        retail = {"item": item, "batch_id": batch, "product_url": url, "sku": "MODEL-X",
                  "ref_capacity": "7 cu. ft."}
        master = {"account_name": "Lowes", "sku": "MODEL-X", "id": 3, "ref_capacity": "7 cu. ft."}
        observation = {**retail, "ref_capacity": "12 Liter", "source_quote": "Capacity: 12 Liter",
                       "option_match": True, "observed_url": url}

        with TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "manifest.json"
            kinds = ("retail_snapshot", "master_snapshot", "seller_observation")
            sources = [{"kind": kind, "path": f"{kind}.json", "category": "REF", "retailer": "Lowes"}
                       for kind in kinds]
            manifest.write_text(json.dumps({"sources": sources}), encoding="utf-8")
            for kind, row in zip(kinds, (retail, master, observation)):
                (root / f"{kind}.json").write_text(json.dumps([row]), encoding="utf-8")

            results = list(replay(manifest))
            self.assertEqual(len({(row["category"], row["retailer"]) for row in results}),
                             sum(map(len, SCOPE.values())))
            candidate, = [row for row in results if row["status"] == "변경 후보"]
            self.assertEqual((candidate["old_value"], candidate["proposed_value"]), ("7 cu. ft.", "12 Liter"))

            evidence_file = root / "seller_observation.json"
            evidence_file.write_text(json.dumps([{**observation, "batch_id": "different-batch"}]), encoding="utf-8")
            self.assertFalse(any(row["status"] == "변경 후보" for row in replay(manifest)))
            evidence_file.write_text(json.dumps([{**observation, "observed_url": url[:-1] + "4"}]), encoding="utf-8")
            self.assertFalse(any(row["status"] == "변경 후보" for row in replay(manifest)))

            evidence_file.write_text(json.dumps([observation]), encoding="utf-8")
            (root / "master_snapshot.json").write_text("[]", encoding="utf-8")
            rows = list(replay(manifest))
            self.assertTrue(any(row["reason"].startswith("master_snapshot_missing") for row in rows))
            self.assertFalse(any(row["status"] == "변경 후보" for row in rows))

    def test_amazon_screen_uses_explicit_title_only_for_matching_asin(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "B0F7RXTN1Y.html"
            template = (
                '<link rel="canonical" href="https://www.amazon.com/dp/B0F7RXTN1Y">'
                '<input id="ASIN" value="{}"><span id="productTitle">INSIGNIA 40&quot; Class TV</span>'
            )
            path.write_text(template.format("B0F7RXTN1Y"), encoding="utf-8")
            item, observation = amazon_screen(path)
            self.assertEqual((item, observation.value), ("B0F7RXTN1Y", "40 inches"))
            path.write_text(template.format("B0F7RXTN1X"), encoding="utf-8")
            self.assertIsNone(amazon_screen(path))


if __name__ == "__main__":
    unittest.main()
