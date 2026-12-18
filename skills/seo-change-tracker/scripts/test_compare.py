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


class AIVisibilityTest(unittest.TestCase):
    def run_pipeline(self, *, ai_start=FIRST, after=20, before=10):
        config = {
            "first_week": str(FIRST), "baseline": {"date": str(FIRST), "what": "Started"},
            "pages": [
                {"page": "edit", "label": "Edited", "regex": "^/edit/$"},
                {"page": "control", "label": "Similar class", "regex": "^/control/$"},
            ],
            "compare": {"candidates": {"edit": ["control"]}, "ai_impressions": {}},
        }
        changes = {"rows": [{"page": "edit", "date": str(EDIT), "what": "Added answer"}]}
        book = Workbook()
        book.active.title = "status"
        book.active.append(["latest_final_day", str(LAST)])
        if ai_start is not None:
            book.active.append(["ai_coverage_from", str(ai_start)])
            book.active.append(["ai_coverage_to", str(LAST)])
        daily = book.create_sheet("daily")
        weekly = book.create_sheet("weekly")
        for tab, date_label in ((daily, "date"), (weekly, "week_start")):
            tab.append([date_label, "path", "clicks", "impressions", "position", "ai_clicks", "ai_impressions"])
        for offset in range((LAST - FIRST).days + 1):
            day = FIRST + dt.timedelta(offset)
            for path, impressions in (("(whole site)", 100), ("/edit/", before if day < EDIT else after),
                                      ("/control/", 10)):
                daily.append([str(day), path, 3, 200, 4, 0, impressions])
                if offset % 7 == 0 and day + dt.timedelta(6) <= LAST:
                    weekly.append([str(day), path, 21, 1400, 4, 0, impressions * 7])
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            book.save(folder / "sheet.xlsx")
            for name, obj in (("config", config), ("changes", changes), ("versions", {"rows": []})):
                (folder / f"{name}.json").write_text(json.dumps(obj), encoding="utf-8")
            (folder / "out").mkdir()
            for script, input_file, output in (("refresh.py", "versions.json", "out"),
                                               ("compare.py", "out/versions.json", "out/compared.json")):
                subprocess.run([sys.executable, str(SCRIPT.with_name(script)), "sheet.xlsx", "config.json",
                                "changes.json", input_file, output], cwd=folder, check=True, capture_output=True)
            return [json.loads((folder / "out" / f"{name}.json").read_text(encoding="utf-8"))["rows"]
                    for name in ("weekly", "pages", "compared")]

    def test_impressions_show_a_visibility_gain_when_clicks_stay_flat(self):
        weekly, pages, versions = self.run_pipeline()
        week = next(row for row in weekly if row["page"] == "edit" and row["week"] == str(EDIT))
        self.assertEqual(week["ai_impressions"], 140)
        self.assertEqual(pages[0]["ai_impr_latest"], 560)
        edited = next(row for row in versions if row["id"] == "edit-1")
        self.assertEqual(edited["ai_impressions"], 540)
        self.assertEqual(edited["cmp_change"], 0)
        comparison = edited["ai_comparison"]
        self.assertEqual((comparison["page_before"], comparison["page_after"]), (700, 540))
        self.assertEqual((comparison["control_before"], comparison["control_after"]), (700, 270))
        self.assertEqual(comparison["gap_pp"], 100)

    def test_legacy_workbook_with_unconfirmed_coverage_is_unavailable(self):
        weekly, pages, versions = self.run_pipeline(ai_start=None)
        self.assertIsNone(weekly[0]["ai_impressions"])
        self.assertIsNone(pages[0]["ai_impr_latest"])
        edited = next(row for row in versions if row["id"] == "edit-1")
        self.assertEqual(edited["cmp_change"], 0)
        self.assertIsNone(edited["ai_comparison"]["gap_pp"])
        self.assertIn("coverage", edited["ai_comparison"]["note"])

    def test_covered_zero_is_distinct_from_partial_coverage(self):
        weekly, _, versions = self.run_pipeline(ai_start=FIRST + dt.timedelta(1), before=0)
        self.assertIsNone(weekly[0]["ai_impressions"])
        self.assertEqual(weekly[1]["ai_impressions"], 0)
        edited = next(row for row in versions if row["id"] == "edit-1")
        self.assertEqual(edited["ai_impressions"], 540)
        self.assertIsNone(edited["ai_comparison"]["gap_pp"])

    def test_sparse_ai_impressions_stay_in_the_raw_counts(self):
        _, _, versions = self.run_pipeline(after=1)
        edited = next(row for row in versions if row["id"] == "edit-1")
        self.assertEqual(edited["ai_comparison"]["page_after"], 27)
        self.assertIsNone(edited["ai_comparison"]["gap_pp"])
        self.assertIn("too few AI impressions", edited["ai_comparison"]["note"])


if __name__ == "__main__":
    unittest.main()
