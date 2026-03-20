# Skill: Tier Actions
# ====================
# How Agent47 responds to each severity tier.
# Implementation: actions/router.py, actions/notify.py, actions/escalate.py
# Configuration: config/settings.yaml → actions section

## Tier Action Summary

| Tier | SLA | Squadcast | Slack | Ticket | Bridge |
|------|-----|-----------|-------|--------|--------|
| P0 | 2 min | CRITICAL page | #sev0 + @channel | P0 highest | Yes (if enabled) |
| P1 | 5 min | HIGH page | #incidents | P1 high | No |
| P2 | 30 min | None | #alerts | P2 medium | No |
| P3 | 4 hr | None | #monitoring | P3 low | No |
| P4 | 24 hr | None | None | None | No |

## Squadcast Integration

### Setup
1. Get your API key from Squadcast: Settings → Integrations → API
2. Set `SQUADCAST_API_KEY` environment variable
3. Add `squadcast_service` field to each P0/P1 system in `config/critical_systems.md`

### Service Routing
Each P0/P1 system in `config/critical_systems.md` has a `squadcast_service` field.
This maps the alert to the correct Squadcast escalation policy for that service.

If the system is not found in the registry, Agent47 falls back to:
- `actions.squadcast.default_p0_service` (settings.yaml) for P0
- `actions.squadcast.default_p1_service` (settings.yaml) for P1

### Urgency Levels
- P0: CRITICAL urgency → pages primary AND secondary on-call
- P1: HIGH urgency → pages primary on-call only

## Slack Integration

### Setup
1. Create an incoming webhook in your Slack workspace
2. Set `SLACK_WEBHOOK_URL` environment variable
3. Set `actions.slack.enabled: true` in settings.yaml
4. Configure channel names in settings.yaml

### Message Format
Slack messages include:
- Tier badge + emoji (🚨P0, 🔴P1, 🟡P2, 🔵P3)
- Alert title + group context ("group of N" if applicable)
- ⚠️ NEEDS HUMAN REVIEW flag if AI confidence <70%
- Service, environment, reasoning
- Confidence percentage
- Alert ID and source

### Channels
| Tier | Default Channel | Override in settings.yaml |
|------|----------------|--------------------------|
| P0 | #sev0 | actions.slack.sev0_channel |
| P1 | #incidents | actions.slack.incidents_channel |
| P2 | #alerts | actions.slack.alerts_channel |
| P3 | #monitoring | actions.slack.monitoring_channel |

## Ticket Creation

### Supported Providers
- **Jira**: REST API v3. Requires `api_url` + `TICKET_API_TOKEN` env var.
- **GitHub Issues**: Stub (extend _create_github_issue in actions/notify.py)
- **Linear**: Not implemented yet (add similar to GitHub stub)

### Ticket Priority Mapping
| Tier | Jira Priority |
|------|--------------|
| P0 | Highest |
| P1 | High |
| P2 | Medium |
| P3 | Low |

## War Room Bridge (P0 only)

When `actions.bridge.enabled: true` in settings.yaml:
- P0 alerts trigger an attempt to open a collaboration bridge
- Currently supports: `slack_huddle` (stub)
- Extend `actions/escalate.py → open_bridge()` for Zoom/Teams/etc.

## Adding a New Action Type

To add a new action (e.g., send an SMS, call a webhook):

1. Add the action method to `actions/notify.py` or `actions/escalate.py`
2. Call it from the appropriate tier in `actions/router.py`
3. Add configuration in `config/settings.yaml`

Example — adding SMS via Twilio:
```python
# In actions/notify.py
async def send_sms(self, context: dict, phone: str) -> bool:
    # implement via aiohttp to Twilio API
    ...

# In actions/router.py — P0 block:
tasks = [
    self.escalator.page_oncall(context, urgency="critical"),
    self.notifier.slack_sev0(context),
    self.notifier.send_sms(context, phone="+1-555-0100"),  # add this line
    ...
]
action_names = [..., "sms_page"]  # add this
```

## Action Failure Handling
All actions run in parallel (`asyncio.gather`). If one fails:
- The failure is logged (ERROR level)
- Other actions in the same tier still complete
- The decision record shows only the actions that succeeded
- The failed action is NOT retried (retries would delay the 3s SLA)

## Testing Actions
Test each action in isolation before enabling in production:

```bash
# Test Slack
curl -X POST $SLACK_WEBHOOK_URL \
  -H 'Content-type: application/json' \
  -d '{"text": "Agent47 test message"}'

# Test Squadcast (trigger then resolve)
curl -X POST "https://api.squadcast.com/v2/incidents/api/$SQUADCAST_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"message": "Agent47 test incident", "status": "trigger"}'
```
