"""Computes AOH outputs for every (base_scenario, plantation_scenario) combination.

Replaces the old, duplicated _run_no_plantation_aohs.py / _run_no_plantation_aohs_current.py.
Those scripts only ever implemented one plantation-species determination ("no species gets
plantation credit") by swapping the land-cover crosswalk - a mechanism that can only ever
*remove* plantation credit uniformly, never *add* it for a species that lacks the relevant
IUCN habitat code. This script instead patches each affected species' own effective
full_habitat_code (see _plantation_species.py), which supports all three plantation
scenarios declared in scenarios.json (no_plantation / subset_plantation / all_plantation)
via one shared mechanism, always using the standard, unmodified crosswalk.csv.

For each plantation_scenario, every species-season file is classified once as:
  - "affected":   its effective full_habitat_code differs from its native IUCN-derived
                  codes under this plantation scenario, so it needs a patched geojson
                  and a fresh aoh-calc run.
  - "unaffected": guaranteed identical to the native/baseline AOH output already computed
                  by 3_calculate_aohs.py, so its tif is hardlinked/copied instead.

This is looped over every base scenario: the 4 land-cover scenarios in scenarios.json,
plus "current" (today's real land cover, which has real plantation pixels) - both listed
under scenarios.json's plantation_baseline_scenarios/land_scenarios. "pnv" is left
untouched (potential natural vegetation has no plantation pixels by construction).

--resume picks up an interrupted run: affected species whose AOH .json already exists in
the combo dir are not recalculated (aoh-calc writes the .json last, on every exit path), and
existing species richness/endemism maps are not recalculated. Collation always reruns.

--scenario-set picks which scenarios.json block to run. Any set other than the default writes
its outputs to a subfolder of the year directory named after it (e.g. database_isolation/);
inputs and the native AOHs it links from always come from the year directory itself.

--plantation-weight W (default: scenarios.json's "plantation_weight", itself defaulting to 1.0)
scales plantation's habitat value: aoh-calc is pointed at a copy of the fractional habitat maps
whose plantation layer (lcc_1403.tif) is multiplied by W, for "current" and every land scenario.
A weight other than 1.0 writes to <set output root>/plantation_weight/w<W>/ and compares
against the unweighted (1.0) run of the same set rather than the native run: species with
plantation credit are recomputed, every other species is linked from the 1.0 run, which must
therefore be complete.

Usage:
    python3 _run_plantation_aohs.py [--scenario-set NAME] [--plantation-weight W] [--force] [--dry-run]
                                    [--limit N] [--resume]
"""
import argparse
import csv
import json
import subprocess
from pathlib import Path

import _plantation_species as ps

BASE = Path(__file__).parent
DATA_DIR = BASE / "data"
YEAR = "2010"
YEAR_PATH = DATA_DIR / "data_dirs" / YEAR
SPECIES_INFO_DIR = DATA_DIR / "inputs" / "species-info"
CROSSWALK_PATH = DATA_DIR / "inputs" / "crosswalk.csv"

TAXAS = ["MAMMALIA", "AVES", "REPTILIA", "AMPHIBIA"]

