"""
actions/router.py
Tier-based action dispatcher.

Routes classified alerts to the appropriate notification and escalation
actions based on tier. All actions within a tier execute in parallel
via asyncio.gather for maximum speed.

Tier → Action mapping (from config/tiers.md):
  P0: Squadcast CRITICAL + Slack #sev0 + bridge + ticket
  P1: Squadcast HIGH    + Slack #incidents + ticket
  P2: Slack #alerts     + ticket
  P3: Slack #monitoring + ticket
  P4: log only (no dispatch)

Edit config/tiers.md to change the conceptual definitions.
Edit this file only if you need to change which Python functions are called.
"""
import asyncio
import logging

from actions.notify import NotificationDispatcher
from actions.escalate import EscalationManager

logger = logging.getLogger("agent47.actions.router")


class ActionRouter:
    """Dispatches actions for a classified alert based on tier."""

    def __init__(self, settings: dict):
        self.notifier = NotificationDispatcher(settings)
        self.escalator = EscalationManager(settings)

    async def route(
        self,
        alert: dict,
        classification,
        group_id: str,
        group_count: int,
        is_duplicate: bool,
    ) -> dict:
        """
        Execute all tier-appropriate actions in parallel.
        Returns {"actions": [list of action names taken]}.
        """
        tier = classification.tier
        context = {
            "alert": alert,
            "tier": tier,
            "confidence": classification.confidence,
            "reasoning": classification.reasoning,
            "group_id": group_id,
            "group_count": group_count,
            "is_duplicate": is_duplicate,
            "needs_human_review": classification.needs_human_review,
        }

        tasks = []
        action_names = []

        if tier == "P0":
            tasks = [
                self.escalator.page_oncall(context, urgency="critical"),
                self.escalator.open_bridge(context),
                self.notifier.slack_sev0(context),
                self.notifier.create_ticket(context, priority="P0"),
            ]
            action_names = [
                "squadcast_critical_page",
                "bridge_open",
                "slack_sev0",
                "ticket_p0",
            ]

        elif tier == "P1":
            tasks = [
                self.escalator.page_oncall(context, urgency="high"),
                self.notifier.slack_incidents(context),
                self.notifier.create_ticket(context, priority="P1"),
            ]
            action_names = [
                "squadcast_high_page",
                "slack_incidents",
                "ticket_p1",
            ]

        elif tier == "P2":
            tasks = [
                self.notifier.slack_alerts(context),
                self.notifier.create_ticket(context, priority="P2"),
            ]
            action_names = [
                "slack_alerts",
                "ticket_p2",
            ]

        elif tier == "P3":
            tasks = [
                self.notifier.slack_monitoring(context),
                self.notifier.create_ticket(context, priority="P3"),
            ]
            action_names = [
                "slack_monitoring",
                "ticket_p3",
            ]

        elif tier == "P4":
            # Log only — no active dispatch
            return {"actions": ["log_only"]}

        if not tasks:
            return {"actions": []}

        # Execute all actions in parallel — never let one action block another
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Log any action failures without raising (we still need to log the decision)
        successful = []
        for name, result in zip(action_names, results):
            if isinstance(result, Exception):
                logger.error("Action '%s' failed: %s", name, result)
            else:
                successful.append(name)

        return {"actions": successful}
