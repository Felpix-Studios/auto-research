"""Normalization and validation for IPUMS extract requests."""

from __future__ import annotations

import hashlib
import urllib.parse
from dataclasses import dataclass
from typing import Any

from auto_research.data_sources.ipums_catalog import (
    API_FAMILY_IHGIS,
    API_FAMILY_MICRODATA,
    API_FAMILY_NHGIS,
    IpumsCollection,
    detect_collection as detect_catalog_collection,
    require_collection,
)


@dataclass(frozen=True)
class IpumsRequestIssue:
    field: str
    message: str


@dataclass(frozen=True)
class IpumsExtractRequest:
    collection: str
    api_family: str
    payload: dict[str, Any]
    docs_url: str
    metadata_guidance_url: str
    source_kind: str
    supplemental_url: str | None = None

    @property
    def is_supplemental(self) -> bool:
        return bool(self.supplemental_url)


def detect_ipums_collection(selection_or_source: Any) -> str | None:
    return detect_catalog_collection(selection_or_source)


def normalize_ipums_extract_request(
    raw: dict[str, Any],
    collection: str | None = None,
) -> IpumsExtractRequest:
    if not isinstance(raw, dict):
        raise ValueError("IPUMS extract request must be an object")
    selected = collection or str(raw.get("collection") or "").strip() or detect_ipums_collection(raw)
    catalog = require_collection(selected)
    if catalog.api_family == API_FAMILY_MICRODATA:
        payload = _normalize_microdata_payload(raw, catalog)
        return IpumsExtractRequest(
            collection=catalog.collection,
            api_family=catalog.api_family,
            payload=payload,
            docs_url=catalog.docs_url,
            metadata_guidance_url=catalog.metadata_guidance_url,
            source_kind=catalog.default_source_kind,
        )
    if catalog.api_family == API_FAMILY_NHGIS:
        supplemental_url = normalize_nhgis_supplemental_url(
            raw.get("supplemental_url") or raw.get("supplementalUrl") or raw.get("url") or raw.get("url_or_path")
        )
        if supplemental_url:
            return IpumsExtractRequest(
                collection=catalog.collection,
                api_family=catalog.api_family,
                payload={
                    "collection": catalog.collection,
                    "description": str(raw.get("description") or "AutoResearch IPUMS NHGIS supplemental download"),
                    "supplementalUrl": supplemental_url,
                },
                docs_url=catalog.docs_url,
                metadata_guidance_url=catalog.metadata_guidance_url,
                source_kind=catalog.default_source_kind,
                supplemental_url=supplemental_url,
            )
        payload = _normalize_nhgis_payload(raw, catalog)
        return IpumsExtractRequest(
            collection=catalog.collection,
            api_family=catalog.api_family,
            payload=payload,
            docs_url=catalog.docs_url,
            metadata_guidance_url=catalog.metadata_guidance_url,
            source_kind=catalog.default_source_kind,
        )
    if catalog.api_family == API_FAMILY_IHGIS:
        payload = _normalize_ihgis_payload(raw, catalog)
        return IpumsExtractRequest(
            collection=catalog.collection,
            api_family=catalog.api_family,
            payload=payload,
            docs_url=catalog.docs_url,
            metadata_guidance_url=catalog.metadata_guidance_url,
            source_kind=catalog.default_source_kind,
        )
    raise ValueError(f"unsupported IPUMS API family: {catalog.api_family}")


def validate_ipums_extract_request(request: dict[str, Any] | IpumsExtractRequest) -> list[IpumsRequestIssue]:
    try:
        normalized = request if isinstance(request, IpumsExtractRequest) else normalize_ipums_extract_request(request)
    except ValueError as e:
        return [IpumsRequestIssue("request", str(e))]
    issues: list[IpumsRequestIssue] = []
    if normalized.api_family == API_FAMILY_MICRODATA:
        if not _mapping_from_names(normalized.payload.get("samples")):
            issues.append(IpumsRequestIssue("samples", "microdata requests require at least one exact sample ID"))
        if not _mapping_from_names(normalized.payload.get("variables")):
            issues.append(IpumsRequestIssue("variables", "microdata requests require at least one exact variable mnemonic"))
    elif normalized.api_family == API_FAMILY_NHGIS and not normalized.is_supplemental:
        if not any(normalized.payload.get(key) for key in ("datasets", "timeSeriesTables", "shapefiles")):
            issues.append(
                IpumsRequestIssue("datasets", "NHGIS requests require datasets, timeSeriesTables, shapefiles, or supplemental_url")
            )
        issues.extend(_validate_nhgis_payload(normalized.payload))
    elif normalized.api_family == API_FAMILY_IHGIS:
        if not normalized.payload.get("datasets"):
            issues.append(IpumsRequestIssue("datasets", "IHGIS requests require datasets"))
        issues.extend(_validate_ihgis_payload(normalized.payload))
    return issues


def supplemental_request_from_url(url: str) -> dict[str, Any] | None:
    supplemental_url = normalize_nhgis_supplemental_url(url)
    if not supplemental_url:
        return None
    digest = hashlib.sha256(supplemental_url.encode("utf-8")).hexdigest()[:12]
    return {
        "collection": "nhgis",
        "supplemental_url": supplemental_url,
        "description": f"AutoResearch NHGIS supplemental download {digest}",
    }


def normalize_nhgis_supplemental_url(value: Any) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    parsed = urllib.parse.urlparse(raw)
    if parsed.netloc == "api.ipums.org" and parsed.path.startswith("/supplemental-data/nhgis/"):
        return raw
    if parsed.netloc == "secure-assets.ipums.org" and parsed.path.startswith("/nhgis/"):
        path = parsed.path.removeprefix("/")
        return urllib.parse.urlunparse(("https", "api.ipums.org", f"/supplemental-data/{path}", "", parsed.query, ""))
    return None


