"""Catalog metadata for IPUMS API-backed data sources."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


API_FAMILY_MICRODATA = "microdata"
API_FAMILY_NHGIS = "nhgis"
API_FAMILY_IHGIS = "ihgis"

SOURCE_KIND_MICRODATA = "ipums_microdata"
SOURCE_KIND_NHGIS = "ipums_nhgis"
SOURCE_KIND_IHGIS = "ipums_ihgis"

MICRODATA_DOCS_URL = "https://developer.ipums.org/docs/v2/apiprogram/apis/microdata/"
MICRODATA_EXTRACT_DOCS_URL = "https://developer.ipums.org/docs/v2/workflows/create_extracts/microdata/"
NHGIS_DOCS_URL = "https://developer.ipums.org/docs/v2/apiprogram/apis/nhgis/"
NHGIS_EXTRACT_DOCS_URL = "https://developer.ipums.org/docs/v2/workflows/create_extracts/nhgis_data/"
NHGIS_SUPPLEMENTAL_DOCS_URL = "https://developer.ipums.org/docs/v2/workflows/access_supplemental_data/nhgis/"
IHGIS_DOCS_URL = "https://developer.ipums.org/docs/v2/apiprogram/apis/ihgis/"
IHGIS_EXTRACT_DOCS_URL = "https://developer.ipums.org/docs/v2/workflows/create_extracts/ihgis_data/"


@dataclass(frozen=True)
class IpumsCollection:
    collection: str
    display_name: str
    api_family: str
    aliases: tuple[str, ...]
    domains: tuple[str, ...]
    topic_hints: tuple[str, ...]
    required_request_fields: tuple[str, ...]
    docs_url: str
    metadata_guidance_url: str
    base_url: str
    default_source_kind: str

    @property
    def id(self) -> str:
        return self.collection


COLLECTIONS: tuple[IpumsCollection, ...] = (
    IpumsCollection(
        collection="usa",
        display_name="IPUMS USA",
        api_family=API_FAMILY_MICRODATA,
        aliases=("ipums usa", "usa", "acs", "american community survey", "decennial census", "census microdata"),
        domains=("usa.ipums.org",),
        topic_hints=("US census and ACS person or household microdata",),
        required_request_fields=("collection", "samples", "variables"),
        docs_url=MICRODATA_EXTRACT_DOCS_URL,
        metadata_guidance_url="https://usa.ipums.org/usa-action/variables/group",
        base_url="https://usa.ipums.org/usa/",
        default_source_kind=SOURCE_KIND_MICRODATA,
    ),
    IpumsCollection(
        collection="cps",
        display_name="IPUMS CPS",
        api_family=API_FAMILY_MICRODATA,
        aliases=("ipums cps", "cps", "current population survey", "asec", "morg", "cps org"),
        domains=("cps.ipums.org",),
        topic_hints=("US labor, earnings, employment, demographic, and CPS ASEC/ORG microdata",),
        required_request_fields=("collection", "samples", "variables"),
        docs_url=MICRODATA_EXTRACT_DOCS_URL,
        metadata_guidance_url="https://cps.ipums.org/cps-action/variables/group",
        base_url="https://cps.ipums.org/cps/",
        default_source_kind=SOURCE_KIND_MICRODATA,
    ),
    IpumsCollection(
        collection="international",
        display_name="IPUMS International",
        api_family=API_FAMILY_MICRODATA,
        aliases=("ipums international", "international census", "harmonized international census"),
        domains=("international.ipums.org",),
        topic_hints=("harmonized international census person or household microdata",),
        required_request_fields=("collection", "samples", "variables"),
        docs_url=MICRODATA_EXTRACT_DOCS_URL,
        metadata_guidance_url="https://international.ipums.org/international-action/variables/group",
        base_url="https://international.ipums.org/international/",
        default_source_kind=SOURCE_KIND_MICRODATA,
    ),
    IpumsCollection(
        collection="dhs",
        display_name="IPUMS DHS",
        api_family=API_FAMILY_MICRODATA,
        aliases=("ipums dhs", "dhs", "demographic and health surveys"),
        domains=("dhs.ipums.org",),
        topic_hints=("demographic and health survey microdata",),
        required_request_fields=("collection", "samples", "variables"),
        docs_url=MICRODATA_EXTRACT_DOCS_URL,
        metadata_guidance_url="https://dhs.ipums.org/dhs-action/variables/group",
        base_url="https://dhs.ipums.org/dhs/",
        default_source_kind=SOURCE_KIND_MICRODATA,
    ),
    IpumsCollection(
        collection="atus",
        display_name="IPUMS ATUS",
        api_family=API_FAMILY_MICRODATA,
        aliases=("ipums atus", "atus", "american time use survey"),
        domains=("atus.ipums.org",),
        topic_hints=("US time-use microdata and time-use variables",),
        required_request_fields=("collection", "samples", "variables"),
        docs_url=MICRODATA_EXTRACT_DOCS_URL,
        metadata_guidance_url="https://atus.ipums.org/atus-action/variables/group",
        base_url="https://atus.ipums.org/atus/",
        default_source_kind=SOURCE_KIND_MICRODATA,
    ),
    IpumsCollection(
        collection="ahtus",
        display_name="IPUMS AHTUS",
        api_family=API_FAMILY_MICRODATA,
        aliases=("ipums ahtus", "ahtus", "american heritage time use study"),
        domains=("ahtus.ipums.org",),
        topic_hints=("historical US time-use microdata",),
        required_request_fields=("collection", "samples", "variables"),
        docs_url=MICRODATA_EXTRACT_DOCS_URL,
        metadata_guidance_url="https://ahtus.ipums.org/ahtus-action/variables/group",
        base_url="https://ahtus.ipums.org/ahtus/",
        default_source_kind=SOURCE_KIND_MICRODATA,
    ),
    IpumsCollection(
        collection="mtus",
        display_name="IPUMS MTUS",
        api_family=API_FAMILY_MICRODATA,
        aliases=("ipums mtus", "mtus", "multinational time use study"),
        domains=("mtus.ipums.org",),
        topic_hints=("multinational time-use microdata",),
        required_request_fields=("collection", "samples", "variables"),
        docs_url=MICRODATA_EXTRACT_DOCS_URL,
        metadata_guidance_url="https://mtus.ipums.org/mtus-action/variables/group",
        base_url="https://mtus.ipums.org/mtus/",
        default_source_kind=SOURCE_KIND_MICRODATA,
    ),
    IpumsCollection(
        collection="meps",
        display_name="IPUMS MEPS",
        api_family=API_FAMILY_MICRODATA,
        aliases=("ipums meps", "meps", "medical expenditure panel survey"),
        domains=("meps.ipums.org",),
        topic_hints=("US health care use, insurance, spending, and medical expenditure microdata",),
        required_request_fields=("collection", "samples", "variables"),
        docs_url=MICRODATA_EXTRACT_DOCS_URL,
        metadata_guidance_url="https://meps.ipums.org/meps-action/variables/group",
        base_url="https://meps.ipums.org/meps/",
        default_source_kind=SOURCE_KIND_MICRODATA,
    ),
    IpumsCollection(
        collection="nhis",
        display_name="IPUMS NHIS",
        api_family=API_FAMILY_MICRODATA,
        aliases=("ipums nhis", "nhis", "national health interview survey"),
        domains=("nhis.ipums.org",),
        topic_hints=("US health, disability, insurance, and National Health Interview Survey microdata",),
        required_request_fields=("collection", "samples", "variables"),
        docs_url=MICRODATA_EXTRACT_DOCS_URL,
        metadata_guidance_url="https://nhis.ipums.org/nhis-action/variables/group",
        base_url="https://nhis.ipums.org/nhis/",
        default_source_kind=SOURCE_KIND_MICRODATA,
    ),
    IpumsCollection(
        collection="nhgis",
        display_name="IPUMS NHGIS",
        api_family=API_FAMILY_NHGIS,
        aliases=("ipums nhgis", "nhgis", "historical gis", "us historical gis", "census aggregate", "gis boundary"),
        domains=("nhgis.org", "nhgis.ipums.org", "secure-assets.ipums.org"),
        topic_hints=("US aggregate census tables, historical GIS boundaries, crosswalks, and supplemental NHGIS assets",),
        required_request_fields=("collection", "datasets/timeSeriesTables/shapefiles or supplemental_url",),
        docs_url=NHGIS_EXTRACT_DOCS_URL,
        metadata_guidance_url=NHGIS_DOCS_URL,
        base_url="https://www.nhgis.org/",
        default_source_kind=SOURCE_KIND_NHGIS,
    ),
    IpumsCollection(
        collection="ihgis",
        display_name="IPUMS IHGIS",
        api_family=API_FAMILY_IHGIS,
        aliases=("ipums ihgis", "ihgis", "international historical gis", "global historical gis"),
        domains=("ihgis.ipums.org",),
        topic_hints=("international aggregate census tables and tabulation geographies",),
        required_request_fields=("collection", "datasets.dataTables", "datasets.tabulationGeographies"),
        docs_url=IHGIS_EXTRACT_DOCS_URL,
        metadata_guidance_url=IHGIS_DOCS_URL,
        base_url="https://ihgis.ipums.org/",
        default_source_kind=SOURCE_KIND_IHGIS,
    ),
)


def _normalize_lookup_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


COLLECTIONS_BY_ID = {item.collection: item for item in COLLECTIONS}
_ALIAS_MAP = {
    _normalize_lookup_key(alias): item.collection
    for item in COLLECTIONS
    for alias in (item.collection, item.display_name, *item.aliases, *item.domains)
}


def all_collections() -> tuple[IpumsCollection, ...]:
    return COLLECTIONS


def get_collection(collection: str | None) -> IpumsCollection | None:
    if not collection:
        return None
    key = _normalize_lookup_key(collection)
    return COLLECTIONS_BY_ID.get(_ALIAS_MAP.get(key, key))


def require_collection(collection: str | None) -> IpumsCollection:
    found = get_collection(collection)
    if found is None:
        valid = ", ".join(sorted(COLLECTIONS_BY_ID))
        raise ValueError(f"unsupported IPUMS collection {collection!r}; expected one of: {valid}")
    return found


def detect_collection(value: Any) -> str | None:
    """Best-effort collection detection from selection/source text."""
    if isinstance(value, dict):
        direct = value.get("collection")
        if isinstance(direct, str) and get_collection(direct):
            return require_collection(direct).collection
        source_kind = str(value.get("source_kind") or "").lower()
        if source_kind == SOURCE_KIND_NHGIS:
            return "nhgis"
        if source_kind == SOURCE_KIND_IHGIS:
            return "ihgis"
        request = value.get("ipums_extract_request")
        if isinstance(request, dict):
            found = detect_collection(request)
            if found:
                return found
        text_parts = [
            str(value.get(key) or "")
            for key in ("name", "best_dataset", "source_url_or_path", "url", "url_or_path", "reasoning", "notes", "note")
        ]
        found = detect_collection(" ".join(text_parts))
        if found:
            return found
        for key in ("required_sources", "candidate_datasets", "fallback_candidates"):
            for item in value.get(key) or []:
                found = detect_collection(item)
                if found:
                    return found
        return None
    if isinstance(value, list):
        for item in value:
            found = detect_collection(item)
            if found:
                return found
        return None
    text = str(value or "")
    normalized = _normalize_lookup_key(text)
    for alias_key, collection in sorted(_ALIAS_MAP.items(), key=lambda item: len(item[0]), reverse=True):
        if alias_key and alias_key in normalized:
            return collection
    return None


def default_source_kind(collection: str) -> str:
    return require_collection(collection).default_source_kind


def format_prompt_catalog() -> str:
    lines = []
    for item in COLLECTIONS:
        hints = "; ".join(item.topic_hints)
        lines.append(
            f"- {item.display_name} (`collection={item.collection}`, `source_kind={item.default_source_kind}`, "
            f"`api_family={item.api_family}`): {hints}. Required request fields: "
            f"{', '.join(item.required_request_fields)}. Metadata: {item.metadata_guidance_url}"
        )
    return "\n".join(lines)
