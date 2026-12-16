"""Tests for regression detection on synthetic series.

Run with:  python -m unittest discover dashboard
"""

import random
import unittest

from regressions import (POLICIES, Params, _segment_noise, analyze, analyze_results_series,
                         analyze_series, group_changes, results_changes)

TIME = next(p for p in POLICIES if p.metric == "transport_time")
EFFICIENCY = next(p for p in POLICIES if p.metric == "parallel_efficiency")
RESULT = next(p for p in POLICIES if p.metric == "avg_rel_error")


def noisy(n, level=10.0, rel_noise=0.01, seed=0):
    rng = random.Random(seed)
    return [level * (1 + rng.gauss(0, rel_noise)) for _ in range(n)]


class AnalyzeSeries(unittest.TestCase):
    def test_flat_series_is_ok(self):
        r = analyze_series(noisy(40), TIME)
        self.assertEqual(r.status, "ok")
        self.assertEqual(r.changes, [])

    def test_step_regression_detected_at_first_commit(self):
        values = noisy(20) + noisy(20, level=11.0, seed=1)  # +10%
        r = analyze_series(values, TIME)
        self.assertEqual(len(r.changes), 1)
        c = r.changes[0]
        self.assertEqual(c.commit_index, 20)
        self.assertEqual(c.kind, "regression")
        self.assertAlmostEqual(c.change, 0.10, delta=0.02)

    def test_improvement_direction(self):
        values = noisy(20) + noisy(20, level=9.0, seed=1)
        r = analyze_series(values, TIME)
        self.assertEqual([c.kind for c in r.changes], ["improvement"])

    def test_lower_is_worse_metric(self):
        values = noisy(20, level=0.8) + noisy(20, level=0.6, seed=1)
        r = analyze_series(values, EFFICIENCY)
        self.assertEqual([c.kind for c in r.changes], ["regression"])

    def test_single_spike_ignored(self):
        values = noisy(40)
        values[25] *= 1.5
        r = analyze_series(values, TIME)
        self.assertEqual(r.changes, [])

    def test_two_commit_blip_ignored(self):
        values = noisy(40)
        values[25] *= 1.3
        values[26] *= 1.3
        r = analyze_series(values, TIME)
        self.assertEqual(r.changes, [])

    def test_change_below_min_change_ignored(self):
        values = noisy(20, rel_noise=0.001) + noisy(20, level=10.2, rel_noise=0.001, seed=1)
        r = analyze_series(values, TIME)  # +2% < 3% minimum
        self.assertEqual(r.changes, [])

    def test_threshold_scales_with_noise(self):
        # 8% step in a series with ~4% noise should not be reported
        values = noisy(20, rel_noise=0.04) + noisy(20, level=10.8, rel_noise=0.04, seed=1)
        r = analyze_series(values, TIME)
        self.assertEqual(r.changes, [])

    def test_noisy_series_skipped(self):
        r = analyze_series(noisy(40, rel_noise=0.3), TIME)
        self.assertEqual(r.status, "noisy")

    def test_missing_values_tolerated(self):
        values = noisy(20) + noisy(20, level=11.0, seed=1)
        values[5] = values[22] = None
        r = analyze_series(values, TIME)
        self.assertEqual([c.commit_index for c in r.changes], [20])

    def test_unconfirmed_change_at_end(self):
        values = noisy(30) + [11.0, 11.1]
        r = analyze_series(values, TIME)
        self.assertEqual(r.status, "possible_regression")
        self.assertEqual(r.changes, [])

    def test_recent_confirmed_change_sets_status(self):
        values = noisy(30) + noisy(5, level=11.0, seed=1)
        self.assertEqual(analyze_series(values, TIME).status, "regression")

    def test_old_change_reverts_to_ok(self):
        values = noisy(15) + noisy(30, level=11.0, seed=1)
        r = analyze_series(values, TIME, Params(recent=10))
        self.assertEqual(r.status, "ok")
        self.assertEqual(len(r.changes), 1)

    def test_two_successive_steps(self):
        values = noisy(15) + noisy(15, level=11.0, seed=1) + noisy(15, level=12.5, seed=2)
        r = analyze_series(values, TIME)
        self.assertEqual([c.commit_index for c in r.changes], [15, 30])

    def test_stale_series_not_reported_as_pending(self):
        # Measurements ended 10 commits ago (e.g. the benchmark started failing)
        r = analyze_series([10.0] * 10 + [11.0] * 2 + [None] * 10, TIME)
        self.assertEqual(r.status, "stale")
        self.assertIsNone(r.latest_change)

    def test_stale_series_keeps_confirmed_changes(self):
        values = noisy(20) + noisy(10, level=11.0, seed=1) + [None] * 5
        r = analyze_series(values, TIME)
        self.assertEqual(r.status, "stale")
        self.assertEqual([c.commit_index for c in r.changes], [20])

    def test_short_gap_at_end_still_reported(self):
        # One missing commit at the end is not enough to call the series stale
        r = analyze_series(noisy(30) + [11.0, 11.1, None], TIME)
        self.assertEqual(r.status, "possible_regression")

    def test_too_small(self):
        r = analyze_series(noisy(40, level=0.05), TIME)
        self.assertEqual(r.status, "too_small")

    def test_insufficient_data(self):
        r = analyze_series(noisy(4), TIME)
        self.assertEqual(r.status, "insufficient_data")


