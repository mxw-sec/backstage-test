"""
sources/base.py
Abstract base class for all alert sources.

Every source must implement normalize() to convert provider-specific
payloads to the canonical Alert schema. The router is registered via
_register_routes() and mounted in agent47.py.

To add a new source: see skills/sources.md
"""
from abc import ABC, abstractmethod
from fastapi import APIRouter


class AlertSource(ABC):
    """
    Base class for all alert sources.

    Subclass this and implement:
      - _register_routes(): register POST endpoint(s) on self.router
      - normalize(raw): convert raw payload → canonical alert dict

    Canonical alert schema:
      id             str   UUID (generated if not in payload)
      source         str   source name: "webhook", "coralogix", etc.
      title          str   alert title / name
      body           str   description / message / details
      severity_hint  str   raw severity from source: "critical", "error", "warning", etc.
      service        str   service / application name generating the alert
      environment    str   "production", "staging", "dev", etc.
      tags           dict  key-value metadata labels
      timestamp_utc  str   ISO8601 UTC timestamp
      raw            dict  original unmodified payload (for debugging)
    """

    def __init__(self, settings: dict):
        self.settings = settings
        self.router = APIRouter()
        self._register_routes()

    @abstractmethod
    def _register_routes(self) -> None:
        """Register FastAPI route(s) on self.router."""
        ...

    @abstractmethod
    def normalize(self, raw: dict) -> dict:
        """
        Convert source-specific payload to canonical alert schema.
        Must return a dict with at minimum: title, body, severity_hint,
        service, environment. Other fields will be filled with defaults
        by the triage pipeline if missing.
        """
        ...
