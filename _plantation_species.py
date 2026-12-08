"""Shared plantation-credit determination and species-habitat patching logic.

Used by _run_plantation_aohs.py and _run_plantation_deltap.py to decide, per
species-season and per plantation scenario, whether that species-season should
be treated as benefiting from plantation land cover (IUCN habitat code 14.3),
and to produce a patched copy of its GeoJSON when that decision differs from
the species' native, IUCN-derived habitat codes.

aoh-calc reads a species' habitat list only from the full_habitat_code
property of its --speciesdata GeoJSON (there is no CLI override), so granting
plantation credit to a species that lacks the code requires patching that
property in a modified copy of the file - swapping the land-cover crosswalk
can only ever remove credit uniformly, never add it per species.
"""
import csv
import json
import os
import re
import shutil
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import pandas as pd

HABITAT_CODE_RE = re.compile(r'"full_habitat_code"\s*:\s*"([^"]*)"')
IUCN_URL_RE = re.compile(r"iucnredlist\.org/species/(\d+)/(\d+)")
FILENAME_RE = re.compile(r"^(\d+)_(\w+)\.geojson$")
OUTPUT_FILENAME_RE = re.compile(r"^aoh_T(\d+)A\d+_(\w+)\.")

DEFAULT_SCENARIO_SET = "plantation_scenarios"

# Land-cover value that IUCN habitat code 14.3 (plantation) maps to in crosswalk.csv, and
# the value the *_PL land scenarios convert pixels to. Its fractional habitat layer
# (lcc_1403.tif) is the one scaled by the plantation weight.
PLANTATION_LCC_VALUE = 1403
DEFAULT_PLANTATION_WEIGHT = 1.0


def compose_scenario_name(base_scenario: str, plantation_scenario: str, separator: str = "__") -> str:
    return f"{base_scenario}{separator}{plantation_scenario}"


def extract_full_habitat_code(geojson_path: Path) -> Optional[str]:
    """Fast regex extraction of full_habitat_code without a full JSON/geopandas parse."""
    text = geojson_path.read_text()
    m = HABITAT_CODE_RE.search(text)
    return m.group(1) if m else None


def habitat_codes_from_full_code(full_habitat_code: Optional[str]) -> Set[str]:
    return set(full_habitat_code.split("|")) if full_habitat_code else set()


def has_native_plantation_code(codes: Set[str], native_codes: Set[str]) -> bool:
    return bool(codes & native_codes)


def parse_iucn_url(url: str) -> Tuple[int, int]:
    """Parses e.g. 'https://www.iucnredlist.org/species/22704421/253971857' -> (22704421, 253971857)."""
    m = IUCN_URL_RE.search(str(url))
    if not m:
        raise ValueError(f"Could not parse IUCN id_no/assessment_id from url: {url!r}")
    return int(m.group(1)), int(m.group(2))


def load_name_to_id(species_info_dir: Path, taxas: List[str]) -> Dict[str, str]:
    """Builds {lowercased scientific_name: id_no} from each taxa's species-info report.csv,
    used to resolve plantation-CSV rows that name a species but carry no IUCN url.
    """
    name_to_id: Dict[str, str] = {}
    for taxa in taxas:
        report = pd.read_csv(species_info_dir / taxa / "current" / "report.csv")
        for name, id_no in zip(report["scientific_name"], report["id_no"]):
            name_to_id[str(name).strip().lower()] = str(id_no)
    return name_to_id


