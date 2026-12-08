import json

import pandas as pd
import pytest

import _plantation_species as ps

NATIVE = {"14", "14.3"}


# --- parse_iucn_url ---

def test_parse_iucn_url_example():
    assert ps.parse_iucn_url("https://www.iucnredlist.org/species/22704421/253971857") == (22704421, 253971857)


@pytest.mark.parametrize("url", [
    "http://www.iucnredlist.org/species/22704421/253971857",
    "https://www.iucnredlist.org/species/22704421/253971857/",
    "https://www.iucnredlist.org/species/22704421/253971857?query=1",
])
def test_parse_iucn_url_variants(url):
    assert ps.parse_iucn_url(url) == (22704421, 253971857)


def test_parse_iucn_url_malformed():
    with pytest.raises(ValueError):
        ps.parse_iucn_url("https://example.com/not-a-species-url")


# --- load_plantation_species_csv ---

def _write_csv(tmp_path, rows, columns):
    path = tmp_path / "species.csv"
    pd.DataFrame(rows, columns=columns).to_csv(path, index=False)
    return path


def test_load_plantation_species_csv_happy_path(tmp_path):
    path = _write_csv(tmp_path, [
        ["Species A", "https://www.iucnredlist.org/species/111/1", "yes"],
        ["Species B", "https://www.iucnredlist.org/species/222/2", "no"],
    ], ["scientific_name", "url", "plantation_use"])
    result = ps.load_plantation_species_csv(
        path, id_column="url", id_type="iucn_url", flag_columns=["plantation_use"],
        yes_values=["yes", "y", "1", "true"],
    )
    assert result == {"111": None}


def test_load_plantation_species_csv_missing_column(tmp_path):
    path = _write_csv(tmp_path, [["Species A", "yes"]], ["scientific_name", "plantation_use"])
    with pytest.raises(ValueError, match="Missing expected column"):
        ps.load_plantation_species_csv(
            path, id_column="url", id_type="iucn_url", flag_columns=["plantation_use"],
            yes_values=["yes"],
        )


def test_load_plantation_species_csv_mixed_case_yes_values(tmp_path):
    path = _write_csv(tmp_path, [
        ["Species A", "https://www.iucnredlist.org/species/111/1", "YES"],
        ["Species B", "https://www.iucnredlist.org/species/222/2", " Y "],
    ], ["scientific_name", "url", "plantation_use"])
    result = ps.load_plantation_species_csv(
        path, id_column="url", id_type="iucn_url", flag_columns=["plantation_use"],
        yes_values=["yes", "y", "1", "true"],
    )
    assert result == {"111": None, "222": None}


def test_load_plantation_species_csv_season_specific(tmp_path):
    path = _write_csv(tmp_path, [
        ["Species A", "https://www.iucnredlist.org/species/111/1", "yes", "BREEDING"],
        ["Species A", "https://www.iucnredlist.org/species/111/1", "no", "NONBREEDING"],
    ], ["scientific_name", "url", "plantation_use", "season"])
    result = ps.load_plantation_species_csv(
        path, id_column="url", id_type="iucn_url", flag_columns=["plantation_use"],
        yes_values=["yes"], season_column="season",
    )
    assert result == {"111": {"BREEDING"}}


def test_load_plantation_species_csv_no_season_column_configured(tmp_path):
    path = _write_csv(tmp_path, [
        ["Species A", "https://www.iucnredlist.org/species/111/1", "yes"],
    ], ["scientific_name", "url", "plantation_use"])
    result = ps.load_plantation_species_csv(
        path, id_column="url", id_type="iucn_url", flag_columns=["plantation_use"],
        yes_values=["yes"], season_column=None,
    )
    assert result == {"111": None}


FLAGS = ["timber", "divert", "gaps"]


def test_load_plantation_species_csv_any_of_several_float_flags(tmp_path):
    path = _write_csv(tmp_path, [
        ["Species A", "https://www.iucnredlist.org/species/111/1", 1.0, None, None],
        ["Species B", "https://www.iucnredlist.org/species/222/2", 0.0, None, 1.0],
        ["Species C", "https://www.iucnredlist.org/species/333/3", 0.0, None, None],
    ], ["scientific_name", "url"] + FLAGS)
    result = ps.load_plantation_species_csv(
        path, id_column="url", id_type="iucn_url", flag_columns=FLAGS,
        yes_values=["1", "1.0"],
    )
    assert result == {"111": None, "222": None}


