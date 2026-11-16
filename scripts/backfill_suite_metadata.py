#!/usr/bin/env python3
"""
Backfill system_metadata.benchmark_suite in existing ASV result files.

New results record the benchmark-suite commit that produced them (see
collect_metadata.py). For older results this script recovers it from GitHub:
each result file was committed to the results repository by a run of the
benchmark workflow, so the run whose time span contains that commit's time
identifies the suite commit (the run's head SHA).

By default the matches are only printed; pass --write to update the files.
Run it from a clone of the results repository that is up to date, then review
and commit the changes there. Requires the GitHub CLI (gh), authenticated.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

BENCH_REPO = "openmc-dev/openmc-performance-bench"
WORKFLOW = "benchmark.yml"
# The results commit is pushed near the end of the run; allow for clock skew
# and for the run being marked complete a little after the push.
SLACK_SECONDS = 600


def _timestamp(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def workflow_runs(repo: str, workflow: str) -> list[dict]:
    out = subprocess.check_output([
        "gh", "api", "--paginate",
        f"repos/{repo}/actions/workflows/{workflow}/runs?per_page=100",
        "--jq", ".workflow_runs[] | {id, run_attempt, head_sha, html_url, "
                "run_started_at, updated_at}",
    ], text=True)
    runs = [json.loads(line) for line in out.splitlines() if line.strip()]
    for r in runs:
        r["start"] = _timestamp(r["run_started_at"])
        r["end"] = _timestamp(r["updated_at"])
    return runs


def results_commit_time(results_repo: Path, path: Path) -> float | None:
    """Time of the latest results-repo commit that wrote this result file."""
    out = subprocess.check_output([
        "git", "-C", str(results_repo), "log", "-1", "--format=%ct",
        "--grep=^Add benchmark results for", "--", str(path.relative_to(results_repo)),
    ], text=True).strip()
    return float(out) if out else None


def push_time(repo: str, run: dict) -> float | None:
    """When the run's "Commit and push results" step finished (cached on the run)."""
    if "push" not in run:
        out = subprocess.check_output([
            "gh", "api", f"repos/{repo}/actions/runs/{run['id']}/jobs",
            "--jq", '.jobs[].steps[]? | select(.name == "Commit and push results") '
                    '| .completed_at // empty',
        ], text=True).split()
        run["push"] = _timestamp(out[0]) if out else None
    return run["push"]


def match_run(repo: str, runs: list[dict], t: float) -> dict | None:
    """The run whose results push is closest to the results commit time t.

    Runs queued back to back overlap in time, so the run's span alone is
    ambiguous; the push step's completion time pins it down.
    """
    candidates = [r for r in runs if r["start"] <= t <= r["end"] + SLACK_SECONDS]
    timed = [(abs(push_time(repo, r) - t), r) for r in candidates
             if push_time(repo, r) is not None]
    timed = [(d, r) for d, r in timed if d <= SLACK_SECONDS]
    return min(timed, key=lambda x: x[0])[1] if timed else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--results-repo", required=True, type=Path,
                        help="Clone of openmc-performance-bench-results.")
    parser.add_argument("--machine", default="ec2-c7i-metal-24xl",
                        help="ASV machine directory under results/.")
    parser.add_argument("--write", action="store_true",
                        help="Update the result files (default: only print matches).")
    parser.add_argument("--force", action="store_true",
                        help="Overwrite benchmark_suite where it is already present.")
    args = parser.parse_args()

    results_repo = args.results_repo.resolve()
    machine_dir = results_repo / "results" / args.machine
    runs = workflow_runs(BENCH_REPO, WORKFLOW)
    print(f"{len(runs)} workflow runs found", file=sys.stderr)

    unmatched = 0
    for path in sorted(machine_dir.glob("*.json")):
        if path.name == "machine.json":
            continue
        data = json.loads(path.read_text())
        meta = data.setdefault("system_metadata", {})
        existing = meta.get("benchmark_suite")
        if existing and not existing.get("backfilled") and not args.force:
            continue

        t = results_commit_time(results_repo, path)
        run = match_run(BENCH_REPO, runs, t) if t is not None else None
        when = datetime.fromtimestamp(t).isoformat(timespec="minutes") if t else "?"
        if run is None:
            unmatched += 1
            print(f"{path.name}  committed {when}  no matching run")
            suite = {"commit": None, "backfilled": True}
        else:
            print(f"{path.name}  committed {when}  run {run['id']}  "
                  f"suite {run['head_sha'][:8]}")
            suite = {
                "commit": run["head_sha"],
                "run_id": run["id"],
                "run_attempt": run["run_attempt"],
                "run_url": run["html_url"],
                "ami_id": None,
                "kernel": None,
                "backfilled": True,
            }
        if args.write:
            meta["benchmark_suite"] = suite
            path.write_text(json.dumps(data))

    if unmatched:
        print(f"{unmatched} result files could not be matched to a run "
              "(recorded with commit null)", file=sys.stderr)
    if not args.write:
        print("Dry run; pass --write to update the files", file=sys.stderr)


if __name__ == "__main__":
    main()