def _normalize_microdata_payload(raw: dict[str, Any], catalog: IpumsCollection) -> dict[str, Any]:
    samples = _mapping_from_names(raw.get("samples"))
    variables = _mapping_from_names(raw.get("variables"))
    if not samples:
        raise ValueError("IPUMS microdata extract request missing samples")
    if not variables:
        raise ValueError("IPUMS microdata extract request missing variables")
    data_structure = _normalize_data_structure(raw.get("dataStructure") or raw.get("data_structure"), raw)
    payload: dict[str, Any] = {
        "collection": catalog.collection,
        "description": str(raw.get("description") or "AutoResearch IPUMS extract").strip(),
        "dataStructure": data_structure,
        "dataFormat": str(raw.get("dataFormat") or raw.get("data_format") or "fixed_width").strip(),
        "samples": samples,
        "variables": variables,
    }
    for optional in ("caseSelectWho", "sampleMembers", "timeUseVariables"):
        value = raw.get(optional)
        if value is not None:
            payload[optional] = value
    return payload


def _normalize_nhgis_payload(raw: dict[str, Any], catalog: IpumsCollection) -> dict[str, Any]:
    payload = _copy_payload_fields(
        raw,
        (
            "datasets",
            "timeSeriesTables",
            "time_series_tables",
            "shapefiles",
            "description",
            "dataFormat",
            "data_format",
            "breakdownAndDataTypeLayout",
            "breakdown_and_data_type_layout",
            "timeSeriesTableLayout",
            "time_series_table_layout",
            "geographicExtents",
            "geographic_extents",
        ),
    )
    payload["collection"] = catalog.collection
    payload.setdefault("description", "AutoResearch IPUMS NHGIS extract")
    _rename(payload, "time_series_tables", "timeSeriesTables")
    _rename(payload, "data_format", "dataFormat")
    _rename(payload, "breakdown_and_data_type_layout", "breakdownAndDataTypeLayout")
    _rename(payload, "time_series_table_layout", "timeSeriesTableLayout")
    _rename(payload, "geographic_extents", "geographicExtents")
    if payload.get("datasets") or payload.get("timeSeriesTables"):
        payload.setdefault("dataFormat", "csv_no_header")
    return payload


def _normalize_ihgis_payload(raw: dict[str, Any], catalog: IpumsCollection) -> dict[str, Any]:
    payload = _copy_payload_fields(raw, ("datasets", "description"))
    payload["collection"] = catalog.collection
    payload.setdefault("description", "AutoResearch IPUMS IHGIS extract")
    return payload


def _validate_nhgis_payload(payload: dict[str, Any]) -> list[IpumsRequestIssue]:
    issues: list[IpumsRequestIssue] = []
    datasets = payload.get("datasets")
    if isinstance(datasets, dict):
        for name, spec in datasets.items():
            if not isinstance(spec, dict):
                issues.append(IpumsRequestIssue(f"datasets.{name}", "dataset spec must be an object"))
                continue
            if not spec.get("dataTables"):
                issues.append(IpumsRequestIssue(f"datasets.{name}.dataTables", "NHGIS dataset selections require dataTables"))
            if not spec.get("geogLevels"):
                issues.append(IpumsRequestIssue(f"datasets.{name}.geogLevels", "NHGIS dataset selections require geogLevels"))
    time_series = payload.get("timeSeriesTables")
    if isinstance(time_series, dict):
        for name, spec in time_series.items():
            if not isinstance(spec, dict):
                issues.append(IpumsRequestIssue(f"timeSeriesTables.{name}", "time-series table spec must be an object"))
                continue
            if not spec.get("geogLevels"):
                issues.append(IpumsRequestIssue(f"timeSeriesTables.{name}.geogLevels", "NHGIS time-series selections require geogLevels"))
    return issues


def _validate_ihgis_payload(payload: dict[str, Any]) -> list[IpumsRequestIssue]:
    issues: list[IpumsRequestIssue] = []
    datasets = payload.get("datasets")
    if isinstance(datasets, dict):
        for name, spec in datasets.items():
            if not isinstance(spec, dict):
                issues.append(IpumsRequestIssue(f"datasets.{name}", "dataset spec must be an object"))
                continue
            if not spec.get("dataTables"):
                issues.append(IpumsRequestIssue(f"datasets.{name}.dataTables", "IHGIS dataset selections require dataTables"))
            if not spec.get("tabulationGeographies"):
                issues.append(
                    IpumsRequestIssue(
                        f"datasets.{name}.tabulationGeographies",
                        "IHGIS dataset selections require tabulationGeographies",
                    )
                )
    return issues


def _mapping_from_names(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return {str(k): (v if isinstance(v, dict) else {}) for k, v in value.items() if str(k).strip()}
    if isinstance(value, list):
        return {str(item): {} for item in value if str(item).strip()}
    return {}


def _normalize_data_structure(value: Any, raw: dict[str, Any]) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    text = str(value or "").strip().lower()
    if text == "hierarchical":
        return {"hierarchical": {}}
    if text == "rectangular" or not text:
        return {"rectangular": {"on": str(raw.get("rectangular_on") or "P")}}
    return {"rectangular": {"on": str(raw.get("rectangular_on") or "P")}}


def _copy_payload_fields(raw: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: raw[field] for field in fields if field in raw and raw[field] is not None}


def _rename(payload: dict[str, Any], old: str, new: str) -> None:
    if old in payload and new not in payload:
        payload[new] = payload.pop(old)
