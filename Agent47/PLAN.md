# Agent47 Implementation Plan
# ============================
# Archived design plan for reference. See CLAUDE.md for operational roadmap.

## Context
Build an AI-powered, always-on alert triage agent from scratch. Agent47 monitors
alert streams (webhooks, Coralogix, extensible), classifies severity (P0–P4),
groups transient alerts, checks against a critical systems list, takes tier-based
actions, and logs all decisions. Must respond in <3s, scale from 1/min to 100/s,
achieve ~99% classification accuracy, and be fully modifiable via Markdown files.

---

## Directory Structure
```
Agent47/
├── CLAUDE.md                  # ~100-line agent roadmap (operational)
├── PLAN.md                    # This file (design reference)
├── requirements.txt           # Python deps (fastapi, boto3, aiohttp, etc.)
├── agent47.py                 # FastAPI entry point
├── .env.example               # Environment variable template
├── config/
│   ├── critical_systems.md    # P0/P1/P2 scoped systems with template examples
│   ├── tiers.md               # Tier definitions, SLAs, action specs
│   ├── settings.yaml          # Runtime config (ports, thresholds, integrations)
│   └── model.yaml             # AI model config — change model_id to upgrade
├── core/
│   ├── classifier.py          # AWS Bedrock AI classifier + rule-based fallback
│   ├── grouper.py             # Alert dedup/grouping (Redis or in-memory)
│   ├── triage.py              # Main orchestration pipeline
│   └── memory.py              # JSONL logging + compaction
├── sources/
│   ├── base.py                # AlertSource ABC + canonical schema definition
│   ├── webhook.py             # Generic webhook handler
│   └── coralogix.py           # Coralogix-specific parser
├── actions/
│   ├── router.py              # Tier-to-action mapping
│   ├── notify.py              # Slack + ticket notifications
│   └── escalate.py            # Squadcast paging + bridge
├── skills/
│   ├── classification.md      # AI prompt tuning (embedded in Bedrock system prompt)
│   ├── grouping.md            # Alert grouping rules reference
│   ├── sources.md             # How to add new alert sources (~10 min)
│   ├── actions.md             # Action configuration and extension
│   └── memory.md              # Log format, compaction, metrics
└── logs/
    └── .gitkeep
```

---

## Key Design Decisions

### AI Backend: AWS Bedrock
- Model: `anthropic.claude-haiku-4-5` (configured in `config/model.yaml`)
- Auth: IAM role/instance profile — no API keys in code or config
- To upgrade model: change `model_id` in `config/model.yaml`, restart agent
- Fallback: rule-based keyword classifier if Bedrock times out

### Tier System (P0–P4)
| Tier | SLA | Squadcast | Slack | Ticket |
|------|-----|-----------|-------|--------|
| P0 | 2 min | CRITICAL | #sev0 + @channel + bridge | P0 |
| P1 | 5 min | HIGH | #incidents | P1 |
| P2 | 30 min | — | #alerts | P2 |
| P3 | 4 hr | — | #monitoring | P3 |
| P4 | 24 hr | — | — | — |

P0/P1 scope defined per-application in `config/critical_systems.md`.
Each section (P0, P1, P2) has a template block for adding new systems.

### Per-Tier System Registry (`config/critical_systems.md`)
```markdown
## P0 Systems
<!-- TEMPLATE:
- name: <service-name>
  owner: <team-name>
  squadcast_service: <service-id>
  slack_channel: "#sev0-<name>"
  description: "<purpose>"
  keywords: ["<pattern>"]
  aliases: ["<alt-name>"]
-->
- name: payment-gateway
  ...
```
Adding a system to a tier section immediately changes how its alerts are
classified — no code changes needed. Agent picks it up on next restart.

### Alert Grouping
- Key: AI-provided `group_key` (`service:category`) or title hash
- Window: 300 seconds (configurable)
- Threshold: any duplicate fingerprint within window = suppressed
- Milestones: re-notify at 5, 10, 25, 50 group members
- Backend: Redis (multi-instance) or in-memory (default)

### Scaling Strategy
- ≤10/min: inline, individual Bedrock call
- 10–600/min: asyncio gather, batch classify up to 10 per call
- >600/min: async queue, 100ms collection windows, batch of 20
- Auto-detects via 60s rolling rate window

### Memory & Compaction
- `logs/decisions.log`: JSONL, one decision per line
- `logs/memory.log`: compaction summaries + agent notes (never deleted)
- Trigger: 1000 lines → summarize oldest 500 → keep newest 500

### Notification: Squadcast (not PagerDuty)
- P0: CRITICAL urgency (pages primary + secondary)
- P1: HIGH urgency (pages primary)
- Service routing via `squadcast_service` field in `critical_systems.md`
- API key via `SQUADCAST_API_KEY` env var

---

## Processing Pipeline
```
Alert arrives (any source)
  ↓ normalize() → canonical schema
  ↓ CriticalSystemsChecker → is_critical, tier_floor
  ↓ AlertClassifier (Bedrock) → tier, confidence, reasoning, group_key
  ↓ Tier elevation (critical system floor)
  ↓ AlertGrouper → is_duplicate, group_id, group_count
  ↓ ActionRouter → dispatch tier-appropriate actions (parallel)
  ↓ MemoryManager → append JSONL decision record
  ↓ Return result (<3s)
```

---

## Verification
1. `curl -X POST /webhook/generic` with P0-scoped service → verify tier=P0, action dispatched
2. Send 5 identical alerts in 60s → verify 4 suppressed, 1 dispatched
3. 50 alerts/sec load test → verify all processed <3s, batch mode engaged
4. Add system to `config/critical_systems.md` → verify classification changes without code change
5. Change `model_id` in `config/model.yaml` → verify new model used on restart
6. `tail logs/decisions.log` → verify JSONL format with all required fields

---

## Branch
`claude/agent47-alert-triage-Wui16`
