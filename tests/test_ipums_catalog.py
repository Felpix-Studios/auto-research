import pytest

from auto_research.data_sources.ipums_catalog import (
    API_FAMILY_IHGIS,
    API_FAMILY_MICRODATA,
    API_FAMILY_NHGIS,
    all_collections,
    detect_collection,
    format_prompt_catalog,
    get_collection,
)


def test_catalog_contains_official_ipums_api_collections():
    expected = {
        "usa",
        "cps",
        "international",
        "dhs",
        "atus",
        "ahtus",
        "mtus",
        "meps",
        "nhis",
        "nhgis",
        "ihgis",
    }

    assert {item.collection for item in all_collections()} == expected


def test_catalog_api_families_are_distinct():
    assert get_collection("cps").api_family == API_FAMILY_MICRODATA
    assert get_collection("nhgis").api_family == API_FAMILY_NHGIS
    assert get_collection("ihgis").api_family == API_FAMILY_IHGIS


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("CPS wage and earnings microdata", "cps"),
        ("American Community Survey person records", "usa"),
        ("harmonized international census microdata", "international"),
        ("historical county census aggregate tables and GIS boundaries", "nhgis"),
        ("international historical GIS tabulation geographies", "ihgis"),
        ("National Health Interview Survey disability records", "nhis"),
        ("Medical Expenditure Panel Survey insurance spending", "meps"),
        ("American Time Use Survey work schedules", "atus"),
        ("American Heritage Time Use Study diaries", "ahtus"),
        ("Multinational Time Use Study diaries", "mtus"),
    ],
)
def test_topic_alias_detection(text, expected):
    assert detect_collection(text) == expected


def test_prompt_catalog_names_collection_and_source_kinds():
    text = format_prompt_catalog()

    assert "collection=cps" in text
    assert "collection=nhgis" in text
    assert "collection=ihgis" in text
    assert "source_kind=ipums_microdata" in text
    assert "source_kind=ipums_nhgis" in text
    assert "source_kind=ipums_ihgis" in text