def test_load_plantation_species_csv_name_fallback(tmp_path):
    path = _write_csv(tmp_path, [
        ["Species A", "https://www.iucnredlist.org/species/111/1", "BREEDING", 1.0, None, None],
        [" species b ", None, None, None, 1.0, None],
        ["Species Unknown", None, None, None, None, 1.0],
    ], ["scientific_name", "url", "season"] + FLAGS)
    result = ps.load_plantation_species_csv(
        path, id_column="url", id_type="iucn_url", flag_columns=FLAGS,
        yes_values=["1.0"], season_column="season", name_column="scientific_name",
        name_to_id={"species b": "222"},
    )
    # The name-only row has no season, so it applies to every season of the species.
    assert result == {"111": {"BREEDING"}, "222": None}


def test_load_plantation_species_csv_non_utf8_bytes(tmp_path):
    path = tmp_path / "species.csv"
    path.write_bytes(
        b"scientific_name,url,notes,plantation_use\n"
        b"Species A,https://www.iucnredlist.org/species/111/1,Trape and Man\x8e 2006,yes\n"
    )
    result = ps.load_plantation_species_csv(
        path, id_column="url", id_type="iucn_url", flag_columns=["plantation_use"],
        yes_values=["yes"],
    )
    assert result == {"111": None}


def test_load_name_to_id(tmp_path):
    for taxa, rows in [("AVES", "1,Species A\n"), ("MAMMALIA", "2, Species B \n")]:
        (tmp_path / taxa / "current").mkdir(parents=True)
        (tmp_path / taxa / "current" / "report.csv").write_text("id_no,scientific_name\n" + rows)
    assert ps.load_name_to_id(tmp_path, ["AVES", "MAMMALIA"]) == {"species a": "1", "species b": "2"}


# --- determine_plantation_credit / species_needs_patch ---

@pytest.mark.parametrize("mode,codes,subset,expected", [
    ("none", {"14.3"}, {"111": None}, False),
    ("none", set(), None, False),
    ("subset", {"14.3"}, {"111": None}, True),
    ("subset", {"14.3"}, {"222": None}, False),
    ("subset", set(), {"111": None}, True),
    ("union", {"14.3"}, {"222": None}, True),
    ("union", set(), {"222": None}, False),
    ("union", set(), {"111": None}, True),
])
def test_determine_plantation_credit(mode, codes, subset, expected):
    assert ps.determine_plantation_credit("111", "RESIDENT", codes, mode, subset, NATIVE) == expected


def test_determine_plantation_credit_season_specific_subset():
    subset = {"111": {"BREEDING"}}
    assert ps.determine_plantation_credit("111", "BREEDING", set(), "subset", subset, NATIVE) is True
    assert ps.determine_plantation_credit("111", "NONBREEDING", set(), "subset", subset, NATIVE) is False


def test_determine_plantation_credit_unrecognized_mode():
    with pytest.raises(ValueError):
        ps.determine_plantation_credit("111", "RESIDENT", set(), "bogus", None, NATIVE)


@pytest.mark.parametrize("mode,codes,subset,expected", [
    ("none", {"14.3"}, None, True),             # native True, wants False -> needs patch (revoke)
    ("none", set(), None, False),               # native False, wants False -> no patch
    ("subset", set(), {"111": None}, True),     # native False, wants True -> needs patch (grant)
    ("subset", {"14.3"}, {"222": None}, True),  # native True, wants False -> needs patch (revoke)
    ("union", {"14.3"}, {"222": None}, False),  # native True, wants True (via native) -> no patch
    ("union", set(), {"111": None}, True),      # native False, wants True (via subset) -> needs patch (grant)
])
def test_species_needs_patch(mode, codes, subset, expected):
    assert ps.species_needs_patch("111", "RESIDENT", codes, mode, subset, NATIVE) == expected


# --- species_needs_recompute ---