def load_plantation_species_csv(
    csv_path: Path,
    id_column: str,
    id_type: str,
    flag_columns: List[str],
    yes_values,
    season_column: Optional[str] = None,
    name_column: Optional[str] = None,
    name_to_id: Optional[Dict[str, str]] = None,
) -> Dict[str, Optional[Set[str]]]:
    """Loads the external plantation-use CSV into {id_no: seasons_or_None}.

    Only rows where ANY of flag_columns matches yes_values are included. Rows whose
    id_column can't be parsed (e.g. DIVERT/GAPS species with no IUCN url) fall back to
    looking up name_column in name_to_id, when both are given.

    id_no maps to None (species-level, applies to all seasons) when season_column is not
    configured/present or the species' season is blank, or to the set of flagged seasons
    otherwise. Matching against the species-info corpus is by id_no only - it is the
    stable IUCN taxon identifier, unlike assessment_id which can change across
    reassessments.
    """
    # The free-text columns contain stray non-UTF-8 bytes; none of the columns read here do.
    df = pd.read_csv(csv_path, encoding_errors="replace")

    have_season_column = bool(season_column) and season_column in df.columns
    required = [id_column, *flag_columns]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(
            f"Missing expected column(s) {missing} in {csv_path}; "
            f"columns found: {list(df.columns)}"
        )

    yes_set = {str(v).strip().lower() for v in yes_values}
    flags = df[flag_columns].apply(lambda col: col.astype(str).str.strip().str.lower())
    df = df[flags.isin(yes_set).any(axis=1)]

    if id_type == "iucn_url":
        id_nos = []
        for url in df[id_column]:
            try:
                id_no, _assessment_id = parse_iucn_url(url)
            except ValueError:
                id_nos.append(None)
                continue
            id_nos.append(str(id_no))
    elif id_type == "id_no":
        id_nos = list(df[id_column].astype(str))
    else:
        raise ValueError(f"Unrecognized id_type: {id_type!r} (expected 'iucn_url' or 'id_no')")

    n_by_id = sum(i is not None for i in id_nos)
    unmatched = []
    if name_column and name_to_id is not None:
        for i, name in enumerate(df[name_column]):
            if id_nos[i] is None:
                id_nos[i] = name_to_id.get(str(name).strip().lower())
                if id_nos[i] is None:
                    unmatched.append(name)
    n_by_name = sum(i is not None for i in id_nos) - n_by_id
    print(
        f"[_plantation_species] {csv_path}: {len(id_nos)} flagged rows - {n_by_id} matched by id, "
        f"{n_by_name} by name, {len(id_nos) - n_by_id - n_by_name} unmatched"
        + (f" (e.g. {unmatched[:5]})" if unmatched else "")
    )

    df = df.assign(_id_no=id_nos)
    df = df[df["_id_no"].notna()]

    result: Dict[str, Optional[Set[str]]] = {}
    if have_season_column:
        for id_no, group in df.groupby("_id_no"):
            seasons = group[season_column]
            # A blank season (the name-only DIVERT/GAPS rows) means the flag applies to every season.
            result[id_no] = None if seasons.isna().any() else set(seasons.astype(str))
    else:
        for id_no in df["_id_no"]:
            result[id_no] = None

    return result


def determine_plantation_credit(
    id_no: str,
    season: Optional[str],
    codes: Set[str],
    mode: str,
    subset: Optional[Dict[str, Optional[Set[str]]]],
    native_codes: Set[str],
) -> bool:
    """Single source of truth for whether a species-season gets plantation credit.

    mode == "none"   -> never.
    mode == "subset" -> only if in the external CSV's 'yes' subset (season-matched
                        if the subset entry is season-specific).
    mode == "union"  -> native IUCN code OR in the subset (superset of native).
    """
    if mode == "none":
        return False

    in_subset = False
    if subset is not None and id_no in subset:
        seasons = subset[id_no]
        in_subset = seasons is None or season in seasons

    if mode == "subset":
        return in_subset
    if mode == "union":
        return has_native_plantation_code(codes, native_codes) or in_subset

    raise ValueError(f"Unrecognized plantation mode: {mode!r}")


def species_needs_patch(
    id_no: str,
    season: Optional[str],
    codes: Set[str],
    mode: str,
    subset: Optional[Dict[str, Optional[Set[str]]]],
    native_codes: Set[str],
) -> bool:
    """True iff this scenario's determination differs from the species' native codes,
    i.e. its AOH would actually change and it needs a patched geojson + recompute.
    """
    native = has_native_plantation_code(codes, native_codes)
    wants = determine_plantation_credit(id_no, season, codes, mode, subset, native_codes)
    return native != wants


def species_needs_recompute(
    id_no: str,
    season: Optional[str],
    codes: Set[str],
    mode: str,
    subset: Optional[Dict[str, Optional[Set[str]]]],
    native_codes: Set[str],
    weighted: bool,
) -> bool:
    """Whether a species-season's AOH differs from the run its outputs would be linked from.

    Unweighted runs link from the native run, so only species whose plantation credit
    differs from their native codes change (species_needs_patch). Weighted runs link from
    the unweighted (weight 1.0) run of the same plantation scenario, so every species that
    gets plantation credit changes - its plantation habitat is now scaled - and every
    species without credit is unchanged at any weight.
    """
    if weighted:
        return determine_plantation_credit(id_no, season, codes, mode, subset, native_codes)
    return species_needs_patch(id_no, season, codes, mode, subset, native_codes)


def load_artificial_sibling_codes(
    crosswalk_path: Path, plantation_code: str, artificial_parent_code: str
) -> Set[str]:
    """Returns the class-14 sub-codes other than the plantation code itself, e.g.
    {"14.1","14.2","14.4","14.5","14.6"} - derived from crosswalk.csv rather than
    hardcoded, so it stays correct if the crosswalk's class-14 sub-codes change.
    """
    siblings = set()
    with open(crosswalk_path, newline="") as f:
        for row in csv.DictReader(f):
            code = row["code"]
            if code in (plantation_code, artificial_parent_code):
                continue
            if code.startswith(f"{artificial_parent_code}."):
                siblings.add(code)
    return siblings