class AnalyzeResultsSeries(unittest.TestCase):
    def test_constant_series_ok(self):
        r = analyze_results_series([40.3] * 20, RESULT)
        self.assertEqual((r.status, r.changes), ("ok", []))

    def test_change_reported(self):
        r = analyze_results_series([40.3] * 10 + [39.9] * 10, RESULT)
        self.assertEqual([c.commit_index for c in r.changes], [10])
        self.assertEqual(r.changes[0].kind, "changed")

    def test_recent_change_sets_status(self):
        r = analyze_results_series([40.3] * 20 + [39.9] * 2, RESULT)
        self.assertEqual(r.status, "results_changed")

    def test_flip_flopping_series_is_nondeterministic(self):
        values = [92.31] * 8 + [92.30] + [92.31] * 8 + [92.30] * 3 + [92.31] * 5
        r = analyze_results_series(values, RESULT)
        self.assertEqual((r.status, r.changes), ("nondeterministic", []))

    def test_stale_results_series(self):
        r = analyze_results_series([40.3] * 10 + [39.9] * 3 + [None] * 5, RESULT)
        self.assertEqual(r.status, "stale")

    def test_varying_series_is_nondeterministic(self):
        r = analyze_results_series(noisy(20), RESULT)
        self.assertEqual(r.status, "nondeterministic")


