"""
sources/coralogix.py
Coralogix alert source adapter.

Handles Coralogix outbound webhook format (alert notifications).
Coralogix docs: https://coralogix.com/docs/alert-notifications-with-webhooks/

Payload structure:
{
  "alert_id": "...",
  "name": "Alert Name",
  "description": "What triggered this alert",
  "severity": 5,               // numeric 1-6: debug/verbose/info/warning/error/critical
  "application_name": "...",   // maps to alert.service
  "subsystem_name": "...",     // secondary service context
  "labels": {"env": "prod"},  // custom labels
  "timestamp": "ISO8601",
  "log_entries": [{"text": "...", "timestamp": "..."}]
}
"""
import logging

from fastapi import HTTPException, Request

from sources.base import AlertSource

logger = logging.getLogger("agent47.sources.coralogix")

# Coralogix numeric severity → canonical severity hint
CORALOGIX_SEVERITY_MAP = {
    1: "debug",
    2: "verbose",
    3: "info",
    4: "warning",
    5: "error",
    6: "critical",
}


class CoralogixSource(AlertSource):
    """Coralogix-specific alert parser and route handler."""

    def _register_routes(self):
        path = self.settings.get("path", "/webhook/coralogix")
        api_key = self.settings.get("api_key", "")

        @self.router.post(path, tags=["sources"])
        async def receive_coralogix(request: Request):
            if api_key:
                provided = request.headers.get("X-API-Key", "")
                if provided != api_key:
                    raise HTTPException(status_code=401, detail="Invalid Coralogix API key")

            payload = await request.json()
            alert = self.normalize(payload)

            pipeline = request.app.state.pipeline
            result = await pipeline.process_alert(alert, source="coralogix")

            return {
                "status": "accepted",
                "alert_id": alert.get("id"),
                "tier": result.get("tier"),
                "confidence": result.get("confidence"),
            }

    def normalize(self, raw: dict) -> dict:
        severity_num = raw.get("severity", 3)
        severity_hint = CORALOGIX_SEVERITY_MAP.get(int(severity_num), "unknown")

        # Build body from description + first log entry preview
        description = raw.get("description", "")
        log_entries = raw.get("log_entries", [])
        log_preview = ""
        if log_entries and isinstance(log_entries, list):
            first = log_entries[0]
            if isinstance(first, dict):
                log_text = str(first.get("text", ""))[:300]
                if log_text:
                    log_preview = f"\nLog sample: {log_text}"

        body = f"{description}{log_preview}".strip()

        # Extract environment from labels or infer from subsystem
        labels = raw.get("labels", {}) or {}
        environment = (
            labels.get("environment")
            or labels.get("env")
            or labels.get("deployment")
            or "production"
        ).lower()

        return {
            "id":            raw.get("alert_id"),
            "title":         raw.get("name", "Coralogix Alert"),
            "body":          body,
            "severity_hint": severity_hint,
            "service":       (raw.get("application_name") or raw.get("subsystem_name") or "unknown").lower(),
            "environment":   environment,
            "tags":          {
                **labels,
                "subsystem": raw.get("subsystem_name", ""),
                "coralogix_alert_id": raw.get("alert_id", ""),
            },
            "timestamp_utc": raw.get("timestamp"),
            "raw":           raw,
        }
