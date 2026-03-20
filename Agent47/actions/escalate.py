"""
actions/escalate.py
Escalation management via Squadcast.

Squadcast is used for P0 and P1 alert paging.
Configure per-system service IDs in config/critical_systems.md.
Global settings in config/settings.yaml under actions.squadcast.

Environment variables:
  SQUADCAST_API_KEY  — Squadcast API key (required for paging)

Squadcast API docs: https://apidocs.squadcast.com/
"""
import logging
import os
from typing import Optional

logger = logging.getLogger("agent47.actions.escalate")


class EscalationManager:
    """Manages incident escalation via Squadcast."""

    def __init__(self, settings: dict):
        squadcast_cfg = settings.get("actions", {}).get("squadcast", {})
        bridge_cfg = settings.get("actions", {}).get("bridge", {})

        self.squadcast_enabled = squadcast_cfg.get("enabled", False)
        self.api_key = (
            os.environ.get("SQUADCAST_API_KEY")
            or squadcast_cfg.get("api_key", "")
        )
        self.api_url = squadcast_cfg.get(
            "api_url", "https://platform.squadcast.com/api/public/v1"
        )
        self.default_p0_service = squadcast_cfg.get("default_p0_service", "")
        self.default_p1_service = squadcast_cfg.get("default_p1_service", "")

        self.bridge_enabled = bridge_cfg.get("enabled", False)
        self.bridge_provider = bridge_cfg.get("provider", "slack_huddle")
        self.bridge_channel = bridge_cfg.get("channel", "#sev0")

    async def page_oncall(
        self,
        context: dict,
        urgency: str = "high",
    ) -> bool:
        """
        Trigger a Squadcast incident for P0/P1 alerts.

        urgency: "critical" (P0 — pages primary + secondary on-call)
                 "high" (P1 — pages primary on-call)
        """
        if not self.squadcast_enabled:
            logger.debug("Squadcast disabled — skipping page")
            return False
        if not self.api_key:
            logger.warning("Squadcast API key not configured — set SQUADCAST_API_KEY")
            return False

        alert = context["alert"]
        tier = context["tier"]

        # Determine which Squadcast service to route to
        squadcast_service = self._resolve_squadcast_service(alert, tier)
        if not squadcast_service:
            logger.warning(
                "No Squadcast service ID found for alert from '%s' (tier=%s)",
                alert.get("service"), tier,
            )
            return False

        incident_title = f"[{tier}] {alert.get('title', 'Alert')}"
        incident_message = (
            f"Service: {alert.get('service', 'unknown')}\n"
            f"Environment: {alert.get('environment', 'unknown')}\n"
            f"Reasoning: {context.get('reasoning', '')}\n"
            f"Confidence: {context.get('confidence', 0):.0%}\n"
            f"Alert ID: {alert.get('id', '')}\n"
            f"Source: {alert.get('source', 'unknown')}"
        )

        return await self._trigger_squadcast_incident(
            service_id=squadcast_service,
            title=incident_title,
            message=incident_message,
            status="trigger",
            tags={
                "tier": tier,
                "service": alert.get("service", "unknown"),
                "environment": alert.get("environment", "unknown"),
                "source": alert.get("source", "unknown"),
            },
        )

    async def open_bridge(self, context: dict) -> bool:
        """
        Open a war-room bridge for P0 incidents.
        Currently supports: Slack huddle trigger (stub).
        """
        if not self.bridge_enabled:
            logger.debug("Bridge calls disabled")
            return False

        alert = context["alert"]
        logger.info(
            "Bridge: opening %s bridge in %s for P0 alert '%s'",
            self.bridge_provider, self.bridge_channel, alert.get("title"),
        )

        if self.bridge_provider == "slack_huddle":
            # Slack API huddle creation requires app-level permissions
            # This is a stub — implement with Slack Web API if needed
            logger.info(
                "Slack huddle stub: would start huddle in %s for '%s'",
                self.bridge_channel, alert.get("title"),
            )
            return True

        logger.warning("Unknown bridge provider: %s", self.bridge_provider)
        return False

    def _resolve_squadcast_service(self, alert: dict, tier: str) -> Optional[str]:
        """
        Look up the Squadcast service ID for this alert.

        Priority:
          1. alert.tags["squadcast_service"] (set by source adapter from critical_systems.md)
          2. default service from settings.yaml
        """
        tags = alert.get("tags", {})

        # Source adapters can embed squadcast_service from critical_systems.md
        if isinstance(tags, dict):
            service_id = tags.get("squadcast_service")
            if service_id:
                return service_id

        # Fall back to defaults from settings
        if tier == "P0":
            return self.default_p0_service
        elif tier == "P1":
            return self.default_p1_service

        return None

    async def _trigger_squadcast_incident(
        self,
        service_id: str,
        title: str,
        message: str,
        status: str = "trigger",
        tags: Optional[dict] = None,
    ) -> bool:
        """
        Call the Squadcast V2 alert source API to trigger an incident.

        Squadcast alert source endpoint:
        POST https://api.squadcast.com/v2/incidents/api/<api_key>
        """
        if not service_id:
            return False

        payload = {
            "message": title,
            "description": message,
            "status": status,
            "tags": tags or {},
        }

        try:
            import aiohttp
            # Squadcast alert API endpoint format
            url = f"https://api.squadcast.com/v2/incidents/api/{self.api_key}"
            headers = {"Content-Type": "application/json"}

            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=3),
                ) as resp:
                    success = resp.status in (200, 201, 202)
                    if success:
                        logger.info(
                            "Squadcast incident triggered: service=%s title=%r",
                            service_id, title,
                        )
                    else:
                        body = await resp.text()
                        logger.error(
                            "Squadcast returned %d: %s", resp.status, body[:200]
                        )
                    return success

        except Exception as e:
            logger.error("Squadcast API call failed: %s", e)
            return False
