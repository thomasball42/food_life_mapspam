"""Computes delta-P (persistence) outputs for every (land_scenario, plantation_scenario)
combination. Replaces the old _run_no_plantation_deltap.py.

Must be run after 3_calculate_aohs.py (native baselines) and _run_plantation_aohs.py (the
per-combo AOH tifs this script's --current_path/--scenario_path arguments read from).

Reuses the same per-season determination as _run_plantation_aohs.py (via
_plantation_species.species_needs_patch), then groups migratory seasons: their delta-P is
written once, under NONBREEDING, from both seasons' AOHs, so it is recomputed if either season
changed (see _plantation_species.split_for_deltap). "Unaffected" species' AOH tifs are hardlink-
identical to the native run, so their delta-P result is identical too and is hardlinked rather
than recomputed. --speciesdata is always the
species' ORIGINAL (unpatched) geojson - global_code_residents_pixel.py only reads it for
species metadata (id_no/assessment_id/season/elevation), habitat matching has already been
baked into the AOH tifs it's pointed at.

Only the 4 land-cover scenarios get a delta-P combo (current-vs-current is a degenerate,
meaningless transition); "current__{plantation_name}" is used as the fixed current-AOH
baseline and unsplit "pnv" as the fixed historic baseline for every combo.

--scenario-set picks which scenarios.json block to run, as in _run_plantation_aohs.py. --only
restricts the run to the named scenarios. --resume keeps affected outputs that have already been
recomputed (any still linked to the native run are always unlinked and recomputed).

--plantation-weight W works as in _run_plantation_aohs.py, which must already have been run at
the same weight: outputs go to <set output root>/plantation_weight/w<W>/, species with plantation
credit are recomputed against the weighted AOHs, and every other species' delta-P is linked from
the unweighted (1.0) run of the same set. The historic baseline stays the native "pnv" AOHs, which
contain no plantation.

Usage:
    python3 _run_plantation_deltap.py [--scenario-set NAME] [--plantation-weight W] [--only NAME ...]
                                      [--force] [--dry-run] [--limit N] [--resume]
"""
import argparse
import json
from pathlib import Path

import pandas as pd

import _plantation_species as ps
import LIFE.utils.raster_sum
import LIFE.utils.species_totals
import LIFE.deltap.delta_p_scaled
import subprocess

BASE = Path(__file__).parent
DATA_DIR = BASE / "data"
YEAR = "2010"
YEAR_PATH = DATA_DIR / "data_dirs" / YEAR
SPECIES_INFO_DIR = DATA_DIR / "inputs" / "species-info"
CROSSWALK_PATH = DATA_DIR / "inputs" / "crosswalk.csv"
CURVE = "0.25"

TAXAS = ["AMPHIBIA", "AVES", "MAMMALIA", "REPTILIA"]

