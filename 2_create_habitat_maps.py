"""creates habitat map for year of interest"""

import itertools
import json
import subprocess
import os
from pathlib import Path
from turtle import pd

from git import List
from pyparsing import Dict
import _build_spam_layer
from _utils import realign_geotiff_origin
from osgeo import gdal
from _aoh_habitat_process_mod import habitat_process

gdal.SetCacheMax(2 * 1024 * 1024 * 1024)

years = [   
            "2010", 
            # "2020"
            ]

multithread = 24
overwrite = False
data_dirs_path = "data/data_dirs"

def process_habitat(
    habitat_path,
    output_directory_path,
    pixel_scale=None,
    width_height=None,
    target_projection="EPSG:4326",
    process_count=None,

    realign=False,
    realign_tolerance=1e-6,
    exclude_str=None,
    realign_only = False,
):  
    if not realign_only:
        habitat_process(
            habitat_path=habitat_path,
            pixel_scale=pixel_scale,
            width_height=width_height,
            target_projection=target_projection,
            output_directory_path=output_directory_path,
            process_count=process_count,
        )

    if realign:
        all_files = []
        for path, subdirs, files in os.walk(output_directory_path):
            for name in files:
                all_files.append(os.path.join(path, name))

        habitat_files = [
            f for f in all_files
            if "lcc_" in f and ".tif" in f and (exclude_str is None or exclude_str not in f)
        ]

        for hab_file in habitat_files:
            realign_geotiff_origin(hab_file, tolerance=realign_tolerance)

    print("done.")

