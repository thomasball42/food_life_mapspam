"""Copies the scaled delta-P maps of a plantation-weight sweep into one folder, one
subfolder per weight:

    <dest>/w1.0/scaled_<land_scenario>__<plantation_scenario>_0.25.tif
    <dest>/w0.9/...

Each weight's maps are read from its run's deltap_final/ (see
_plantation_species.resolve_output_root: weight 1.0 is the existing unweighted run, other
weights live under plantation_weight/w<W>/). Every expected map (each land scenario x each
plantation scenario of the set) must exist for every weight, otherwise nothing is copied.
Files are real copies, not links, so the collected folder is independent of the run dirs.

Usage:
    python3 _collect_weighted_deltap.py [--scenario-set NAME] [--weights 1.0 0.9 ...] [--dest DIR] [--force]
"""
import argparse
import json
import shutil
from pathlib import Path

import _plantation_species as ps

BASE = Path(__file__).parent
YEAR = "2010"
YEAR_PATH = BASE / "data" / "data_dirs" / YEAR
CURVE = "0.25"
DEFAULT_DEST = BASE.parent / "outputs_shared" / "deltap_plantation_weight"
DEFAULT_WEIGHTS = [1.0, 0.9, 0.8, 0.7, 0.6]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario-set", default=ps.DEFAULT_SCENARIO_SET,
                        help="scenarios.json key holding the plantation scenarios that were run")
    parser.add_argument("--weights", type=float, nargs="+", default=DEFAULT_WEIGHTS,
                        help="Plantation weights to collect")
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST,
                        help="Folder to copy into (one w<W>/ subfolder per weight)")
    parser.add_argument("--force", "-f", action="store_true",
                        help="Overwrite maps already present in the destination")
    args = parser.parse_args()

    with open(BASE / "scenarios.json", "r") as f:
        scenario_info = json.load(f)
    separator = scenario_info["separator"]
    land_scenarios = list(scenario_info["land_scenarios"].keys())
    plantation_scenarios = list(scenario_info[args.scenario_set].keys())

    filenames = [
        f"scaled_{ps.compose_scenario_name(ls, pl, separator)}_{CURVE}.tif"
        for ls in land_scenarios for pl in plantation_scenarios
    ]

    plan = []
    missing = []
    for weight in args.weights:
        ps.load_plantation_weight({}, weight)  # validates the range
        src_dir = ps.resolve_output_root(YEAR_PATH, args.scenario_set, weight) / "deltap_final"
        dst_dir = args.dest / f"w{ps.format_weight(weight)}"
        for name in filenames:
            src = src_dir / name
            if not src.exists():
                missing.append(str(src))
            plan.append((src, dst_dir / name))
    if missing:
        raise SystemExit(f"{len(missing)} scaled delta-P map(s) missing, nothing copied:\n  " + "\n  ".join(missing))

    copied = skipped = 0
    for src, dst in plan:
        if dst.exists() and not args.force:
            skipped += 1
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst.unlink()
        shutil.copy2(src, dst)
        copied += 1
    print(f"Copied {copied} map(s) ({len(filenames)} per weight x {len(args.weights)} weights) into {args.dest}"
          + (f"; skipped {skipped} already present (use --force to overwrite)" if skipped else ""))


if __name__ == "__main__":
    main()
