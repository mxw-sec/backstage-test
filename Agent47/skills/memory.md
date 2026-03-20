# Skill: Memory, Logging, and Compaction
# ========================================
# How Agent47 logs decisions, maintains memory, and compacts old data.
# Implementation: core/memory.py
# Configuration: config/settings.yaml → logging section

## Decision Log (logs/decisions.log)

### Format
One JSON object per line (JSONL). Each line is a complete decision record:

```json
{
  "timestamp": "2024-01-15T14:32:11.442Z",
  "alert_id": "a3f2b1c4-...",
  "service": "payment-gateway",
  "title": "Payment service: 0 healthy pods in production",
  "source": "coralogix",
  "environment": "production",
  "tier": "P0",
  "confidence": 0.97,
  "reasoning": "P0-scoped system completely unavailable in production",
  "is_transient": false,
  "is_duplicate": false,
  "group_id": "a47:g:payment-gateway:outage",
  "group_count": 1,
  "is_critical_system": true,
  "critical_system_matched": "payment-gateway",
  "needs_human_review": false,
  "actions_taken": ["squadcast_critical_page", "slack_sev0", "ticket_p0"],
  "classifier_latency_ms": 412,
  "classifier_model": "anthropic.claude-haiku-4-5"
}
```

### Key Fields for Analysis
- `tier` — final severity after AI + critical system elevation
- `confidence` — AI confidence (0–1); below 0.70 triggers human review flag
- `is_duplicate` — true if this alert was suppressed (part of existing group)
- `group_count` — how many alerts in this group so far
- `is_critical_system` — whether the service matched critical_systems.md
- `actions_taken` — what was actually dispatched (failed actions omitted)
- `classifier_latency_ms` — AI response time (target: <2000ms)

## Memory Log (logs/memory.log)

Contains two types of entries:

### 1. Compaction Summaries
Generated when decisions.log hits compaction_trigger_lines (default: 1000).
Summarizes the compacted period into statistical patterns.

```json
{
  "timestamp": "2024-01-15T18:00:00Z",
  "type": "compaction",
  "lines_compacted": 500,
  "lines_retained": 500,
  "summary": {
    "total_alerts": 500,
    "tier_distribution": {"P4": 320, "P3": 110, "P2": 55, "P1": 12, "P0": 3},
    "top_services_by_volume": {"payment-gateway": 45, "auth-service": 38},
    "sources": {"coralogix": 420, "webhook": 80},
    "deduplication_rate": 0.64,
    "critical_system_rate": 0.21,
    "human_review_rate": 0.03,
    "avg_classifier_latency_ms": 387
  }
}
```

### 2. Agent Notes
Written via `memory.log_note(note, category)` for observations and patterns.

```json
{
  "timestamp": "2024-01-15T14:00:00Z",
  "type": "pattern_observation",
  "note": "payment-gateway generates ~15 alerts/hour on weekday afternoons"
}
```

## Compaction Process

Triggered automatically when `decisions.log` exceeds `compaction_trigger_lines`.

```
BEFORE compaction (1000 lines):
  decisions.log: [oldest 500 lines] [newest 500 lines]

AFTER compaction:
  memory.log: [...previous entries] [new summary of oldest 500]
  decisions.log: [newest 500 lines only]
```

This keeps decisions.log bounded while preserving long-term pattern data.

## Configuration

```yaml
logging:
  decisions_log: "logs/decisions.log"
  memory_log: "logs/memory.log"
  compaction_trigger_lines: 1000   # compact when this many lines exist
  compaction_keep_lines: 500       # retain this many lines after compaction
  log_rotation_days: 30            # rotate log files after N days (0 = disabled)
```

## Interpreting Metrics

| Metric | Healthy Range | Action if Outside |
|--------|--------------|-------------------|
| deduplication_rate | 0.40–0.80 | <0.40: low grouping, review window_seconds; >0.80: too aggressive, widen threshold |
| critical_system_rate | 0.05–0.30 | >0.30: check if non-critical services are in P0/P1 sections |
| human_review_rate | <0.05 | >0.05: AI model may need prompt tuning |
| avg_classifier_latency_ms | <1500ms | >1500ms: consider batch mode tuning or model change |
| P4 distribution | >50% | >80%: too much noise; check alert sources for verbose configs |
| P0 distribution | <0.5% | >2%: check if P0 systems section is too broad |

## Log Files in Production

### Log Rotation
Set `log_rotation_days: 30` to rotate logs daily with 30-day retention.
For high-volume (100/s), decisions.log will compact frequently — memory.log
becomes the primary long-term record.

### Disk Usage Estimate
- Each JSONL line ≈ 500–800 bytes
- At 100 alerts/s: ~50MB/hour before compaction
- After compaction (keep 500 lines): ~400KB steady state for decisions.log
- memory.log grows slowly: ~1KB per compaction cycle

### Reading Logs
```bash
# Last 10 decisions
tail -10 logs/decisions.log | python3 -m json.tool

# All P0/P1 alerts today
grep '"tier": "P[01]"' logs/decisions.log

# Summary of last compaction
tail -1 logs/memory.log | python3 -m json.tool

# Average classifier latency
cat logs/decisions.log | python3 -c "
import sys, json
lats = [json.loads(l).get('classifier_latency_ms',0) for l in sys.stdin if l.strip()]
print(f'Avg: {sum(lats)//len(lats)}ms, Max: {max(lats)}ms, Count: {len(lats)}')
"
```