class Analyze(unittest.TestCase):
    def dataset(self, step_benchmarks, n_benchmarks=5, parallel_time=5.0,
                step_parallel=True):
        """Benchmarks with 1- and 4-thread transport times (serial ~10 s)."""
        benchmarks = {}
        for b in range(n_benchmarks):
            level = 11.0 if b < step_benchmarks else 10.0
            serial = noisy(20, seed=b) + noisy(20, level=level, seed=100 + b)
            plevel = level if step_parallel else 10.0
            parallel = [t * parallel_time / 10.0 for t in
                        noisy(20, seed=200 + b) + noisy(20, level=plevel, seed=300 + b)]
            benchmarks[f"B{b}"] = {
                "transport_time": {"(1, None)": serial, "(4, None)": parallel},
                "parallel_efficiency": {
                    "(4, None)": [s / (4 * p) for s, p in zip(serial, parallel)]
                },
            }
        commits = [{"sha": f"{i:040x}", "date": f"2026-01-{i % 28 + 1:02d}"} for i in range(40)]
        return {"commits": commits, "benchmarks": benchmarks}

    def alert_groups(self, dataset):
        return [g for g in group_changes(analyze(dataset)) if g["role"] == "alert"]

    def test_cross_benchmark_corroboration(self):
        groups = self.alert_groups(self.dataset(step_benchmarks=3, step_parallel=False))
        self.assertEqual(len(groups), 3)
        self.assertTrue(all(g["corroborated"] for g in groups))
        self.assertTrue(all(g["benchmarks_at_commit"] == 3 for g in groups))

    def test_single_benchmark_uncorroborated(self):
        groups = self.alert_groups(self.dataset(step_benchmarks=1, step_parallel=False))
        self.assertEqual(len(groups), 1)
        self.assertFalse(groups[0]["corroborated"])

    def test_support_series_corroborates(self):
        groups = self.alert_groups(self.dataset(step_benchmarks=1))
        self.assertEqual(len(groups), 1)
        self.assertTrue(groups[0]["corroborated"])
        roles = sorted(s["role"] for s in groups[0]["series"])
        self.assertEqual(roles, ["alert", "support"])

    def test_support_only_change_not_alerted(self):
        ds = self.dataset(step_benchmarks=0)
        for b in ds["benchmarks"].values():
            p = b["transport_time"]["(4, None)"]
            b["transport_time"]["(4, None)"] = p[:20] + [v * 1.2 for v in p[20:]]
        self.assertEqual(self.alert_groups(ds), [])

    def test_short_parallel_runs_skipped(self):
        results = analyze(self.dataset(step_benchmarks=0, parallel_time=0.2))
        parallel = [r for r in results if r.config == "(4, None)"]
        self.assertTrue(parallel)
        self.assertTrue(all(r.status == "too_small" for r in parallel))

    def test_efficiency_is_dashboard_only(self):
        results = analyze(self.dataset(step_benchmarks=0))
        eff = [r for r in results if r.metric == "parallel_efficiency"]
        self.assertTrue(eff)
        self.assertTrue(all(r.role == "dashboard" for r in eff))

    def test_adjacent_commits_corroborate(self):
        ds = self.dataset(step_benchmarks=0)
        for b, start in (("B0", 20), ("B1", 21), ("B2", 20)):
            t = ds["benchmarks"][b]["transport_time"]["(1, None)"]
            ds["benchmarks"][b]["transport_time"]["(1, None)"] = \
                t[:start] + [v * 1.1 for v in t[start:]]
        groups = self.alert_groups(ds)
        self.assertEqual(len(groups), 3)
        self.assertTrue(all(g["corroborated"] for g in groups))
        self.assertTrue(all(g["event_commits"] == [20, 21] for g in groups))

    def test_different_metrics_do_not_corroborate(self):
        ds = self.dataset(step_benchmarks=1, step_parallel=False)  # B0 time step at 20
        for b in ("B1", "B2"):
            ds["benchmarks"][b]["max_rss_kb"] = {
                "(1, None)": [5e5] * 20 + [5.5e5] * 20}
        groups = self.alert_groups(ds)
        self.assertEqual(len(groups), 3)
        self.assertTrue(all(not g["corroborated"] for g in groups))

    def test_step_location_refined(self):
        # Slightly elevated value just before the step must not take the blame
        values = noisy(20, rel_noise=0.002) + noisy(20, level=11.0, rel_noise=0.002, seed=1)
        values[19] = 10.25  # beyond half the threshold, but closer to the old level
        r = analyze_series(values, TIME)
        self.assertEqual([c.commit_index for c in r.changes], [20])

    def test_wall_time_used_when_transport_time_unreported(self):
        ds = self.dataset(step_benchmarks=0)
        b = ds["benchmarks"]["B0"]
        b["transport_time"] = {"(1, None)": [None] * 40}
        b["elapsed_wall"] = {"(1, None)": noisy(20, 50.0) + noisy(20, 54.0, seed=1),
                             "(4, None)": noisy(20, 14.0, seed=2) + noisy(20, 15.1, seed=3)}
        groups = self.alert_groups(ds)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["benchmark"], "B0")
        self.assertTrue(groups[0]["corroborated"])
        self.assertEqual(sorted(s["role"] for s in groups[0]["series"]), ["alert", "support"])

    def test_wall_time_not_used_when_transport_time_reported(self):
        ds = self.dataset(step_benchmarks=0)
        ds["benchmarks"]["B0"]["elapsed_wall"] = {
            "(1, None)": noisy(20, 50.0) + noisy(20, 54.0, seed=1)}
        self.assertEqual(self.alert_groups(ds), [])

    def test_results_changes_grouped(self):
        ds = self.dataset(step_benchmarks=0)
        ds["benchmarks"]["B0"]["avg_rel_error"] = {"(1, None)": [40.3] * 25 + [39.9] * 15}
        groups = results_changes(analyze(ds))
        self.assertEqual([(g["benchmark"], g["commit_index"]) for g in groups], [("B0", 25)])


