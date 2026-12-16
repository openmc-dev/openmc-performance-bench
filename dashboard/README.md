# Performance dashboard and regression detection

Tools for turning ASV results into a dataset for the dashboard and for detecting
sustained performance changes. Standard library only (Python 3.10+).

## Build the dataset

```sh
python dashboard/build_data.py \
    --results-dir ../openmc-performance-bench-results/results/ec2-c7i-metal-24xl \
    --output perf.json \
    --commit-cache commit_info.json
```

`perf.json` contains the commits in date order (with PR number, title and author
fetched from GitHub and cached in `commit_info.json`) and, for every
benchmark/metric/configuration, an array of values aligned with the commits.
A derived `parallel_efficiency` metric, `t(1 thread) / (cores * t(config))`, is
added for benchmarks that report transport time. Set `GH_TOKEN` to avoid GitHub
API rate limits, or pass `--offline` to skip commit lookups.

## Detect regressions

```sh
python dashboard/regressions.py perf.json [--since 2026-10-01] [--json regressions.json]
```

The report has four sections: corroborated changes, uncorroborated (low
confidence) changes, results changes, and unconfirmed changes at the latest
commits.

### What is analyzed

Which series are analyzed, in what role, and how sensitively is set by
`POLICIES` in `regressions.py`. Each series has a role:

- **alert**: changes are reported, and alerted on when corroborated.
- **support**: never reported on its own, but corroborates an alert-series
  change in the same benchmark.
- **dashboard**: analyzed for display only (currently too noisy to alert on).
- **results**: deterministic values; any change means the simulation results
  changed, reported separately as information.

| Metric | Role | Configs | Min change | Notes |
|---|---|---|---|---|
| `transport_time` | alert | 1 thread | 3% | skipped if median < 0.25 s |
| `elapsed_wall` | alert | 1 thread | 3% | Python-API benchmarks only (no transport time) |
| Python-API timings (`integration_seconds`, ...) | alert | 1 thread | 3% | skipped if median < 0.25 s |
| `max_rss_kb` | alert | all | 2% | |
| `figure_of_merit` | alert | 1 thread | 5% | higher is better |
| `initialization_time` | alert | 1 thread | 3% | skipped if median < 0.1 s; stable since nuclear data is pre-loaded |
| `total_time_elapsed` | alert | 1 thread | 3% | skipped if median < 0.25 s; changes explained by transport or initialization time are dropped |
| `transport_time` | support | parallel | 3% | skipped if median < 1 s |
| `figure_of_merit` | support | parallel | 5% | |
| `initialization_time` | support | parallel | 3% | skipped if median < 0.25 s |
| `total_time_elapsed` | support | parallel | 3% | skipped if median < 1 s |
| `parallel_efficiency` | dashboard | parallel | 5% | skipped if parallel transport time < 1 s |
| `avg_rel_error`, `max_rel_error`, `pct_cells_with_tallies` | results | all | any | |

### How changes are detected

For each series (on a log scale), a change is reported when the median of the
next 3 commits differs from the median of up to 10 preceding commits by more
than both the minimum change and 4x the series' noise, and each of those 3
commits individually moved the same way. The step is then attributed to the
first commit from which values sit closer to the new level than the old one.
Noise is estimated from the median absolute difference between consecutive
commits, separately for each stretch of commits between benchmark setup
changes (see below), so that a noisier past setup doesn't blunt detection now.
Pre-loading nuclear data (Nov 2026), for example, cut 1-thread initialization
noise from about 16% to 0.2%. A stretch with fewer than 10 results uses the
larger of its own noise and the previous stretch's. A comparison that spans a
setup change uses the larger threshold of the two sides, so after a noisy
stretch only large steps are found at the change (like pre-loading's effect on
initialization time). Series whose current noise is above 10% are reported as
`noisy`, and no changes are looked for within a stretch that noisy.

A series with no value in the last 3 commits (e.g. a failing or removed
benchmark) is reported as `stale`: its confirmed changes are kept, but its
last values are not reported as an unconfirmed change at the latest commits.

