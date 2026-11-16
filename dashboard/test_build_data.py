"""Tests for converting ASV results into the dashboard dataset.

Run with:  python -m unittest discover dashboard
"""

import math
import unittest

from build_data import (annotate_setup_changes, build_series, config_labels, setup_change,
                        suite_info)

COLUMNS = ["result", "params"]


def run(results: dict, date: int = 0, sha: str = "a" * 40) -> dict:
    return {"commit_hash": sha, "date": date, "result_columns": COLUMNS,
            "results": results}


class ConfigLabels(unittest.TestCase):
    def test_current_single_axis(self):
        params = [["(1, None)", "(4, None)", "(1, 48)"]]
        self.assertEqual(config_labels(params), ["(1, None)", "(4, None)", "(1, 48)"])

    def test_older_separate_axes(self):
        # Cartesian product in row-major order (threads outer, MPI inner)
        params = [["1", "2"], ["None", "2"]]
        self.assertEqual(config_labels(params),
                         ["(1, None)", "(1, 2)", "(2, None)", "(2, 2)"])

    def test_no_params_is_serial(self):
        self.assertEqual(config_labels([]), ["(1, None)"])

    def test_unknown_layout_rejected(self):
        with self.assertRaises(ValueError):
            config_labels([["1"], ["None"], ["x"]])


class BuildSeries(unittest.TestCase):
    def test_older_format_maps_every_combination(self):
        key = "benchmarks.B.track_transport_time"
        r = run({key: [[10.0, 6.0, 5.0, 3.0], [["1", "2"], ["None", "2"]]]})
        series, _ = build_series([r], {})
        self.assertEqual(series["B"]["transport_time"], {
            "(1, None)": [10.0], "(1, 2)": [6.0], "(2, None)": [5.0], "(2, 2)": [3.0],
        })

    def test_formats_merge_into_same_series(self):
        key = "benchmarks.B.track_transport_time"
        old = run({key: [[10.0, 5.0], [["1", "2"], ["None"]]]}, date=1, sha="a" * 40)
        new = run({key: [[9.0, 4.5], [["(1, None)", "(2, None)"]]]}, date=2, sha="b" * 40)
        series, _ = build_series([old, new], {})
        self.assertEqual(series["B"]["transport_time"]["(1, None)"], [10.0, 9.0])
        self.assertEqual(series["B"]["transport_time"]["(2, None)"], [5.0, 4.5])
        # Efficiency derived for the parallel config: 9 / (2 * 4.5) = 1.0
        self.assertEqual(series["B"]["parallel_efficiency"]["(2, None)"], [1.0, 1.0])

    def test_value_count_mismatch_rejected(self):
        key = "benchmarks.B.track_transport_time"
        r = run({key: [[10.0, 5.0], [["1", "2"], ["None", "2"]]]})
        with self.assertRaises(ValueError):
            build_series([r], {})

    def test_nan_becomes_missing(self):
        key = "benchmarks.B.track_transport_time"
        r = run({key: [[math.nan], [["(1, None)"]]]})
        series, _ = build_series([r], {})
        self.assertEqual(series["B"]["transport_time"]["(1, None)"], [None])


def fake_diff(changes):
    """A stand-in for `git diff --name-only` from {(old, new): [paths]}."""
    return lambda old, new: changes.get((old, new))


class SetupChange(unittest.TestCase):
    def test_measurement_paths_count(self):
        sc = setup_change({"commit": "a"}, {"commit": "b"},
                          fake_diff({("a", "b"): ["benchmarks/models/x.py", "README.md"]}))
        self.assertEqual(sc["reasons"], ["benchmark suite"])
        self.assertEqual(sc["paths"], ["benchmarks/models/x.py"])

    def test_workflow_and_config_count(self):
        for path in (".github/workflows/benchmark.yml", "asv.conf.json"):
            sc = setup_change({"commit": "a"}, {"commit": "b"}, fake_diff({("a", "b"): [path]}))
            self.assertIsNotNone(sc, path)

    def test_dashboard_only_change_ignored(self):
        diff = fake_diff({("a", "b"): ["dashboard/site/app.js", "README.md",
                                       ".github/workflows/publish-dashboard.yml"]})
        self.assertIsNone(setup_change({"commit": "a"}, {"commit": "b"}, diff))

    def test_unknown_history_counts(self):
        sc = setup_change({"commit": "a"}, {"commit": "b"}, fake_diff({}))
        self.assertEqual(sc["reasons"], ["benchmark suite (files unknown)"])
        self.assertIsNone(sc["paths"])

    def test_machine_image_change(self):
        sc = setup_change({"commit": "a", "ami_id": "ami-1"}, {"commit": "a", "ami_id": "ami-2"},
                          fake_diff({}))
        self.assertEqual(sc["reasons"], ["machine image"])

    def test_same_setup(self):
        self.assertIsNone(setup_change({"commit": "a", "ami_id": "ami-1"},
                                       {"commit": "a", "ami_id": "ami-1"}, fake_diff({})))

    def test_annotate_skips_unknown_suites(self):
        records = [{"suite": {"commit": "a"}}, {"suite": None}, {"suite": {"commit": "a"}},
                   {"suite": {"commit": "b"}}, {"suite": {"commit": "b"}}]
        annotate_setup_changes(records, fake_diff({("a", "b"): ["benchmarks/x.py"]}))
        self.assertEqual([r["setup_change"] is not None for r in records],
                         [False, False, False, True, False])

    def test_suite_info_from_metadata(self):
        r = {"system_metadata": {"benchmark_suite": {"commit": "abc", "run_url": "u",
                                                     "backfilled": True}}}
        self.assertEqual(suite_info(r), {"commit": "abc", "ami_id": None, "kernel": None,
                                         "run_url": "u"})
        self.assertIsNone(suite_info({}))
        self.assertIsNone(suite_info({"system_metadata": {"benchmark_suite": {"commit": None}}}))


if __name__ == "__main__":
    unittest.main()