class SetupChanges(unittest.TestCase):
    """Events at or just after a benchmark setup change are flagged."""

    def groups_with_setup_change_at(self, ci):
        ds = Analyze().dataset(step_benchmarks=3, step_parallel=False)  # steps at 20
        ds["commits"][ci]["setup_change"] = {"from": "a" * 40, "to": "b" * 40,
                                             "reasons": ["benchmark suite"], "paths": []}
        return [g for g in group_changes(analyze(ds), ds["commits"]) if g["role"] == "alert"]

    def test_event_at_setup_change_flagged(self):
        groups = self.groups_with_setup_change_at(20)
        self.assertEqual(len(groups), 3)
        for g in groups:
            self.assertEqual(g["setup_change"]["commit_index"], 20)
            self.assertEqual(g["setup_change"]["reasons"], ["benchmark suite"])

    def test_event_one_commit_after_setup_change_flagged(self):
        groups = self.groups_with_setup_change_at(19)
        self.assertTrue(all(g["setup_change"]["commit_index"] == 19 for g in groups))

    def test_late_confirmation_of_flagged_step_flagged(self):
        # Two benchmarks step at the setup change; one more, noisier, a little later
        ds = Analyze().dataset(step_benchmarks=2, n_benchmarks=3, step_parallel=False)
        late = ds["benchmarks"]["B2"]["transport_time"]
        late["(1, None)"] = noisy(22, seed=7) + noisy(18, level=11.0, seed=8)
        ds["commits"][20]["setup_change"] = {"from": "a", "to": "b", "reasons": ["x"], "paths": []}
        groups = [g for g in group_changes(analyze(ds), ds["commits"]) if g["role"] == "alert"]
        late_groups = [g for g in groups if g["commit_index"] == 22]
        self.assertEqual(len(late_groups), 1)
        self.assertEqual(late_groups[0]["setup_change"]["commit_index"], 20)

    def test_other_metric_after_setup_change_not_flagged(self):
        ds = Analyze().dataset(step_benchmarks=3, step_parallel=False)  # steps at 20
        ds["commits"][18]["setup_change"] = {"from": "a", "to": "b", "reasons": ["x"], "paths": []}
        groups = [g for g in group_changes(analyze(ds), ds["commits"]) if g["role"] == "alert"]
        self.assertTrue(all(g["setup_change"] is None for g in groups))

    def test_unrelated_setup_change_not_flagged(self):
        for ci in (17, 18, 21, 30):  # too early, or after the event
            groups = self.groups_with_setup_change_at(ci)
            self.assertTrue(all(g["setup_change"] is None for g in groups), ci)

    def test_without_commits_not_flagged(self):
        ds = Analyze().dataset(step_benchmarks=3, step_parallel=False)
        groups = [g for g in group_changes(analyze(ds)) if g["role"] == "alert"]
        self.assertTrue(all(g["setup_change"] is None for g in groups))


class SetupSegments(unittest.TestCase):
    """Noise is estimated separately on each side of a benchmark setup change."""

    def noisy_then_quiet(self, step_at=None):
        values = noisy(40, rel_noise=0.20, seed=1) + noisy(30, rel_noise=0.002, seed=2)
        if step_at is not None:
            values = values[:step_at] + [v * 1.05 for v in values[step_at:]]
        return values

    def test_noisy_history_hides_later_steps_without_boundaries(self):
        r = analyze_series(self.noisy_then_quiet(step_at=55), TIME)
        self.assertNotIn(55, [c.commit_index for c in r.changes])
        self.assertGreater(r.threshold, 0.05)

    def test_quiet_segment_detects_small_step(self):
        r = analyze_series(self.noisy_then_quiet(step_at=55), TIME, boundaries=[40])
        self.assertIn(55, [c.commit_index for c in r.changes])
        self.assertLess(r.noise, 0.01)

    def test_no_steps_inside_noisy_segment(self):
        r = analyze_series(self.noisy_then_quiet(), TIME, boundaries=[40])
        self.assertTrue(all(c.commit_index >= 40 for c in r.changes), r.changes)

    def test_no_steps_across_boundary_from_noisy_segment(self):
        # A noisy setup (e.g. random sphere packings) followed by a quiet one at
        # a lower level: the comparison straddles the setup change, and the
        # noisy baseline can't say whether there was a step
        values = noisy(40, level=10.5, rel_noise=0.20, seed=4) + noisy(30, rel_noise=0.002, seed=5)
        r = analyze_series(values, TIME, boundaries=[40])
        self.assertEqual(r.changes, [])
        self.assertLess(r.noise, 0.01)

    def test_large_step_from_noisy_segment_is_detected(self):
        # Like pre-loading nuclear data: noisy, slow initialization, then fast
        values = noisy(40, level=100.0, rel_noise=0.20, seed=8) + noisy(30, rel_noise=0.002, seed=9)
        r = analyze_series(values, TIME, boundaries=[40])
        self.assertEqual([(c.commit_index, c.kind) for c in r.changes], [(40, "improvement")])

    def test_step_at_boundary_uses_larger_threshold(self):
        values = noisy(40, rel_noise=0.015, seed=6) + noisy(30, level=10.4, rel_noise=0.002, seed=7)
        r = analyze_series(values, TIME, boundaries=[40])
        self.assertEqual(r.changes, [])   # 4% < 4 x 1.5% noise before the change
        values = values[:40] + [v * 2 for v in values[40:]]
        r = analyze_series(values, TIME, boundaries=[40])
        self.assertEqual([c.commit_index for c in r.changes], [40])

    def test_short_segment_borrows_previous_noise(self):
        ys = [0.0, 0.01] * 20 + [0.0] * 5   # segment 1 is too short to trust
        seg_of = [0] * 40 + [1] * 5
        sigmas = _segment_noise(ys, seg_of, 2, Params())
        self.assertEqual(sigmas[1], sigmas[0])
        self.assertGreater(sigmas[0], 0)

    def test_short_noisier_segment_keeps_own_noise(self):
        ys = [0.0] * 40 + [0.0, 0.05, 0.0, 0.05, 0.0]
        seg_of = [0] * 40 + [1] * 5
        sigmas = _segment_noise(ys, seg_of, 2, Params())
        self.assertGreater(sigmas[1], sigmas[0])

    def test_analyze_uses_setup_changes(self):
        ds = {"commits": [{"setup_change": {"x": 1} if i == 40 else None} for i in range(70)],
              "benchmarks": {"B": {"transport_time": {"(1, None)": self.noisy_then_quiet(55)}}}}
        r = next(r for r in analyze(ds) if r.metric == "transport_time")
        self.assertIn(55, [c.commit_index for c in r.changes])


