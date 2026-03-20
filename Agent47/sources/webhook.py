"""
sources/webhook.py
Generic webhook alert source.

Accepts any JSON payload via POST /webhook/generic and normalizes it
using a best-effort field mapping strategy. Handles the widest variety
of payload shapes with no configuration.

For provider-specific parsing, create a dedicated source file.
See skills/sources.md for instructions.
"""
import logging

from fastapi import HTTPException, Request

from sources.base import AlertSource

logger = logging.getLogger("agent47.sources.webhook")

# Field name candidates per canonical field — checked left to right
FIELD_MAP = {
    "title":         ["title", "name", "summary", "subject", "alert_name", "ruleName"],
    "body":          ["body", "description", "message", "details", "text", "annotations.description"],
    "severity_hint": ["severity", "priority", "level", "urgency", "status", "state"],
    "service":       ["service", "application", "app", "component", "source_app", "job", "labels.job"],
    "environment":   ["environment", "env", "deployment", "cluster", "namespace", "labels.env"],
    "tags":          ["tags", "labels", "metadata", "annotations", "attributes"],
}


def _extract(payload: dict, candidates: list, default=""):
    """Extract the first matching key from a payload dict."""
    for key in candidates:
        # Support dot-notation for nested keys (e.g. "labels.env")
        if "." in key:
            parts = key.split(".", 1)
            nested = payload.get(parts[0], {})
            if isinstance(nested, dict) and parts[1] in nested:
                return nested[parts[1]]
        elif key in payload:
            val = payload[key]
            if val is not None and val != "":
                return val
    return default


class WebhookSource(AlertSource):
    """Generic webhook handler — accepts any JSON payload."""

    def _register_routes(self):
        path = self.settings.get("path", "/webhook/generic")
        secret = self.settings.get("secret", "")
        secret_header = self.settings.get("secret_header", "X-Agent47-Secret")

        @self.router.post(path, tags=["sources"])
        async def receive_webhook(request: Request):
            # Validate secret if configured
            if secret:
                provided = request.headers.get(secret_header, "")
                if provided != secret:
                    raise HTTPException(status_code=401, detail="Invalid webhook secret")

            payload = await request.json()
            alert = self.normalize(payload)

            pipeline = request.app.state.pipeline
            result = await pipeline.process_alert(alert, source="webhook")

            return {
                "status": "accepted",
                "alert_id": alert.get("id"),
                "tier": result.get("tier"),
                "confidence": result.get("confidence"),
            }

    def normalize(self, raw: dict) -> dict:
        return {
            "title":         _extract(raw, FIELD_MAP["title"], "Untitled Alert"),
            "body":          _extract(raw, FIELD_MAP["body"], ""),
            "severity_hint": str(_extract(raw, FIELD_MAP["severity_hint"], "unknown")).lower(),
            "service":       str(_extract(raw, FIELD_MAP["service"], "unknown")).lower(),
            "environment":   str(_extract(raw, FIELD_MAP["environment"], "production")).lower(),
            "tags":          _extract(raw, FIELD_MAP["tags"], {}),
            "raw":           raw,
        }
