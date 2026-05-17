"""Credential declarations and runtime lookup for data providers."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class CredentialSpec:
    provider: str
    env_var: str
    display_name: str
    purpose: str
    docs_url: str


class CredentialRequired(RuntimeError):
    """Raised when a stage needs a credential that is not available in env."""

    def __init__(self, spec: CredentialSpec, *, stage: str | None = None):
        self.spec = spec
        self.provider = spec.provider
        self.env_var = spec.env_var
        self.display_name = spec.display_name
        self.purpose = spec.purpose
        self.docs_url = spec.docs_url
        self.stage = stage
        super().__init__(f"{spec.display_name} is required for {spec.purpose}.")


IPUMS_CREDENTIAL = CredentialSpec(
    provider="ipums",
    env_var="IPUMS_API_KEY",
    display_name="IPUMS API Key",
    purpose="Submit and download IPUMS data extracts",
    docs_url="https://developer.ipums.org/docs/v2/workflows/create_extracts/microdata/",
)

ANTHROPIC_CREDENTIAL = CredentialSpec(
    provider="anthropic",
    env_var="ANTHROPIC_API_KEY",
    display_name="Anthropic API Key",
    purpose="Run AutoResearch through the Anthropic API provider mode",
    docs_url="https://docs.anthropic.com/en/api/admin-api/apikeys/get-api-key",
)

OPENAI_CREDENTIAL = CredentialSpec(
    provider="openai",
    env_var="OPENAI_API_KEY",
    display_name="OpenAI API Key",
    purpose="Run AutoResearch through the OpenAI API provider mode",
    docs_url="https://platform.openai.com/api-keys",
)


def get_env_credential(spec: CredentialSpec) -> str | None:
    value = os.environ.get(spec.env_var, "").strip()
    return value or None


def require_credential(spec: CredentialSpec, *, stage: str | None = None) -> str:
    value = get_env_credential(spec)
    if value is None:
        raise CredentialRequired(spec, stage=stage)
    return value