@pytest.mark.parametrize("mode,codes,subset,unweighted,weighted", [
    ("none", {"14.3"}, None, True, False),              # revoked: changed vs native, unchanged vs weight-1.0 run
    ("none", set(), None, False, False),
    ("subset", set(), {"111": None}, True, True),       # granted: plantation habitat now scaled
    ("subset", {"14.3"}, {"222": None}, True, False),   # revoked: no plantation at any weight
    ("union", {"14.3"}, {"222": None}, False, True),    # native credit kept, but its plantation is scaled
    ("union", set(), {"111": None}, True, True),
    ("union", {"1.6"}, {"222": None}, False, False),    # never uses plantation
])
def test_species_needs_recompute(mode, codes, subset, unweighted, weighted):
    assert ps.species_needs_recompute("111", "RESIDENT", codes, mode, subset, NATIVE, False) == unweighted
    assert ps.species_needs_recompute("111", "RESIDENT", codes, mode, subset, NATIVE, True) == weighted


# --- patch_full_habitat_code ---

SIBLINGS = {"14.1", "14.2", "14.4", "14.5", "14.6"}


def test_patch_grant_plantation_credit():
    result = ps.patch_full_habitat_code(
        {"1.6"}, wants_plantation=True,
        plantation_code="14.3", artificial_parent_code="14", artificial_sibling_codes=SIBLINGS,
    )
    assert set(result.split("|")) == {"1.6", "14.3"}


def test_patch_revoke_plantation_credit_specific_code():
    result = ps.patch_full_habitat_code(
        {"1.6", "14.3"}, wants_plantation=False,
        plantation_code="14.3", artificial_parent_code="14", artificial_sibling_codes=SIBLINGS,
    )
    assert set(result.split("|")) == {"1.6"}


def test_patch_revoke_plantation_credit_bare_parent_code_expands_siblings():
    # A species coded just "14" (generic artificial/terrestrial) must keep credit for
    # non-plantation artificial habitat (arable/pasture/rural gardens/etc.) when
    # plantation credit is revoked, not simply lose all class-14 credit outright.
    result = ps.patch_full_habitat_code(
        {"14", "1.6"}, wants_plantation=False,
        plantation_code="14.3", artificial_parent_code="14", artificial_sibling_codes=SIBLINGS,
    )
    codes = set(result.split("|"))
    assert "14" not in codes
    assert "14.3" not in codes
    assert codes == {"1.6"} | SIBLINGS


# --- load_artificial_sibling_codes ---

def test_load_artificial_sibling_codes(tmp_path):
    crosswalk_path = tmp_path / "crosswalk.csv"
    crosswalk_path.write_text(
        "code,value\n"
        "14,1400\n14,1401\n14,1402\n14,1403\n14,1404\n14,1405\n14,1406\n"
        "14.1,1400\n14.1,1401\n"
        "14.2,1400\n14.2,1402\n"
        "14.3,1400\n14.3,1403\n"
        "14.4,1400\n14.4,1404\n"
        "14.5,1400\n14.5,1405\n"
        "14.6,1400\n14.6,1406\n"
        "1,100\n"
    )
    result = ps.load_artificial_sibling_codes(crosswalk_path, plantation_code="14.3", artificial_parent_code="14")
    assert result == SIBLINGS


# --- extract_full_habitat_code / habitat_codes_from_full_code / has_native_plantation_code ---

def test_extract_full_habitat_code(tmp_path):
    geojson_path = tmp_path / "species.geojson"
    geojson_path.write_text(json.dumps({
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "properties": {"full_habitat_code": "3.5|14.3"}, "geometry": None}],
    }))
    assert ps.extract_full_habitat_code(geojson_path) == "3.5|14.3"


def test_extract_full_habitat_code_missing(tmp_path):
    geojson_path = tmp_path / "species.geojson"
    geojson_path.write_text(json.dumps({"type": "FeatureCollection", "features": []}))
    assert ps.extract_full_habitat_code(geojson_path) is None


def test_habitat_codes_from_full_code():
    assert ps.habitat_codes_from_full_code("3.5|14.3") == {"3.5", "14.3"}
    assert ps.habitat_codes_from_full_code(None) == set()


def test_has_native_plantation_code():
    assert ps.has_native_plantation_code({"14.3"}, NATIVE) is True
    assert ps.has_native_plantation_code({"14"}, NATIVE) is True
    assert ps.has_native_plantation_code({"1.6"}, NATIVE) is False


# --- compose_scenario_name ---

def test_compose_scenario_name():
    assert ps.compose_scenario_name("permissive_NR", "subset_plantation") == "permissive_NR__subset_plantation"
    assert ps.compose_scenario_name("a", "b", separator="-") == "a-b"


# --- write_patched_geojson ---