def patch_full_habitat_code(
    codes: Set[str],
    wants_plantation: bool,
    plantation_code: str,
    artificial_parent_code: str,
    artificial_sibling_codes: Set[str],
) -> str:
    """Returns the new pipe-joined full_habitat_code string for a species that
    species_needs_patch() has flagged.

    Granting credit: add plantation_code (the species is guaranteed not to already
    carry it or the generic parent code, since needs_patch implies native == False).

    Revoking credit: drop plantation_code; if the generic parent code is present,
    replace it with its non-plantation siblings rather than deleting it outright -
    the parent code maps to every class-14 land-cover value (arable, pasture, rural
    gardens, plantation), so a bare removal would also strip legitimate non-plantation
    artificial-habitat credit unrelated to plantations.
    """
    new_codes = set(codes)
    if wants_plantation:
        new_codes.discard(artificial_parent_code)
        new_codes.add(plantation_code)
    else:
        new_codes.discard(plantation_code)
        if artificial_parent_code in new_codes:
            new_codes.discard(artificial_parent_code)
            new_codes |= artificial_sibling_codes
    return "|".join(sorted(new_codes))


def get_species_files(species_info_dir: Path, taxas: List[str], source: str = "current") -> List[Tuple[str, str, str, Path]]:
    """Returns [(taxa, id_no, season, geojson_path), ...] for every species-season file
    under species_info_dir/{taxa}/{source}/*.geojson.
    """
    res = []
    for taxa in taxas:
        taxa_dir = species_info_dir / taxa / source
        for geojson_path in taxa_dir.glob("*.geojson"):
            m = FILENAME_RE.match(geojson_path.name)
            if not m:
                raise ValueError(f"Unexpected filename format: {geojson_path}")
            id_no, season = m.groups()
            res.append((taxa, id_no, season, geojson_path))
    return res


def format_weight(weight: float) -> str:
    """0.9 -> "0.9", 1.0 -> "1.0", 0.75 -> "0.75" (always at least one decimal place)."""
    s = f"{float(weight):g}"
    return s if "." in s else f"{s}.0"


def is_weighted(weight: float) -> bool:
    return float(weight) != DEFAULT_PLANTATION_WEIGHT


def load_plantation_weight(scenario_info: dict, cli_value: Optional[float] = None) -> float:
    """The plantation weight for this run: a CLI value wins over scenarios.json's
    "plantation_weight", which defaults to 1.0 (unweighted) when absent.
    """
    weight = cli_value if cli_value is not None else scenario_info.get("plantation_weight", DEFAULT_PLANTATION_WEIGHT)
    weight = float(weight)
    if not 0.0 < weight <= 1.0:
        raise ValueError(f"plantation_weight must be in (0, 1], got {weight}")
    return weight


def resolve_output_root(year_path: Path, scenario_set: str, plantation_weight: float = DEFAULT_PLANTATION_WEIGHT) -> Path:
    """The default scenario set writes straight into year_path; any other set (e.g.
    "database_isolation") gets its own subfolder, named after its scenarios.json key.
    A plantation weight other than 1.0 nests a further plantation_weight/w<weight>/ folder
    under that, so weighted runs never touch the unweighted outputs.
    """
    root = year_path if scenario_set == DEFAULT_SCENARIO_SET else year_path / scenario_set
    if is_weighted(plantation_weight):
        root = root / "plantation_weight" / f"w{format_weight(plantation_weight)}"
    return root


def weighted_habitat_root(year_path: Path, plantation_weight: float) -> Path:
    """Fractional habitat maps to run aoh-calc against: the standard ones for weight 1.0,
    otherwise copies with the plantation layer scaled (see make_weighted_habitat_maps).
    Independent of scenario set, so shared by all sets run at the same weight.
    """
    if not is_weighted(plantation_weight):
        return year_path / "habitat_maps"
    return year_path / "plantation_weight" / f"w{format_weight(plantation_weight)}" / "habitat_maps"