def timings(init=None, transport=None, total=None, init_parallel=None):
    """One benchmark's 1-thread timings (40 commits) with optional steps at commit 20."""
    def series(level, step, seed):
        return noisy(20, level=level, seed=seed) + noisy(20, level=level * (step or 1.0), seed=seed + 1)
    metrics = {
        "initialization_time": {"(1, None)": series(2.0, init, 10)},
        "transport_time": {"(1, None)": series(10.0, transport, 20)},
        "total_time_elapsed": {"(1, None)": series(12.0, total, 30)},
    }
    if init_parallel is not None:
        metrics["initialization_time"]["(4, None)"] = series(2.0, init_parallel, 40)
    return metrics


def alert_groups(benchmarks):
    ds = {"commits": [{} for _ in range(40)], "benchmarks": benchmarks}
    return [g for g in group_changes(analyze(ds), ds["commits"]) if g["role"] == "alert"]


class InitializationAndTotalTime(unittest.TestCase):
    def test_init_support_corroborates_init_alert(self):
        groups = alert_groups({"B": timings(init=1.2, total=1.2 * 2 / 12 + 10 / 12,
                                            init_parallel=1.2)})
        init = [g for g in groups if g["metric"] == "initialization_time"]
        self.assertEqual(len(init), 1)
        self.assertTrue(init[0]["corroborated"])
        self.assertEqual(sorted(s["role"] for s in init[0]["series"]), ["alert", "support"])

    def test_total_explained_by_transport_is_dropped(self):
        groups = alert_groups({"B": timings(transport=1.1, total=1.1)})
        self.assertEqual(sorted(g["metric"] for g in groups), ["transport_time"])

    def test_total_explained_by_init_is_dropped(self):
        groups = alert_groups({"B": timings(init=1.5, total=1.1)})
        self.assertEqual(sorted(g["metric"] for g in groups), ["initialization_time"])

    def test_total_alone_is_kept(self):
        groups = alert_groups({"B": timings(total=1.1)})  # e.g. slower output writing
        self.assertEqual([g["metric"] for g in groups], ["total_time_elapsed"])

    def test_corroboration_ignores_explained_benchmarks(self):
        groups = alert_groups({
            "A": timings(transport=1.1, total=1.1),
            "B": timings(transport=1.1, total=1.1),
            "C": timings(total=1.1),
        })
        total = [g for g in groups if g["metric"] == "total_time_elapsed"]
        self.assertEqual([g["benchmark"] for g in total], ["C"])
        self.assertFalse(total[0]["corroborated"])
        self.assertEqual(total[0]["benchmarks_at_commit"], 1)


if __name__ == "__main__":
    unittest.main()