multithread = 24
venv_path = "/maps/tsb42/plantation_life/.venv"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", "-f", action="store_true",
                         help="Force overwrite/rerun even if combo outputs already exist")
    parser.add_argument("--dry-run", action="store_true",
                         help="Print what would be done without writing/running anything")
    parser.add_argument("--limit", type=int, default=None,
                         help="Cap the number of affected/unaffected species per taxa (for staged testing)")
    parser.add_argument("--resume", action="store_true",
                         help="Skip AOHs and predictor maps that already exist from an interrupted run")
    parser.add_argument("--scenario-set", default=ps.DEFAULT_SCENARIO_SET,
                         help="scenarios.json key holding the plantation scenarios to run")
    parser.add_argument("--plantation-weight", type=float, default=None,
                         help="Scale plantation habitat by this weight in (0, 1] (default: scenarios.json plantation_weight)")
    args = parser.parse_args()

    with open(BASE / "scenarios.json", "r") as f:
        scenario_info = json.load(f)

    separator = scenario_info["separator"]
    native_codes = set(scenario_info["plantation_native_codes"])
    artificial_parent_code = scenario_info["artificial_parent_code"]
    plantation_code = "14.3"

    base_scenarios = scenario_info["plantation_baseline_scenarios"] + list(scenario_info["land_scenarios"].keys())
    plantation_scenarios = scenario_info[args.scenario_set]

    weight = ps.load_plantation_weight(scenario_info, args.plantation_weight)
    weighted = ps.is_weighted(weight)
    print(f"Plantation weight: {ps.format_weight(weight)}")

    habitats_root = ps.weighted_habitat_root(YEAR_PATH, weight)
    native_aohs_root = YEAR_PATH / "aohs"
    out_root = ps.resolve_output_root(YEAR_PATH, args.scenario_set, weight)
    # Weighted runs link unchanged species from the unweighted run of the same set.
    ref_root = ps.resolve_output_root(YEAR_PATH, args.scenario_set)
    aohs_root = out_root / "aohs"
    patched_root = out_root / "species_patched"
    predictors_dir = out_root / "predictors"

    if weighted:
        for base_scenario in base_scenarios:
            src_dir = YEAR_PATH / "habitat_maps" / base_scenario
            dst_dir = habitats_root / base_scenario
            if args.dry_run:
                print(f"[{base_scenario}] would build weighted habitat maps in {dst_dir}")
            elif ps.make_weighted_habitat_maps(src_dir, dst_dir, weight):
                print(f"[{base_scenario}] built weighted habitat maps in {dst_dir}")
            else:
                print(f"[{base_scenario}] weighted habitat maps already exist in {dst_dir}")

    all_species_files = ps.get_species_files(SPECIES_INFO_DIR, TAXAS)
    if args.limit:
        by_taxa = {}
        for entry in all_species_files:
            by_taxa.setdefault(entry[0], []).append(entry)
        all_species_files = [entry for taxa in TAXAS for entry in by_taxa.get(taxa, [])[: args.limit]]
    print(f"Total species-season files: {len(all_species_files)}")

    artificial_sibling_codes = ps.load_artificial_sibling_codes(CROSSWALK_PATH, plantation_code, artificial_parent_code)

    for plantation_name, plantation_cfg in plantation_scenarios.items():
        combo_names = [ps.compose_scenario_name(b, plantation_name, separator) for b in base_scenarios]
        combo_csvs_exist = all((aohs_root / f"{c}.csv").exists() for c in combo_names)
        if combo_csvs_exist and not args.force:
            print(f"[{plantation_name}] all combo outputs already exist - skipping (use --force to rerun)")
            continue

        if weighted:
            missing_refs = [c for c in combo_names if not (ref_root / "aohs" / f"{c}.csv").exists()]
            if missing_refs:
                raise SystemExit(
                    f"[{plantation_name}] the unweighted run this weighted run links from is incomplete - "
                    f"missing {[str(ref_root / 'aohs' / f'{c}.csv') for c in missing_refs]}"
                )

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
            print(f"[{plantation_name}] loaded {len(subset)} species from {csv_cfg['path']}")

        affected = []
        unaffected = []
        for taxa, id_no, season, geojson_path in all_species_files:
            codes = ps.habitat_codes_from_full_code(ps.extract_full_habitat_code(geojson_path))
            if ps.species_needs_recompute(id_no, season, codes, mode, subset, native_codes, weighted):
                affected.append((taxa, id_no, season, geojson_path, codes))
            else:
                unaffected.append((taxa, id_no, season, geojson_path))
        print(f"[{plantation_name}] affected: {len(affected)}, unaffected: {len(unaffected)}")

        # Patch each affected species' geojson once per plantation scenario - reused
        # across every base scenario below, since the patched habitat codes don't
        # depend on which land-cover raster it's run against. In a weighted run some
        # affected species keep their native codes (they're recomputed only because
        # their plantation habitat is scaled) and use their original geojson.
        patched_paths = {}
        for taxa, id_no, season, geojson_path, codes in affected:
            if not ps.species_needs_patch(id_no, season, codes, mode, subset, native_codes):
                continue
            wants = ps.determine_plantation_credit(id_no, season, codes, mode, subset, native_codes)
            new_code = ps.patch_full_habitat_code(
                codes, wants, plantation_code, artificial_parent_code, artificial_sibling_codes
            )
            dst = patched_root / plantation_name / taxa / geojson_path.name
            patched_paths[(taxa, id_no, season)] = dst
            if not args.dry_run:
                ps.write_patched_geojson(geojson_path, dst, new_code)

        unaffected_by_taxa = {}
        for taxa, id_no, season, _ in unaffected:
            unaffected_by_taxa.setdefault(taxa, []).append((id_no, season))

        batch_rows = []
        for base_scenario in base_scenarios:
            combo = ps.compose_scenario_name(base_scenario, plantation_name, separator)
            new_scenario_dir = aohs_root / combo
            old_scenario_dir = ref_root / "aohs" / combo if weighted else native_aohs_root / base_scenario
            if not args.dry_run:
                for taxa in TAXAS:
                    (new_scenario_dir / taxa).mkdir(parents=True, exist_ok=True)

            linked = 0
            for taxa in TAXAS:
                old_taxa_dir = old_scenario_dir / taxa
                new_taxa_dir = new_scenario_dir / taxa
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
            print(f"[{combo}] would link/copy {linked} files for unaffected species" if args.dry_run
                  else f"[{combo}] linked/copied {linked} files for unaffected species")

            habitat_maps_path = habitats_root / base_scenario
            done_index = {}
            if args.resume:
                done_index = {taxa: ps.index_outputs_by_id_season(new_scenario_dir / taxa) for taxa in TAXAS}
            resumed = 0
            for taxa, id_no, season, geojson_path, _codes in affected:
                if any(f.endswith(".json") for f in done_index.get(taxa, {}).get((id_no, season), [])):
                    resumed += 1
                    continue
                batch_rows.append([
                    habitat_maps_path,
                    DATA_DIR / "inputs" / "elevation-max.tif",
                    DATA_DIR / "inputs" / "elevation-min.tif",
                    CROSSWALK_PATH,
                    patched_paths.get((taxa, id_no, season), geojson_path),
                    new_scenario_dir / taxa,
                ])
            if args.resume:
                print(f"[{combo}] resume: {resumed} of {len(affected)} affected species already done")

        batch_csv_path = out_root / f"aohbatch_{plantation_name}.csv"
        print(f"[{plantation_name}] {'would write' if args.dry_run else 'writing'} {batch_csv_path} with {len(batch_rows)} rows")
        if not args.dry_run:
            with open(batch_csv_path, "w", newline="") as f:
                writer = csv.writer(f)
                writer.writerow([
                    "--fractional_habitats", "--elevation-max", "--elevation-min",
                    "--crosswalk", "--speciesdata", "--output",
                ])
                writer.writerows(batch_rows)

            if batch_rows:
                print(f"Calculating AOHs for {plantation_name}...")
                command = f"""littlejohn \
                            -j {multithread} \
                            -o {out_root / f"aohbatch_{plantation_name}.log"} \
                            -c {batch_csv_path} {venv_path}/bin/aoh-calc \
                            -- --force-habitat \
                            --pixel-area
                            """
                subprocess.run(command, shell=True, check=True)
            else:
                print(f"[{plantation_name}] no AOHs left to calculate")

            if weighted:
                # Fail before collating if any aoh-calc job died (e.g. killed at the memory cap).
                keys_by_taxa = {}
                for taxa, id_no, season, _ in all_species_files:
                    keys_by_taxa.setdefault(taxa, set()).add((id_no, season))
                gaps = []
                for base_scenario in base_scenarios:
                    combo = ps.compose_scenario_name(base_scenario, plantation_name, separator)
                    for taxa in TAXAS:
                        for suffix in (".json", ".tif"):
                            missing = ps.missing_outputs(
                                ref_root / "aohs" / combo / taxa, aohs_root / combo / taxa,
                                keys_by_taxa.get(taxa, set()), suffix)
                            if missing:
                                gaps.append(f"{combo}/{taxa}: {len(missing)} missing {suffix} (e.g. {sorted(missing)[:3]})")
                if gaps:
                    raise SystemExit(
                        f"[{plantation_name}] AOH outputs incomplete vs the unweighted run - rerun with --resume --force:\n  "
                        + "\n  ".join(gaps))
                print(f"[{plantation_name}] AOH outputs complete: every species in the unweighted run has its output")

            predictors_dir.mkdir(parents=True, exist_ok=True)
            for base_scenario in base_scenarios:
                combo = ps.compose_scenario_name(base_scenario, plantation_name, separator)
                new_scenario_dir = aohs_root / combo
                derived = [
                    (ref_root / "aohs" / f"{combo}.csv", aohs_root / f"{combo}.csv"),
                    (ref_root / "predictors" / f"{combo}_species_richness.tif", predictors_dir / f"{combo}_species_richness.tif"),
                    (ref_root / "predictors" / f"{combo}_endemism.tif", predictors_dir / f"{combo}_endemism.tif"),
                ]
                if weighted and not affected:
                    # Every AOH is a link to the unweighted run, so its collated CSV and
                    # predictor maps are identical too - link them rather than recompute.
                    for src, dst in derived:
                        if not dst.exists():
                            ps.link_or_copy(src, dst)
                    print(f"[{combo}] no species affected by the weight - linked CSV and predictors from {ref_root}")
                    continue
                if weighted:
                    # Never write through a link into the unweighted run's files.
                    for src, dst in derived:
                        if dst.exists() and src.exists() and ps.is_inherited(src, dst):
                            dst.unlink()

                print(f"Collating results {combo}...")
                subprocess.run(
                    f"""aoh-collate-data --aoh_results {new_scenario_dir} --output {aohs_root / f"{combo}.csv"}""",
                    shell=True, check=True,
                )

                print(f"Calculating predictors for {combo}...")
                richness_path = predictors_dir / f"{combo}_species_richness.tif"
                endemism_path = predictors_dir / f"{combo}_endemism.tif"
                if args.resume and richness_path.exists():
                    print(f"[{combo}] resume: {richness_path.name} exists - skipping")
                else:
                    subprocess.run(
                        f"""aoh-species-richness -j {multithread} --aohs_folder {new_scenario_dir} --output {richness_path}""",
                        shell=True, check=True,
                    )
                if args.resume and endemism_path.exists():
                    print(f"[{combo}] resume: {endemism_path.name} exists - skipping")
                else:
                    subprocess.run(
                        f"""aoh-endemism -j {multithread} --aohs_folder {new_scenario_dir} --species_richness {richness_path} """
                        f"""--output {endemism_path}""",
                        shell=True, check=True,
                    )


if __name__ == "__main__":
    main()
