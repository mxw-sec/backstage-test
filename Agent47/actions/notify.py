"""
actions/notify.py
Notification dispatch for Slack and ticket systems.

All methods are no-ops if the integration is not configured.
Configure via config/settings.yaml + environment variables.

Slack:  SLACK_WEBHOOK_URL env var or settings.yaml actions.slack.webhook_url
Tickets: settings.yaml actions.tickets (jira/github/linear)
"""
import logging
import os
from typing import Optional

logger = logging.getLogger("agent47.actions.notify")

# Tier → color mapping for Slack message attachments
TIER_COLORS = {
    "P0": "#FF0000",   # red
    "P1": "#FF6600",   # orange
    "P2": "#FFCC00",   # yellow
    "P3": "#36A64F",   # green
    "P4": "#AAAAAA",   # grey
}

TIER_EMOJI = {
    "P0": "🚨",
    "P1": "🔴",
    "P2": "🟡",
    "P3": "🔵",
    "P4": "⚪",
}


class NotificationDispatcher:
    """Dispatches notifications to Slack and ticket systems."""

    def __init__(self, settings: dict):
        slack_cfg = settings.get("actions", {}).get("slack", {})
        tickets_cfg = settings.get("actions", {}).get("tickets", {})

        self.slack_enabled = slack_cfg.get("enabled", False)
        self.slack_webhook = (
            os.environ.get("SLACK_WEBHOOK_URL")
            or slack_cfg.get("webhook_url", "")
        )
        self.sev0_channel = slack_cfg.get("sev0_channel", "#sev0")
        self.incidents_channel = slack_cfg.get("incidents_channel", "#incidents")
        self.alerts_channel = slack_cfg.get("alerts_channel", "#alerts")
        self.monitoring_channel = slack_cfg.get("monitoring_channel", "#monitoring")

        self.tickets_enabled = tickets_cfg.get("enabled", False)
        self.ticket_provider = tickets_cfg.get("provider", "jira")
        self.ticket_project = tickets_cfg.get("project_key", "OPS")
        self.ticket_api_url = os.environ.get("TICKET_API_URL") or tickets_cfg.get("api_url", "")
        self.ticket_api_token = os.environ.get("TICKET_API_TOKEN") or tickets_cfg.get("api_token", "")

    # --- Slack notifications ---

    async def slack_sev0(self, context: dict) -> bool:
        """Post P0 alert to #sev0 with @channel."""
        return await self._send_slack(
            context=context,
            channel=self.sev0_channel,
            extra_text="@channel SEV0 — ALL HANDS",
        )

    async def slack_incidents(self, context: dict) -> bool:
        """Post P1 alert to #incidents."""
        return await self._send_slack(context=context, channel=self.incidents_channel)

    async def slack_alerts(self, context: dict) -> bool:
        """Post P2 alert to #alerts."""
        return await self._send_slack(context=context, channel=self.alerts_channel)

    async def slack_monitoring(self, context: dict) -> bool:
        """Post P3 alert to #monitoring."""
        return await self._send_slack(context=context, channel=self.monitoring_channel)

    async def _send_slack(
        self,
        context: dict,
        channel: str,
        extra_text: str = "",
    ) -> bool:
        if not self.slack_enabled:
            logger.debug("Slack disabled — skipping notification to %s", channel)
            return False
        if not self.slack_webhook:
            logger.warning("Slack webhook URL not configured — set SLACK_WEBHOOK_URL")
            return False

        alert = context["alert"]
        tier = context["tier"]
        confidence = context.get("confidence", 0)
        reasoning = context.get("reasoning", "")
        group_count = context.get("group_count", 1)
        group_suffix = f" (group of {group_count})" if group_count > 1 else ""
        review_flag = " ⚠️ NEEDS HUMAN REVIEW" if context.get("needs_human_review") else ""
        emoji = TIER_EMOJI.get(tier, "")

        text_parts = []
        if extra_text:
            text_parts.append(extra_text)
        text_parts.append(
            f"*Service*: `{alert.get('service', 'unknown')}`  "
            f"*Env*: `{alert.get('environment', 'unknown')}`\n"
            f"*Reasoning*: {reasoning}"
        )
        if alert.get("body"):
            text_parts.append(f"*Details*: {str(alert['body'])[:200]}")

        payload = {
            "channel": channel,
            "attachments": [{
                "color": TIER_COLORS.get(tier, "#AAAAAA"),
                "title": f"{emoji} [{tier}]{review_flag} {alert.get('title', 'Alert')}{group_suffix}",
                "text": "\n".join(text_parts),
                "footer": f"Agent47 | {alert.get('source', 'unknown')} | ID: {alert.get('id', '')}",
                "fields": [
                    {"title": "Tier", "value": tier, "short": True},
                    {"title": "Confidence", "value": f"{confidence:.0%}", "short": True},
                ],
                "ts": int(__import__("time").time()),
            }],
        }

        try:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    self.slack_webhook,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=3),
                ) as resp:
                    success = resp.status == 200
                    if not success:
                        logger.warning(
                            "Slack returned %d for channel %s", resp.status, channel
                        )
                    return success
        except Exception as e:
            logger.error("Slack notification failed: %s", e)
            return False

    # --- Ticket creation ---

    async def create_ticket(self, context: dict, priority: str) -> Optional[str]:
        """
        Create an incident ticket. Returns ticket ID/URL or None if disabled.
        Provider-specific implementation stub — configure in settings.yaml.
        """
        if not self.tickets_enabled:
            logger.debug("Ticket creation disabled")
            return None

        alert = context["alert"]
        title = f"[{priority}] {alert.get('title', 'Alert')} — {alert.get('service', 'unknown')}"

        logger.info(
            "Ticket creation: provider=%s project=%s priority=%s title=%r",
            self.ticket_provider, self.ticket_project, priority, title,
        )

        # Provider-specific implementations:
        if self.ticket_provider == "jira":
            return await self._create_jira_ticket(title, priority, context)
        elif self.ticket_provider == "github":
            return await self._create_github_issue(title, priority, context)
        else:
            logger.warning("Unknown ticket provider: %s", self.ticket_provider)
            return None

    async def _create_jira_ticket(self, title: str, priority: str, context: dict) -> Optional[str]:
        """Jira ticket creation stub. Configure api_url and api_token in settings."""
        if not self.ticket_api_url or not self.ticket_api_token:
            logger.debug("Jira not configured (missing api_url or api_token)")
            return None

        alert = context["alert"]
        body = {
            "fields": {
                "project": {"key": self.ticket_project},
                "summary": title,
                "description": {
                    "type": "doc", "version": 1,
                    "content": [{"type": "paragraph", "content": [
                        {"type": "text", "text": f"Service: {alert.get('service')}\n"
                                                  f"Environment: {alert.get('environment')}\n"
                                                  f"Reasoning: {context.get('reasoning')}\n"
                                                  f"Alert ID: {alert.get('id')}"}
                    ]}],
                },
                "issuetype": {"name": "Incident"},
                "priority": {"name": {"P0": "Highest", "P1": "High", "P2": "Medium", "P3": "Low"}.get(priority, "Medium")},
            }
        }
        try:
            import aiohttp
            headers = {"Authorization": f"Bearer {self.ticket_api_token}", "Content-Type": "application/json"}
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{self.ticket_api_url}/rest/api/3/issue",
                    json=body, headers=headers,
                    timeout=aiohttp.ClientTimeout(total=5),
                ) as resp:
                    if resp.status in (200, 201):
                        data = await resp.json()
                        ticket_id = data.get("key", "UNKNOWN")
                        logger.info("Jira ticket created: %s", ticket_id)
                        return ticket_id
                    else:
                        logger.error("Jira returned %d", resp.status)
                        return None
        except Exception as e:
            logger.error("Jira ticket creation failed: %s", e)
            return None

    async def _create_github_issue(self, title: str, priority: str, context: dict) -> Optional[str]:
        """GitHub issue creation stub."""
        logger.info("GitHub issue creation stub for: %s", title)
        return None