Results series are reported whenever a value changes after at least 5
identical values. Series that return to an earlier value (e.g. tallies that
depend on thread scheduling) are reported as `nondeterministic` and ignored.

### Events and corroboration

Changes of the same kind in the same metric at the same or adjacent commits
are grouped into one **event**. When the series in an event disagree on the
commit, all candidate commits are listed. An event in a benchmark is
**corroborated** if it appears in two or more alert/support series of that
benchmark, or if the event spans three or more benchmarks. Uncorroborated
changes are shown separately; most of them are noise.

Total time is the sum of initialization, transport and other phases (e.g.
writing output), so a total-time change in a benchmark whose transport or
initialization time changed the same way at the same or an adjacent commit is
dropped before grouping (`EXPLAINED_BY` in `regressions.py`). Total time
therefore only reports changes in the other phases.

### Benchmark setup changes

Each result records the benchmark setup that produced it in
`system_metadata.benchmark_suite`: the commit of this repository, the workflow
run, and the machine image and kernel (written by
`scripts/collect_metadata.py`; older results were backfilled from the workflow
runs with `scripts/backfill_suite_metadata.py`). When the setup changes between
consecutive results in a way that can affect measurements, the commit gets a
`setup_change`. A suite change counts only if it touches `benchmarks/`,
`asv.conf.json`, `.github/workflows/benchmark.yml` or `run_benchmark.py`
(`MEASUREMENT_PATHS` in `build_data.py`); if the suite's git history isn't
available, any suite change counts. A different machine image or kernel also
counts.

Events at a setup change (or one commit after it), and later confirmations of
the same step in the same metric within 3 commits, are flagged with the setup
change. The dashboard lists them in a separate "At benchmark setup changes"
section rather than with other changes (OpenMC may also have changed, so they
aren't hidden), and they don't set a benchmark's Regression/Improvement status
(it shows "Setup changed" instead). Rerunning the previous OpenMC commit with the new setup tells the two
apart.

## Dashboard site

`site/` is a static page (plain HTML/CSS/ES modules, no build step or
dependencies) that reads `data/perf.json` and `data/regressions.json`. To
build and preview it:

```sh
python dashboard/build_site.py \
    --results-dir ../openmc-performance-bench-results/results/ec2-c7i-metal-24xl \
    --output _site --commit-cache commit_info.json  # set GH_TOKEN=$(gh auth token) to avoid rate limits
python -m http.server --directory _site
```

It has three views:

- **Overview**: recent detected changes (low-confidence ones collapsed) and a
  table of every benchmark with its status, latest 1-thread time and memory,
  change vs. the previous 10 commits (grey when within the series' noise), and
  a trend line.
- **Benchmark** (`#/benchmark/<name>?metric=<metric>`): one chart per
  thread/MPI configuration, each on its own scale, with detected changes
  marked; hover for commit details, click a point to open that commit.
- **Commit** (`#/commit/<sha>`): every benchmark at one commit compared with
  its baseline, ordered by how unusual the change is for that series.

Setup changes are drawn as dashed grey lines on the charts and noted on the
affected events and commits.

The site expects the full ASV report to be published alongside it at `asv/`.

## Publishing

`scripts/publish_site.sh <results repo> <output dir> <machine>` builds the
published site: the dashboard at the root and the ASV report under `asv/`
(`.asv/results` must point at the results repo's `results/`). Commit titles
and PRs are cached in the results repo at `dashboard/commit_info.json`. If the
dashboard fails to build, the root redirects to the ASV report instead.

It runs in two workflows, both deploying to the `gh-pages` branch of
`openmc-performance-bench-results`:

- `benchmark.yml`, after every benchmark run (it also commits the updated
  commit cache);
- `publish-dashboard.yml`, run manually from the Actions tab, to redeploy from
  existing results after changing the dashboard (about 3 minutes, no EC2).

## Tests

```sh
cd dashboard && python -m unittest -v
```