multithread = 16
venv_path = "/maps/tsb42/plantation_life/.venv"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", "-f", action="store_true",
                         help="Force overwrite/rerun even if combo outputs already exist")
    parser.add_argument("--dry-run", action="store_true",
                         help="Print what would be done without writing/running anything")
    parser.add_argument("--limit", type=int, default=None,
                         help="Cap the number of affected/unaffected species per taxa (for staged testing)")
    parser.add_argument("--scenario-set", default=ps.DEFAULT_SCENARIO_SET,
                         help="scenarios.json key holding the plantation scenarios to run")
    parser.add_argument("--only", nargs="+", default=None,
                         help="Only run these plantation scenarios from the scenario set")
    parser.add_argument("--resume", action="store_true",
                         help="Skip affected species whose delta-P has already been recomputed")
    parser.add_argument("--plantation-weight", type=float, default=None,
                         help="Scale plantation habitat by this weight in (0, 1] (default: scenarios.json plantation_weight)")
    args = parser.parse_args()

    with open(BASE / "scenarios.json", "r") as f:
        scenario_info = json.load(f)

    separator = scenario_info["separator"]
    native_codes = set(scenario_info["plantation_native_codes"])
    land_scenarios = list(scenario_info["land_scenarios"].keys())
    plantation_scenarios = scenario_info[args.scenario_set]
    if args.only:
        unknown = set(args.only) - set(plantation_scenarios)
        if unknown:
            parser.error(f"--only: not in {args.scenario_set}: {sorted(unknown)}")
        plantation_scenarios = {k: v for k, v in plantation_scenarios.items() if k in args.only}

    weight = ps.load_plantation_weight(scenario_info, args.plantation_weight)
    weighted = ps.is_weighted(weight)
    print(f"Plantation weight: {ps.format_weight(weight)}")

    native_aohs_root = YEAR_PATH / "aohs"
    native_deltap_root = YEAR_PATH / "deltap"
    out_root = ps.resolve_output_root(YEAR_PATH, args.scenario_set, weight)
    # Weighted runs link unchanged species from the unweighted run of the same set.
    ref_root = ps.resolve_output_root(YEAR_PATH, args.scenario_set)
    aohs_root = out_root / "aohs"
    deltap_root = out_root / "deltap"

    all_species_files = ps.get_species_files(SPECIES_INFO_DIR, TAXAS)
    if args.limit:
        by_taxa = {}
        for entry in all_species_files:
            by_taxa.setdefault(entry[0], []).append(entry)
        all_species_files = [entry for taxa in TAXAS for entry in by_taxa.get(taxa, [])[: args.limit]]
    print(f"Total species-season files: {len(all_species_files)}")

    for plantation_name, plantation_cfg in plantation_scenarios.items():
        combo_names = [ps.compose_scenario_name(ls, plantation_name, separator) for ls in land_scenarios]
        combo_totals_exist = all(
            (deltap_root / combo / CURVE / "totals.csv").exists() for combo in combo_names
        )
        if combo_totals_exist and not args.force:
            print(f"[{plantation_name}] all delta-P combo outputs already exist - skipping (use --force to rerun)")
            continue

        if weighted:
            missing_refs = [
                str(ref_root / "deltap" / c / CURVE / "totals.csv") for c in combo_names
                if not (ref_root / "deltap" / c / CURVE / "totals.csv").exists()
            ]
            missing_aohs = [
                str(aohs_root / f"{c}.csv")
                for c in [ps.compose_scenario_name("current", plantation_name, separator), *combo_names]
                if not (aohs_root / f"{c}.csv").exists()
            ]
            if missing_refs or missing_aohs:
                message = (
                    f"[{plantation_name}] weighted run prerequisites missing - unweighted delta-P: {missing_refs}, "
                    f"weighted AOHs (run _run_plantation_aohs.py at this weight first): {missing_aohs}"
                )
                if not args.dry_run:
                    raise SystemExit(message)
                print(f"WARNING (dry run continues): {message}")

        mode = plantation_cfg["mode"]
        subset = None
        if "species_csv" in plantation_cfg:
            csv_cfg = plantation_cfg["species_csv"]
            subset = ps.load_plantation_species_csv(
                csv_path=BASE / csv_cfg["path"],
                id_column=csv_cfg["id_column"],
                id_type=csv_cfg["id_type"],
                flag_columns=csv_cfg["flag_columns"],
                yes_values=csv_cfg["yes_values"],
                season_column=csv_cfg.get("season_column"),
                name_column=csv_cfg.get("name_column"),
                name_to_id=ps.load_name_to_id(SPECIES_INFO_DIR, TAXAS),
            )

        changed = set()
        for taxa, id_no, season, geojson_path in all_species_files:
            codes = ps.habitat_codes_from_full_code(ps.extract_full_habitat_code(geojson_path))
            if ps.species_needs_recompute(id_no, season, codes, mode, subset, native_codes, weighted):
                changed.add((taxa, id_no, season))
        affected, unaffected = ps.split_for_deltap(all_species_files, changed)
        print(f"[{plantation_name}] affected: {len(affected)}, unaffected: {len(unaffected)}")

        unaffected_by_taxa = {}
        for taxa, id_no, season, _ in unaffected:
            unaffected_by_taxa.setdefault(taxa, []).append((id_no, season))

        current_aoh_dir = aohs_root / ps.compose_scenario_name("current", plantation_name, separator)
        historic_aoh_dir = native_aohs_root / "pnv"

        affected_by_taxa = {}
        for taxa, id_no, season, _ in affected:
            affected_by_taxa.setdefault(taxa, set()).add((id_no, season))

        batch_rows = []
        for land_scenario in land_scenarios:
            combo = ps.compose_scenario_name(land_scenario, plantation_name, separator)
            scenario_aoh_dir = aohs_root / combo

            # Link source for unaffected species, and the reference find_inherited_outputs
            # checks against so a recompute never writes through a link into it.
            old_deltap_dir = (ref_root / "deltap" / combo / CURVE) if weighted else (native_deltap_root / land_scenario / CURVE)
            new_deltap_dir = deltap_root / combo / CURVE
            if not args.dry_run:
                for taxa in TAXAS:
                    (new_deltap_dir / taxa).mkdir(parents=True, exist_ok=True)

            linked = 0
            for taxa in TAXAS:
                old_taxa_dir = old_deltap_dir / taxa
                new_taxa_dir = new_deltap_dir / taxa
                output_index = ps.index_outputs_by_id_season(old_taxa_dir)
                for id_no, season in unaffected_by_taxa.get(taxa, []):
                    for filename in output_index.get((id_no, season), []):
                        src = old_taxa_dir / filename
                        dst = new_taxa_dir / filename
                        if args.dry_run:
                            linked += 1
                        elif not dst.exists():
                            ps.link_or_copy(src, dst)
                            linked += 1
            print(f"[{combo}] {'would link/copy' if args.dry_run else 'linked/copied'} {linked} delta-P files for unaffected species")

            stale = []
            for taxa in TAXAS:
                stale += ps.find_inherited_outputs(
                    old_deltap_dir / taxa, new_deltap_dir / taxa, affected_by_taxa.get(taxa, set()))
            if not args.dry_run:
                for path in stale:
                    path.unlink()
            print(f"[{combo}] {'would unlink' if args.dry_run else 'unlinked'} {len(stale)} stale native delta-P files")

            stale_paths = set(stale)
            done = set()
            if args.resume:
                for taxa in TAXAS:
                    for (id_no, season), names in ps.index_outputs_by_id_season(new_deltap_dir / taxa).items():
                        if any(n.endswith(".tif") and new_deltap_dir / taxa / n not in stale_paths for n in names):
                            done.add((taxa, id_no, season))
            resumed = 0
            for taxa, id_no, season, geojson_path in affected:
                if (taxa, id_no, season) in done:
                    resumed += 1
                    continue
                batch_rows.append([
                    geojson_path,
                    current_aoh_dir / taxa,
                    scenario_aoh_dir / taxa,
                    historic_aoh_dir / taxa,
                    CURVE,
                    new_deltap_dir / taxa,
                ])
            if args.resume:
                print(f"[{combo}] resume: {resumed} of {len(affected)} affected species already done")

        batch_csv_path = out_root / f"persistencebatch_{plantation_name}.csv"
        print(f"[{plantation_name}] {'would write' if args.dry_run else 'writing'} {batch_csv_path} with {len(batch_rows)} rows")
        if args.dry_run:
            continue

        df = pd.DataFrame(batch_rows, columns=[
            "--speciesdata", "--current_path", "--scenario_path",
            "--historic_path", "--z", "--output_path",
        ])
        df.to_csv(batch_csv_path, index=False)

        command = f"""
                littlejohn -j {multithread} \
                -o {out_root / f"persistencebatch_{plantation_name}.log"} \
                -c {batch_csv_path} \
                {venv_path}/bin/python3 \
                -- LIFE/deltap/global_code_residents_pixel.py
                    """
        if batch_rows:
            subprocess.run(command, shell=True, check=True)
        else:
            print(f"[{plantation_name}] no delta-P left to calculate")

        if weighted:
            # Fail before summing if any delta-P job died (e.g. killed at the memory cap).
            keys_by_taxa = {}
            for taxa, id_no, season, _ in affected + unaffected:
                keys_by_taxa.setdefault(taxa, set()).add((id_no, season))
            gaps = []
            for land_scenario in land_scenarios:
                combo = ps.compose_scenario_name(land_scenario, plantation_name, separator)
                for taxa in TAXAS:
                    missing = ps.missing_outputs(
                        ref_root / "deltap" / combo / CURVE / taxa, deltap_root / combo / CURVE / taxa,
                        keys_by_taxa.get(taxa, set()), ".tif")
                    if missing:
                        gaps.append(f"{combo}/{taxa}: {len(missing)} missing (e.g. {sorted(missing)[:3]})")
            if gaps:
                raise SystemExit(
                    f"[{plantation_name}] delta-P outputs incomplete vs the unweighted run - rerun with --resume --force:\n  "
                    + "\n  ".join(gaps))
            print(f"[{plantation_name}] delta-P outputs complete: every species in the unweighted run has its output")

        for land_scenario in land_scenarios:
            combo = ps.compose_scenario_name(land_scenario, plantation_name, separator)
            sum_dir = out_root / "deltap_sum" / combo / CURVE
            sum_dir.mkdir(parents=True, exist_ok=True)
            (out_root / "deltap_final").mkdir(parents=True, exist_ok=True)

            final_name = f"scaled_{combo}_{CURVE}.tif"
            derived = [
                (ref_root / "deltap_sum" / combo / CURVE / f"{taxa}.tif", sum_dir / f"{taxa}.tif") for taxa in TAXAS
            ] + [
                (ref_root / "deltap" / combo / CURVE / "totals.csv", deltap_root / combo / CURVE / "totals.csv"),
                (ref_root / "deltap_final" / final_name, out_root / "deltap_final" / final_name),
            ]
            if weighted and not affected:
                # Every species' delta-P is a link to the unweighted run, so the sums,
                # totals and scaled map are identical too - link them rather than recompute.
                for src, dst in derived:
                    if not dst.exists():
                        ps.link_or_copy(src, dst)
                print(f"[{combo}] no species affected by the weight - linked sums, totals and scaled map from {ref_root}")
                continue
            if weighted:
                # Never write through a link into the unweighted run's files.
                for src, dst in derived:
                    if dst.exists() and src.exists() and ps.is_inherited(src, dst):
                        dst.unlink()

            for taxa in TAXAS:
                print(f"Collating delta P results for {taxa} ({combo})...")
                LIFE.utils.raster_sum.raster_sum(
                    images_dir=deltap_root / combo / CURVE / taxa,
                    output_filename=sum_dir / f"{taxa}.tif",
                    processes_count=multithread,
                )

            print(f"Calculating species totals ({combo})...")
            LIFE.utils.species_totals.species_totals(
                deltaps_path=deltap_root / combo / CURVE,
                output_path=deltap_root / combo / CURVE / "totals.csv",
            )

            print(f"Calculating scaled total delta P map ({combo})...")
            LIFE.deltap.delta_p_scaled.delta_p_scaled_area(
                input_path=Path(str(sum_dir.resolve())),
                diff_area_map_path=YEAR_PATH / f"{land_scenario}_diff_area.tif",
                totals_path=deltap_root / combo / CURVE / "totals.csv",
                output_path=out_root / "deltap_final" / final_name,
            )


if __name__ == "__main__":
    main()
