"""Computes delta-P (persistence) outputs for every (land_scenario, plantation_scenario)
combination. Replaces the old _run_no_plantation_deltap.py.

Must be run after 3_calculate_aohs.py (native baselines) and _run_plantation_aohs.py (the
per-combo AOH tifs this script's --current_path/--scenario_path arguments read from).

Reuses the same affected/unaffected species-season classification as _run_plantation_aohs.py
(via _plantation_species.species_needs_patch): "unaffected" species' AOH tifs are hardlink-
identical to the native run under every plantation scenario, so their delta-P result is
guaranteed identical too and is hardlinked rather than recomputed. --speciesdata is always the
species' ORIGINAL (unpatched) geojson - global_code_residents_pixel.py only reads it for
species metadata (id_no/assessment_id/season/elevation), habitat matching has already been
baked into the AOH tifs it's pointed at.

Only the 4 land-cover scenarios get a delta-P combo (current-vs-current is a degenerate,
meaningless transition); "current__{plantation_name}" is used as the fixed current-AOH
baseline and unsplit "pnv" as the fixed historic baseline for every combo.

Usage:
    python3 _run_plantation_deltap.py [--force] [--dry-run] [--limit N]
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
    args = parser.parse_args()

    with open(BASE / "scenarios.json", "r") as f:
        scenario_info = json.load(f)

    separator = scenario_info["separator"]
    native_codes = set(scenario_info["plantation_native_codes"])
    land_scenarios = list(scenario_info["land_scenarios"].keys())
    plantation_scenarios = scenario_info["plantation_scenarios"]

    aohs_root = YEAR_PATH / "aohs"
    deltap_root = YEAR_PATH / "deltap"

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

        affected = []
        unaffected = []
        for taxa, id_no, season, geojson_path in all_species_files:
            codes = ps.habitat_codes_from_full_code(ps.extract_full_habitat_code(geojson_path))
            if ps.species_needs_patch(id_no, season, codes, mode, subset, native_codes):
                affected.append((taxa, id_no, season, geojson_path))
            else:
                unaffected.append((taxa, id_no, season, geojson_path))
        print(f"[{plantation_name}] affected: {len(affected)}, unaffected: {len(unaffected)}")

        unaffected_by_taxa = {}
        for taxa, id_no, season, _ in unaffected:
            unaffected_by_taxa.setdefault(taxa, []).append((id_no, season))

        current_aoh_dir = aohs_root / ps.compose_scenario_name("current", plantation_name, separator)
        historic_aoh_dir = aohs_root / "pnv"

        batch_rows = []
        for land_scenario in land_scenarios:
            combo = ps.compose_scenario_name(land_scenario, plantation_name, separator)
            scenario_aoh_dir = aohs_root / combo

            old_deltap_dir = deltap_root / land_scenario / CURVE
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

            for taxa, id_no, season, geojson_path in affected:
                batch_rows.append([
                    geojson_path,
                    current_aoh_dir / taxa,
                    scenario_aoh_dir / taxa,
                    historic_aoh_dir / taxa,
                    CURVE,
                    new_deltap_dir / taxa,
                ])

        batch_csv_path = YEAR_PATH / f"persistencebatch_{plantation_name}.csv"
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
                -o {YEAR_PATH / f"persistencebatch_{plantation_name}.log"} \
                -c {batch_csv_path} \
                {venv_path}/bin/python3 \
                -- LIFE/deltap/global_code_residents_pixel.py
                    """
        subprocess.run(command, shell=True, check=True)

        for land_scenario in land_scenarios:
            combo = ps.compose_scenario_name(land_scenario, plantation_name, separator)
            sum_dir = YEAR_PATH / "deltap_sum" / combo / CURVE
            sum_dir.mkdir(parents=True, exist_ok=True)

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
            (YEAR_PATH / "deltap_final").mkdir(parents=True, exist_ok=True)
            LIFE.deltap.delta_p_scaled.delta_p_scaled_area(
                input_path=Path(str(sum_dir.resolve())),
                diff_area_map_path=YEAR_PATH / f"{land_scenario}_diff_area.tif",
                totals_path=deltap_root / combo / CURVE / "totals.csv",
                output_path=YEAR_PATH / "deltap_final" / f"scaled_{combo}_{CURVE}.tif",
            )


if __name__ == "__main__":
    main()