def test_write_patched_geojson_preserves_geometry(tmp_path):
    src = tmp_path / "src.geojson"
    dst = tmp_path / "out" / "dst.geojson"
    original = {
        "type": "FeatureCollection",
        "name": "111_RESIDENT",
        "features": [{
            "type": "Feature",
            "properties": {"id_no": "111", "full_habitat_code": "1.6"},
            "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
        }],
    }
    src.write_text(json.dumps(original))
    ps.write_patched_geojson(src, dst, "1.6|14.3")
    patched = json.loads(dst.read_text())
    assert patched["features"][0]["properties"]["full_habitat_code"] == "1.6|14.3"
    assert patched["features"][0]["properties"]["id_no"] == "111"
    assert patched["features"][0]["geometry"] == original["features"][0]["geometry"]


# --- resolve_output_root ---

def test_resolve_output_root(tmp_path):
    assert ps.resolve_output_root(tmp_path, "plantation_scenarios") == tmp_path
    assert ps.resolve_output_root(tmp_path, "database_isolation") == tmp_path / "database_isolation"


def test_resolve_output_root_weighted(tmp_path):
    assert ps.resolve_output_root(tmp_path, "plantation_scenarios", 1.0) == tmp_path
    assert ps.resolve_output_root(tmp_path, "plantation_scenarios", 0.9) == tmp_path / "plantation_weight" / "w0.9"
    assert (ps.resolve_output_root(tmp_path, "database_isolation", 0.6)
            == tmp_path / "database_isolation" / "plantation_weight" / "w0.6")


def test_weighted_habitat_root(tmp_path):
    assert ps.weighted_habitat_root(tmp_path, 1.0) == tmp_path / "habitat_maps"
    assert ps.weighted_habitat_root(tmp_path, 0.8) == tmp_path / "plantation_weight" / "w0.8" / "habitat_maps"


# --- plantation weight ---

@pytest.mark.parametrize("weight,expected", [(1.0, "1.0"), (1, "1.0"), (0.9, "0.9"), (0.6, "0.6"), (0.75, "0.75")])
def test_format_weight(weight, expected):
    assert ps.format_weight(weight) == expected


def test_load_plantation_weight_precedence():
    assert ps.load_plantation_weight({}) == 1.0
    assert ps.load_plantation_weight({"plantation_weight": 0.8}) == 0.8
    assert ps.load_plantation_weight({"plantation_weight": 0.8}, 0.6) == 0.6


@pytest.mark.parametrize("bad", [0.0, -0.1, 1.1])
def test_load_plantation_weight_rejects_out_of_range(bad):
    with pytest.raises(ValueError):
        ps.load_plantation_weight({}, bad)


def _write_raster(path, data):
    import rasterio
    from rasterio.transform import from_origin
    with rasterio.open(
        path, "w", driver="GTiff", dtype="float32", width=data.shape[1], height=data.shape[0],
        count=1, crs="EPSG:4326", transform=from_origin(-180, 90, 1, 1), compress="lzw",
    ) as dst:
        dst.write(data, 1)