def make_weighted_habitat_maps(
    src_dir: Path, dst_dir: Path, weight: float, plantation_value: int = PLANTATION_LCC_VALUE
) -> bool:
    """Populates dst_dir with src_dir's lcc_*.tif fractional habitat layers, the plantation
    layer multiplied by weight and every other layer hardlinked (or copied) unchanged.

    The plantation layer is written to a temp file and renamed into place last, so its
    presence marks the directory complete. Returns False (doing nothing) if it already
    exists, True if it was built.
    """
    import numpy as np
    import rasterio

    plantation_name = f"lcc_{plantation_value}.tif"
    src_plantation = src_dir / plantation_name
    dst_plantation = dst_dir / plantation_name
    if not src_plantation.exists():
        raise FileNotFoundError(f"No plantation layer {src_plantation} to weight")
    if dst_plantation.exists():
        return False

    dst_dir.mkdir(parents=True, exist_ok=True)
    for src in sorted(src_dir.glob("lcc_*.tif")):
        if src.name == plantation_name:
            continue
        dst = dst_dir / src.name
        if not dst.exists():
            link_or_copy(src, dst)

    tmp = dst_dir / f".{plantation_name}.tmp"
    with rasterio.open(src_plantation) as src:
        profile = src.profile
        nodata = src.nodata
        data = src.read()
    scaled = (data * np.float32(weight)).astype(data.dtype)
    if nodata is not None:
        scaled[data == nodata] = nodata
    with rasterio.open(tmp, "w", **profile) as dst:
        dst.write(scaled)
    os.replace(tmp, dst_plantation)
    return True


def split_for_deltap(
    species_files: List[Tuple], changed: Set[Tuple[str, str, str]]
) -> Tuple[List[Tuple], List[Tuple]]:
    """Splits [(taxa, id_no, season, ...), ...] into (affected, unaffected) for delta-P.

    changed holds the (taxa, id_no, season) keys whose AOH differs from the native run.
    A migratory species' delta-P is written once, under NONBREEDING, from both seasons'
    AOHs, so it is affected if either season changed. BREEDING entries never produce a
    delta-P output of their own and are dropped.
    """
    affected, unaffected = [], []
    for entry in species_files:
        taxa, id_no, season = entry[:3]
        if season == "BREEDING":
            continue
        is_affected = (taxa, id_no, season) in changed or (
            season == "NONBREEDING" and (taxa, id_no, "BREEDING") in changed
        )
        (affected if is_affected else unaffected).append(entry)
    return affected, unaffected


def is_inherited(src: Path, dst: Path) -> bool:
    """True if dst was put there by link_or_copy(src, dst) rather than computed."""
    a, b = src.stat(), dst.stat()
    if (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino):
        return True
    return (a.st_size, a.st_mtime_ns) == (b.st_size, b.st_mtime_ns)


def find_inherited_outputs(
    old_taxa_dir: Path, new_taxa_dir: Path, keys: Set[Tuple[str, str]]
) -> List[Path]:
    """Outputs in new_taxa_dir for keys that are still links to (or copies of) the native run.

    These must be unlinked before being recomputed: writing to them in place would
    overwrite the native file sharing the same inode.
    """
    new_index = index_outputs_by_id_season(new_taxa_dir)
    inherited = []
    for key in keys:
        for filename in new_index.get(key, []):
            src, dst = old_taxa_dir / filename, new_taxa_dir / filename
            if src.exists() and is_inherited(src, dst):
                inherited.append(dst)
    return inherited


def missing_outputs(
    ref_taxa_dir: Path, new_taxa_dir: Path, keys: Set[Tuple[str, str]], suffix: str
) -> Set[Tuple[str, str]]:
    """Keys (id_no, season) with a *suffix output in ref_taxa_dir but none in new_taxa_dir.

    A weighted run's output dirs hold one output per species exactly where the unweighted
    run's do (scaling plantation habitat by a positive weight never turns a non-zero AOH into
    zero or vice versa), so anything missing means a job failed or was killed.
    """
    def with_suffix(taxa_dir):
        return {k for k, names in index_outputs_by_id_season(taxa_dir).items()
                if any(n.endswith(suffix) for n in names)}
    return (with_suffix(ref_taxa_dir) & keys) - with_suffix(new_taxa_dir)


def link_or_copy(src: Path, dst: Path) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def index_outputs_by_id_season(taxa_dir: Path) -> Dict[Tuple[str, str], List[str]]:
    """Scans an AOH/delta-P output dir once, building {(id_no, season): [filenames]}."""
    index: Dict[Tuple[str, str], List[str]] = {}
    if not taxa_dir.is_dir():
        return index
    for entry in os.scandir(taxa_dir):
        m = OUTPUT_FILENAME_RE.match(entry.name)
        if not m:
            continue
        key = m.groups()
        index.setdefault(key, []).append(entry.name)
    return index


def write_patched_geojson(src_path: Path, dst_path: Path, new_full_habitat_code: str) -> None:
    """Targeted mutation of properties.full_habitat_code only, preserving geometry
    byte-for-byte and avoiding a geopandas read/write round-trip across ~35k files.
    """
    data = json.loads(src_path.read_text())
    for feature in data["features"]:
        feature["properties"]["full_habitat_code"] = new_full_habitat_code
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_text(json.dumps(data))
