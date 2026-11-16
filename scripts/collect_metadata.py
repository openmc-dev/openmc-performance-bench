#!/usr/bin/env python3
"""
Collect build/environment metadata and inject into ASV JSON result file.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def get_compiler_info() -> dict:
    def run(cmd):
        try:
            return subprocess.check_output(cmd, stderr=subprocess.STDOUT, text=True).strip()
        except Exception:
            return "unknown"

    return {
        "compiler": run(["gcc", "--version"]).splitlines()[0],
        "cmake": run(["cmake", "--version"]).splitlines()[0],
    }


def get_openmc_build_config(build_dir: str) -> dict:
    """Extract key CMake cache variables from the OpenMC build directory."""
    keys = {
        "CMAKE_BUILD_TYPE",
        "OpenMC_VERSION",
        "OPENMC_USE_DAGMC",
        "OPENMC_USE_LIBMESH",
        "OPENMC_USE_MPI",
        "HDF5_VERSION",
    }
    config = {}
    cache_file = Path(build_dir) / "CMakeCache.txt"
    if cache_file.exists():
        for line in cache_file.read_text().splitlines():
            for key in keys:
                if line.startswith(f"{key}:"):
                    config[key] = line.split("=", 1)[-1].strip()
    return config


def get_env_vars() -> dict:
    keys = [
        "OPENMC_CROSS_SECTIONS",
    ]
    return {k: os.environ.get(k, "") for k in keys}


def get_mpi_version() -> str:
    """Get MPI version string from mpirun."""
    try:
        output = subprocess.check_output(
            ["mpirun", "--version"],
            stderr=subprocess.STDOUT,
            text=True,
        )
        for line in output.splitlines():
            if "Version:" in line:
                return line.split(":", 1)[1].strip()
        return output.splitlines()[0].strip()
    except Exception:
        return "unknown"


def get_dagmc_version(dagmc_dir: str) -> str:
    """Read DAGMC version from cmake config file."""
    if not dagmc_dir:
        return "unknown"
    config_file = Path(dagmc_dir) / "lib" / "cmake" / "dagmc" / "DAGMCConfigVersion.cmake"
    if config_file.exists():
        for line in config_file.read_text().splitlines():
            if "PACKAGE_VERSION" in line:
                return line.split('"')[1]
    return "unknown"


def get_moab_version(moab_dir: str) -> str:
    """Read MOAB version from pkgconfig file."""
    if not moab_dir:
        return "unknown"
    pc_file = Path(moab_dir) / "lib" / "pkgconfig" / "MOAB.pc"
    if pc_file.exists():
        for line in pc_file.read_text().splitlines():
            if line.startswith("Version:"):
                return line.split(":", 1)[1].strip()
    return "unknown"


def get_libmesh_version(libmesh_dir: str) -> str:
    """Get LibMesh version from libmesh-config."""
    try:
        out = subprocess.check_output(
            [Path(libmesh_dir) / "bin" / "libmesh-config", "--version"],
            stderr=subprocess.STDOUT,
            text=True
        ).strip()
        return out
    except Exception:
        return "unknown"


def get_ami_id() -> str | None:
    """Return the EC2 image (AMI) ID from instance metadata, or None off EC2."""
    base = "http://169.254.169.254/latest"
    try:
        req = urllib.request.Request(f"{base}/api/token", method="PUT", headers={
            "X-aws-ec2-metadata-token-ttl-seconds": "60"})
        with urllib.request.urlopen(req, timeout=2) as resp:
            token = resp.read().decode()
        req = urllib.request.Request(f"{base}/meta-data/ami-id", headers={
            "X-aws-ec2-metadata-token": token})
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.read().decode().strip() or None
    except Exception:
        return None


def get_suite_info(env=os.environ) -> dict:
    """Identify the benchmark setup that produced these results.

    The dashboard compares these between consecutive results to tell changes in
    the benchmark suite or machine image apart from changes in OpenMC.
    """
    commit = env.get("GITHUB_SHA")
    if not commit:
        try:
            commit = subprocess.check_output(
                ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
                stderr=subprocess.DEVNULL, text=True).strip()
        except Exception:
            commit = None
    run_id = env.get("GITHUB_RUN_ID")
    run_url = None
    if run_id and env.get("GITHUB_REPOSITORY"):
        server = env.get("GITHUB_SERVER_URL", "https://github.com")
        run_url = f"{server}/{env['GITHUB_REPOSITORY']}/actions/runs/{run_id}"
    return {
        "commit": commit,
        "run_id": int(run_id) if run_id else None,
        "run_attempt": int(env["GITHUB_RUN_ATTEMPT"]) if env.get("GITHUB_RUN_ATTEMPT") else None,
        "run_url": run_url,
        "ami_id": get_ami_id(),
        "kernel": platform.release(),
    }


def find_result_files(results_dir: Path, commit: str, since: float) -> list[Path]:
    """Return ASV result files for `commit` that were written at or after `since`.

    Matching on both the commit hash and modification time ensures that only
    results produced by the current run are selected, never historical files
    from the results repository.
    """
    matches = []
    for path in sorted(results_dir.glob("*.json")):
        if path.name == "machine.json" or path.stat().st_mtime < since:
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if data.get("commit_hash") == commit:
            matches.append(path)
    return matches


def add_selection_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--results-dir", required=True,
                        help="ASV results directory for a single machine.")
    parser.add_argument("--commit", required=True,
                        help="Full hash of the OpenMC commit benchmarked in this run.")
    parser.add_argument("--since", required=True, type=float,
                        help="Unix time at which the benchmark run started; older files are ignored.")


def inject(result_files: list[Path], metadata: dict) -> None:
    for result_file in result_files:
        try:
            data = json.loads(result_file.read_text())
            data["system_metadata"] = metadata
            result_file.write_text(json.dumps(data))
            print(f"Injected metadata into '{result_file}'")
        except Exception:
            print(f"Failed to add metadata to '{result_file}'", file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    add_selection_args(parser)
    parser.add_argument("--openmc-build-dir", default="",
                        help="Path (or glob) to the OpenMC CMake build directory.")
    parser.add_argument("--dagmc-dir", default=os.environ.get("DAGMC_INSTALL_DIR", ""),
                        help="DAGMC install directory (default: $DAGMC_INSTALL_DIR).")
    parser.add_argument("--moab-dir", default=os.environ.get("MOAB_INSTALL_DIR", ""),
                        help="MOAB install directory (default: $MOAB_INSTALL_DIR).")
    parser.add_argument("--libmesh-dir", default=os.environ.get("LIBMESH_INSTALL_DIR", ""),
                        help="LibMesh install directory (default: $LIBMESH_INSTALL_DIR).")
    args = parser.parse_args()

    result_files = find_result_files(Path(args.results_dir), args.commit, args.since)
    if not result_files:
        print(f"Warning: no results for {args.commit} from this run in "
              f"{args.results_dir}; not injecting metadata", file=sys.stderr)
        return

    metadata = {
        "build": {
            **get_compiler_info(),
            "config": get_openmc_build_config(args.openmc_build_dir),
            "dependencies": {
                "dagmc": get_dagmc_version(args.dagmc_dir),
                "libmesh": get_libmesh_version(args.libmesh_dir),
                "moab": get_moab_version(args.moab_dir),
                "mpi": get_mpi_version(),
            }
        },
        "environ": get_env_vars(),
        "benchmark_suite": get_suite_info(),
    }
    print("Metadata collected:")
    print(json.dumps(metadata, indent=2))

    inject(result_files, metadata)


if __name__ == "__main__":
    main()