def test_make_weighted_habitat_maps(tmp_path):
    import numpy as np
    import rasterio

    src_dir, dst_dir = tmp_path / "src", tmp_path / "dst"
    src_dir.mkdir()
    plantation = np.array([[0.0, 0.5], [1.0, 0.25]], dtype="float32")
    other = np.array([[1.0, 0.5], [0.0, 0.75]], dtype="float32")
    _write_raster(src_dir / "lcc_1403.tif", plantation)
    _write_raster(src_dir / "lcc_100.tif", other)

    assert ps.make_weighted_habitat_maps(src_dir, dst_dir, 0.6) is True

    with rasterio.open(src_dir / "lcc_1403.tif") as src, rasterio.open(dst_dir / "lcc_1403.tif") as dst:
        np.testing.assert_allclose(dst.read(1), plantation * np.float32(0.6))
        assert dst.dtypes == src.dtypes
        assert dst.transform == src.transform
        assert dst.crs == src.crs
        assert dst.compression == src.compression
    a, b = (src_dir / "lcc_100.tif").stat(), (dst_dir / "lcc_100.tif").stat()
    assert (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
    assert not list(dst_dir.glob(".*tmp"))

    # Already built: left alone.
    assert ps.make_weighted_habitat_maps(src_dir, dst_dir, 0.6) is False


def test_make_weighted_habitat_maps_missing_plantation_layer(tmp_path):
    (tmp_path / "src").mkdir()
    with pytest.raises(FileNotFoundError):
        ps.make_weighted_habitat_maps(tmp_path / "src", tmp_path / "dst", 0.9)


# --- split_for_deltap ---

MIGRANT = [("AVES", "1", "BREEDING"), ("AVES", "1", "NONBREEDING")]


@pytest.mark.parametrize("changed,expect_affected", [
    (set(), False),
    ({("AVES", "1", "BREEDING")}, True),      # the NONBREEDING output also depends on this season
    ({("AVES", "1", "NONBREEDING")}, True),
    ({("AVES", "1", "BREEDING"), ("AVES", "1", "NONBREEDING")}, True),
    ({("AVES", "2", "BREEDING")}, False),     # a different species
    ({("AMPHIBIA", "1", "BREEDING")}, False), # same id, different taxa
])
def test_split_for_deltap_migrant(changed, expect_affected):
    affected, unaffected = ps.split_for_deltap(MIGRANT, changed)
    expected = [("AVES", "1", "NONBREEDING")]
    assert (affected, unaffected) == ((expected, []) if expect_affected else ([], expected))


def test_split_for_deltap_resident_and_lone_breeding():
    entries = [("AVES", "1", "RESIDENT", "p1"), ("AVES", "2", "RESIDENT", "p2"), ("AVES", "3", "BREEDING", "p3")]
    changed = {("AVES", "1", "RESIDENT"), ("AVES", "3", "BREEDING")}
    affected, unaffected = ps.split_for_deltap(entries, changed)
    assert affected == [("AVES", "1", "RESIDENT", "p1")]
    assert unaffected == [("AVES", "2", "RESIDENT", "p2")]


# --- find_inherited_outputs ---

def test_find_inherited_outputs_only_flags_links_for_requested_keys(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir(); new.mkdir()
    linked, recomputed, not_asked = (f"aoh_T{i}A9_NONBREEDING.tif" for i in (1, 2, 3))
    for name in (linked, recomputed, not_asked):
        (old / name).write_text(f"native {name}")
    ps.link_or_copy(old / linked, new / linked)
    ps.link_or_copy(old / not_asked, new / not_asked)
    (new / recomputed).write_text("recomputed")

    keys = {("1", "NONBREEDING"), ("2", "NONBREEDING"), ("4", "NONBREEDING")}
    assert ps.find_inherited_outputs(old, new, keys) == [new / linked]


def test_unlinking_inherited_output_leaves_native_intact(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir(); new.mkdir()
    name = "aoh_T1A9_NONBREEDING.tif"
    (old / name).write_text("native")
    ps.link_or_copy(old / name, new / name)
    for path in ps.find_inherited_outputs(old, new, {("1", "NONBREEDING")}):
        path.unlink()
    (new / name).write_text("recomputed")
    assert (old / name).read_text() == "native"


def test_missing_outputs(tmp_path):
    ref, new = tmp_path / "ref", tmp_path / "new"
    ref.mkdir()
    new.mkdir()
    for name in ["aoh_T1A9_RESIDENT.tif", "aoh_T1A9_RESIDENT.json",
                 "aoh_T2A9_RESIDENT.json",                          # zero-AOH species: no tif
                 "aoh_T3A9_RESIDENT.tif", "aoh_T3A9_RESIDENT.json",
                 "aoh_T4A9_RESIDENT.tif"]:
        (ref / name).write_text("x")
    for name in ["aoh_T1A9_RESIDENT.tif", "aoh_T1A9_RESIDENT.json",
                 "aoh_T2A9_RESIDENT.json",
                 "aoh_T3A9_RESIDENT.tif"]:                          # json missing: job died
        (new / name).write_text("x")
    keys = {("1", "RESIDENT"), ("2", "RESIDENT"), ("3", "RESIDENT")}  # 4 excluded (e.g. --limit)
    assert ps.missing_outputs(ref, new, keys, ".json") == {("3", "RESIDENT")}
    assert ps.missing_outputs(ref, new, keys, ".tif") == set()


def test_is_inherited_detects_plain_copy(tmp_path):
    import shutil
    src, dst = tmp_path / "a", tmp_path / "b"
    src.write_text("x")
    shutil.copy2(src, dst)
    assert ps.is_inherited(src, dst)
