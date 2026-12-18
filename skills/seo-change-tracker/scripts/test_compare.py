import datetime as dt
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook


SCRIPT = Path(__file__).with_name("compare.py")
FIRST = dt.date(2026, 8, 1)
EDIT = FIRST + dt.timedelta(70)
LAST = FIRST + dt.timedelta(97)


class ComparisonTest(unittest.TestCase):
    def run_comparison(self, *, candidates=True, changes=(), missing_day=False, frozen=False, stable_clicks=3):
        config = {
            "pages": [
                {"page": "site", "label": "Site", "regex": "WHOLE"},
                {"page": "edit", "label": "Edited", "regex": "^/edit/$"},
                {"page": "alias", "label": "Alias", "regex": "^/edit/$"},
                {"page": "stable", "label": "Similar class", "regex": "^/stable/$"},
                {"page": "diverging", "label": "Different trend", "regex": "^/diverging/$"},
                {"page": "sparse", "label": "Sparse", "regex": "^/sparse/$"},
            ],
            "compare": {},
        }
        if candidates:
            config["compare"]["candidates"] = {"edit": ["stable", "diverging", "sparse", "alias"]}
        versions = {"rows": [
            {"id": "edit-0", "page": "edit", "no": 0, "start": str(FIRST), "clicks": 210},
            {"id": "edit-1", "page": "edit", "no": 1, "start": str(EDIT), "clicks": 108},
        ]}
        if frozen:
            versions["rows"][1].update(cmp_final=True, cmp_change=17, cmp_names="Original group")
        book = Workbook()
        book.active.title = "status"
        book.active.append(["latest_final_day", str(LAST)])
        daily = book.create_sheet("daily")
        daily.append(["date", "path", "clicks"])
        for offset in range((LAST - FIRST).days + 1):
            day = FIRST + dt.timedelta(offset)
            if missing_day and offset == 50:
                continue
            for path, count in [
                ("(whole site)", 25), ("/edit/", 3), ("/stable/", stable_clicks),
                ("/diverging/", 3 if day < EDIT - dt.timedelta(28) else 8),
                ("/sparse/", int(offset % 7 == 0)),
            ]:
                daily.append([str(day), path, count])
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            book.save(folder / "sheet.xlsx")
            for name, obj in (("config", config), ("changes", {"rows": changes}), ("versions", versions)):
                (folder / f"{name}.json").write_text(json.dumps(obj), encoding="utf-8")
            subprocess.run([sys.executable, str(SCRIPT), "sheet.xlsx", "config.json", "changes.json",
                            "versions.json", "out.json"], cwd=folder, check=True, capture_output=True)
            return json.loads((folder / "out.json").read_text(encoding="utf-8"))["rows"][1]

    def test_similar_candidate_passes_while_diverging_sparse_and_shared_paths_do_not(self):
        row = self.run_comparison()
        self.assertEqual(row["cmp_method"], "matched_pretrend_v1")
        self.assertEqual((row["cmp_names"], row["cmp_before"], row["cmp_clicks"]), ("Similar class", 210, 81))
        self.assertEqual(row["cmp_change"], 0)
        self.assertCountEqual(row["cmp_rejected"], ["alias", "diverging", "sparse"])

    def test_packaged_followup_in_long_baseline_excludes_candidate(self):
        row = self.run_comparison(changes=[{"page": "stable", "date": str(FIRST + dt.timedelta(5)),
                                            "package_of": "prior-edit"}])
        self.assertIsNone(row["cmp_change"])
        self.assertIn("Changed during", row["cmp_rejected"]["stable"])

    def test_packaged_followup_to_edited_page_blocks_comparison(self):
        row = self.run_comparison(changes=[{"page": "edit", "date": str(EDIT + dt.timedelta(4)),
                                            "package_of": "the-edit"}])
        self.assertIsNone(row["cmp_change"])
        self.assertIn("another change", row["cmp_note"])

    def test_missing_day_does_not_count_as_zero(self):
        row = self.run_comparison(missing_day=True)
        self.assertIsNone(row["cmp_change"])
        self.assertIn("incomplete", row["cmp_note"])

    def test_passing_pretrend_still_needs_enough_comparison_clicks(self):
        row = self.run_comparison(stable_clicks=1)
        self.assertEqual(row["cmp_names"], "Similar class")
        self.assertEqual(row["cmp_clicks"], 27)
        self.assertIsNone(row["cmp_change"])
        self.assertIn("too few clicks", row["cmp_note"])

    def test_existing_config_retains_exploratory_comparisons(self):
        row = self.run_comparison(candidates=False)
        self.assertEqual(row["cmp_method"], "untouched_pages_exploratory")
        self.assertIn("Similar class", row["cmp_names"])
        self.assertNotIn("Alias", row["cmp_names"])

    def test_old_frozen_results_keep_their_figures(self):
        row = self.run_comparison(frozen=True)
        self.assertEqual(row["cmp_change"], 17)
        self.assertEqual(row["cmp_method"], "legacy_untouched_pages")


if __name__ == "__main__":
    unittest.main()
