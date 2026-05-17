"""Provider registry for credential-aware data access."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProviderConfig:
    id: str
    display_name: str
    env_var: str
    docs_domains: tuple[str, ...]
    docs_url: str
    connector: str


PROVIDERS: dict[str, ProviderConfig] = {
    "ipums": ProviderConfig(
        id="ipums",
        display_name="IPUMS",
        env_var="IPUMS_API_KEY",
        docs_domains=("developer.ipums.org", "account.ipums.org", "ipums.org"),
        docs_url="https://developer.ipums.org/docs/v2/workflows/create_extracts/microdata/",
        connector="auto_research.data_sources.ipums",
    ),
}


def get_provider(provider_id: str) -> ProviderConfig:
    try:
        return PROVIDERS[provider_id]
    except KeyError as e:
        raise ValueError(f"unknown data provider: {provider_id}") from e
