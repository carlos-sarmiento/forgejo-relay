"""Relay configuration: one YAML document rendered by Kalip at container start."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

DEFAULT_CONFIG_PATH = "/run/forgejo-relay/config.yaml"
CONFIG_ENV = "FORGEJO_RELAY_CONFIG"

_CONSUMER_LABEL = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
# Token digests use the shared sha256:<hex> form.
_SHA256_DIGEST = re.compile(r"^sha256:([0-9a-f]{64})$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ForgejoConfig(_Strict):
    api_base_url: str
    expected_username: Annotated[str, StringConstraints(min_length=1)]
    allowed_owners: list[str] = Field(min_length=1)
    token: Annotated[str, StringConstraints(min_length=1)]

    @field_validator("api_base_url")
    @classmethod
    def _url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("must be an http(s) URL")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("must not contain credentials, a query, or a fragment")
        return value.rstrip("/")

    @field_validator("allowed_owners")
    @classmethod
    def _owners(cls, value: list[str]) -> list[str]:
        folded = [owner.casefold() for owner in value]
        if any(not owner.strip() for owner in value):
            raise ValueError("owners must be non-empty")
        if len(set(folded)) != len(folded):
            raise ValueError("owners must be unique (case-insensitive)")
        return value

    @field_validator("token")
    @classmethod
    def _token(cls, value: str) -> str:
        if any(ch.isspace() for ch in value):
            raise ValueError("must not contain whitespace")
        return value


class WebhookConfig(_Strict):
    secret: Annotated[str, StringConstraints(min_length=32)]


class ConsumerConfig(_Strict):
    token_sha256: str

    @field_validator("token_sha256")
    @classmethod
    def _digest(cls, value: str) -> str:
        """Accept ``sha256:<64 lowercase hex>`` and keep the bare hex."""
        match = _SHA256_DIGEST.match(value)
        if match is None:
            raise ValueError("must be sha256: followed by 64 lowercase hex characters")
        return match.group(1)


class RelayConfig(_Strict):
    schema_version: Literal[1]
    forgejo: ForgejoConfig
    webhook: WebhookConfig
    consumers: dict[str, ConsumerConfig] = Field(min_length=1)

    @field_validator("consumers")
    @classmethod
    def _consumers(cls, value: dict[str, ConsumerConfig]) -> dict[str, ConsumerConfig]:
        for label in value:
            if not _CONSUMER_LABEL.match(label):
                raise ValueError("consumer labels must match ^[a-z0-9][a-z0-9-]{0,62}$")
        hashes = [consumer.token_sha256 for consumer in value.values()]
        if len(set(hashes)) != len(hashes):
            raise ValueError("consumer token hashes must be unique")
        return value


class ConfigError(Exception):
    """The configuration could not be loaded. The message never contains values."""


def config_path() -> Path:
    return Path(os.environ.get(CONFIG_ENV, DEFAULT_CONFIG_PATH))


def load_config(path: Path | str) -> RelayConfig:
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read config: {exc.strerror}") from None
    except yaml.YAMLError:
        raise ConfigError("config is not valid YAML") from None
    if not isinstance(raw, dict):
        raise ConfigError("config must be a mapping")
    try:
        return RelayConfig.model_validate(raw)
    except Exception as exc:  # pydantic.ValidationError
        raise ConfigError(_describe(exc)) from None


def _describe(exc: Exception) -> str:
    errors = getattr(exc, "errors", None)
    if not callable(errors):
        return "config invalid"
    parts = []
    for error in errors(include_input=False, include_url=False):
        location = ".".join(str(item) for item in error.get("loc", ()))
        parts.append(f"{location}: {error.get('msg', 'invalid')}")
    return "; ".join(parts) or "config invalid"