def main(data_dirs_path=data_dirs_path):

    # check if hab map exists
    if not os.path.isfile(os.path.join('data', 'habitat', "current", f'current_raw.tif')) or overwrite:
        print(f"Creating habitat map from Jung data...")
        import LIFE.prepare_layers.make_current_map
        os.makedirs(Path("data") / "habitat" / "current", exist_ok=True)
        LIFE.prepare_layers.make_current_map.make_current_map(
            jung_path = Path(os.path.join('data', 'inputs', 'habitat', 'jung_l2_raw.tif')),
            update_masks_path = None,
            crosswalk_path = Path(os.path.join('data', "inputs", 'crosswalk.csv')),
            output_path = Path(os.path.join('data', 'habitat', "current", 'current_raw.tif')),
            concurrency = int(multithread),
            show_progress = True,
        )
    else:
        print(f"Jung base habitat map exists - skipping creation")

    # process current habitat map - this is needed to build the food map later
    if not os.path.isfile(os.path.join('data', 'habitat', "current", 'lcc_1401.tif')) or not os.path.isfile(
        os.path.join('data', 'habitat', "current", 'lcc_1402.tif')):
        print(f"Running some aoh-processing..")
        
        process_habitat(
            habitat_path=Path(os.path.join('data', 'habitat', "current", 'current_raw.tif')),
            output_directory_path=Path(os.path.join('data', 'habitat', "current")),
            # pixel_scale=0.08333333333333333,
            width_height=(4320, 2160),
            target_projection="EPSG:4326",
            process_count=multithread,
            realign = True,
            realign_tolerance=1e-6,
            exclude_str=None
        )


    # process pnv habitat map 
    if not os.path.exists(os.path.join('data', 'habitat', 'pnv', 'lcc_100.tif')) or overwrite:
        os.makedirs(os.path.join('data', 'habitat', 'pnv'), exist_ok=True)
        print("Processing potential natural vegetation map...")

        process_habitat(
                        habitat_path=Path(os.path.join('data', 'inputs', 'habitat', 'pnv_raw.tif')),
                        output_directory_path=Path(os.path.join('data', 'habitat', 'pnv')),
                        # pixel_scale=0.08333333333333333,
                        width_height=(4320, 2160),
                        target_projection="EPSG:4326",
                        process_count=multithread,
                        realign = True,
                        realign_tolerance=1e-6,
                        exclude_str=None
                    )

    else:
        print(f"AOH-processed PNV map exists - skipping creation")

    # Generate an area scaling map
    if not os.path.isfile(os.path.join('data', "inputs", 'area-per-pixel.tif')) or overwrite:
        print("Generating area-per-pixel map...")
        command = f"""python3 ./prepare_layers/make_area_map.py --scale 0.083333333333333 --output {os.path.join("..", 'data', "inputs", 'area-per-pixel.tif')}"""
        subprocess.run(command, cwd= os.path.join(os.getcwd(), 'LIFE'), shell=True)
        print("done.")

    # prepare the modified 'current' map
    with open("data_index.json", 'r') as f:
        data_index = json.load(f)

    with open("scenarios.json", 'r') as f:
        scenario_info = json.load(f)

    for year in years:
        # construct the mapspam summed layer
        spam_year_file = os.path.join('data', 'food', "mapspam", f"mapspam_all_{year}.tif")
        if not os.path.isfile(spam_year_file) or overwrite:
            update_findex = True
            print(f"Summarising Mapspam layers for year {year}...", end=" ")
            _build_spam_layer.summarise_spam_layers(data_index.get(year, {}), year, spam_year_file)
            data_index[year]['mapspam_total_percentage'] = spam_year_file
            print("done.")
        else:
            print(f"Mapspam sum for year {year} exists - skipping creation")

        # check hyde projection exists
        hyde_prj_path = os.path.join('data', 'food', 'hyde', f'modified_grazing{year}AD.prj') 
        command = f"""echo 'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563,AUTHORITY["EPSG","7030"]],AUTHORITY["EPSG","6326"]],PRIMEM["Greenwich",0,AUTHORITY["EPSG","8901"]],UNIT["degree",0.0174532925199433,AUTHORITY["EPSG","9122"]],AXIS["Latitude",NORTH],AXIS["Longitude",EAST],AUTHORITY["EPSG","4326"]]' > {hyde_prj_path}"""
        subprocess.run(command, shell=True)

        # set up directories for scenarios
        year_dir = os.path.join('data', 'data_dirs', year)
        hab_maps_dir = os.path.join(year_dir, "habitat_maps")
        current_dir = os.path.join(hab_maps_dir, 'current')
        pnv_dir = os.path.join(hab_maps_dir, 'pnv')
        
        food_processing_dir = os.path.join(year_dir, "food_processing")

        dirs = [year_dir, current_dir, pnv_dir, food_processing_dir]
        for dir in dirs:
            if not os.path.isdir(dir):
                os.makedirs(dir, exist_ok=True)

        if not os.path.isfile(os.path.join(pnv_dir, "lcc_100.tif")) or overwrite:
            print(f"Copying processed PNV map to data dir for year {year}...")
            command = f"""cp {os.path.join('data', 'habitat', 'pnv', "*")} {os.path.join(pnv_dir)}"""
            subprocess.run(command, shell=True)
            print("done.")

        if not os.path.isfile(os.path.join(food_processing_dir, 'crop.tif')) or not os.path.isfile(os.path.join(food_processing_dir, 'pasture.tif')) or overwrite:
            print(f"Building GAEZ + HYDE layers for year {year}...", end=" ")
            # run this as a subprocess to avoid import problem
            command = f"""python3 ./prepare_layers/build_gaez_hyde.py --gaez {Path(os.path.join("..", 'data', 'food', "mapspam", f'mapspam_all_{year}.tif'))} \
                        --hyde {Path(os.path.join("..", 'data', 'food', 'hyde', f'modified_grazing{year}AD.asc'))} \
                        --output {Path(os.path.join("..", food_processing_dir))}"""
            subprocess.run(command, cwd = os.path.join(os.getcwd(), 'LIFE'),
                        shell=True)
            print("done.")
        else:
            print(f"crop.tif and pasture.tif layers for year {year} exist - skipping creation")

        # build diff rasters
        if not os.path.isfile(os.path.join(food_processing_dir, 'crop_diff.tif')) or not os.path.isfile(os.path.join(food_processing_dir, 'pasture_diff.tif')) or overwrite:
            print("Building difference rasters...")
            import LIFE.utils.raster_diff
            LIFE.utils.raster_diff.raster_diff(
                raster_a_path = Path(os.path.join(food_processing_dir, 'crop.tif')),
                raster_b_path = Path(os.path.join('data', 'habitat', "current", 'lcc_1401.tif')),
                output_path = Path(os.path.join(food_processing_dir, 'crop_diff.tif')),
            )
            LIFE.utils.raster_diff.raster_diff(
                raster_a_path = Path(os.path.join(food_processing_dir, 'pasture.tif')),
                raster_b_path = Path(os.path.join('data', 'habitat', "current", 'lcc_1402.tif')),
                output_path = Path(os.path.join(food_processing_dir, 'pasture_diff.tif')),
            )
            print("done.")
        else:
            print(f"Difference rasters for year {year} exist - skipping creation")
        
        # build food map
        if not os.path.isfile(os.path.join(year_dir, f'current_raw.tif')) or overwrite:
            print(f"Building food map for year {year}...", end=" ")
            import LIFE.prepare_layers.make_food_current_map
            LIFE.prepare_layers.make_food_current_map.make_food_current_map(
                current_lvl1_path = Path(os.path.join('data', 'habitat', "current", 'current_raw.tif')),
                pnv_path = Path(os.path.join("data", "inputs", "habitat", "pnv_raw.tif")),
                crop_adjustment_path = Path(os.path.join(food_processing_dir, 'crop_diff.tif')),
                pasture_adjustment_path = Path(os.path.join(food_processing_dir, 'pasture_diff.tif')),
                output_path = Path(os.path.join(year_dir, f'current_raw.tif')),
                processes_count = int(multithread),
                random_seed=42
            )
            print("done.")
        else:
            print(f"Food map for year {year} exists - skipping creation")

        if not os.path.isfile(os.path.join(current_dir, "lcc_1401.tif")) or overwrite:
            os.makedirs(current_dir, exist_ok=True)
            process_habitat(
                            habitat_path=Path(os.path.join(year_dir, 'current_raw.tif')),
                            pixel_scale=0.08333333333333333,
                            # width_height=(4320, 2160),
                            target_projection="EPSG:4326",
                            output_directory_path=Path(current_dir),
                            process_count=multithread,
                            realign = False,
                            realign_tolerance=1e-6,
                            exclude_str=None
                            )
        
        for scenario_name, scenario_data in scenario_info["land_scenarios"].items():

            scenario_dir = os.path.join(hab_maps_dir, scenario_name)
            scenario_codes_to_replace = scenario_data["kwargs"]["scenario_codes_to_replace"]
            scenario_code_to_become = scenario_data["kwargs"]["scenario_code_to_become"]
            
            if isinstance(scenario_code_to_become, int):
                if not os.path.isfile(os.path.join(year_dir, f'{scenario_name}.tif')) or overwrite:
                    print(f"Creating {scenario_name} habitat map for year {year}...")
                    import _make_scenario_map
                    _make_scenario_map.make_scenario_map(
                        current_path = Path(os.path.join(year_dir, 'current_raw.tif')),
                        output_path = Path(os.path.join(year_dir, f'{scenario_name}.tif')),
                        concurrency = int(multithread),
                        show_progress=True,
                        scenario_codes_to_replace = scenario_codes_to_replace,
                        scenario_code_to_become = scenario_code_to_become
                    )
                    print("done.")
                else:
                    print(f"Scenario map for {scenario_name} exists - skipping creation")

            elif isinstance(scenario_code_to_become, str) and scenario_code_to_become == "pnv":
                if not os.path.isfile(os.path.join(year_dir, f'{scenario_name}.tif')) or overwrite:
                    print(f"Creating {scenario_name} habitat map for year {year}...")
 
                    import _make_regen_scenario_map
                    _make_regen_scenario_map.make_restore_map(
                        pnv_path = Path(os.path.join('data', "inputs", 'habitat', 'pnv_raw.tif')),
                        current_path = Path(os.path.join(year_dir, 'current_raw.tif')),
                        crosswalk_path = Path(os.path.join('data', 'inputs', 'crosswalk.csv')),
                        output_path = Path(os.path.join(year_dir, f'{scenario_name}.tif')),
                        concurrency = int(multithread),
                        map_replacement_codes = scenario_codes_to_replace,
                        show_progress=True
                    )
                    print("done.")      
                else:
                    print(f"{scenario_name} map exists - skipping creation")

            if not os.path.isfile(os.path.join(scenario_dir, "lcc_1403.tif")) or overwrite:
                print(f"Running AOH processing on {scenario_name} habitat map for year {year}...")
                os.makedirs(scenario_dir, exist_ok=True)
                process_habitat(
                                habitat_path=Path(os.path.join(year_dir, f'{scenario_name}.tif')),
                                pixel_scale=0.08333333333333333,
                                # width_height=(4320, 2160),
                                target_projection="EPSG:4326",
                                output_directory_path=Path(scenario_dir),
                                process_count=multithread,
                                realign = False,
                                realign_tolerance=1e-6,
                                exclude_str=None
                                )
            else:
                print(f"AOH-processed {scenario_name} habitat map for year {year} exists - skipping creation")

            if not os.path.isfile(os.path.join(year_dir, f'{scenario_name}_diff_area.tif')) or overwrite:
                print(f"Creating {scenario_name} habitat difference map for year {year}...")
                import LIFE.prepare_layers.make_diff_map
                LIFE.prepare_layers.make_diff_map.make_diff_map(
                    current_path = Path(os.path.join(year_dir, 'current_raw.tif')),
                    scenario_path = Path(os.path.join(year_dir, f'{scenario_name}.tif')),
                    area_path = Path(os.path.join('data', "inputs", 'area-per-pixel.tif')),
                    pixel_scale = 0.083333333333333,
                    output_path = Path(os.path.join(year_dir, f'{scenario_name}_diff_area.tif')),
                    target_projection=None,
                    concurrency = int(multithread),
                    show_progress=True
                    )
                print("done.")
            else:   
                print(f"{scenario_name} habitat difference map for year {year} exists - skipping creation")

if __name__ == "__main__":
    main() 