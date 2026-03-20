# Skill: Alert Grouping
# ======================
# Describes how Agent47 groups and deduplicates transient alerts.
# Implementation: core/grouper.py
# Configuration: config/settings.yaml → grouping section

## Purpose
Alert fatigue is a real problem. When a service is unhealthy, it may generate
dozens of identical alerts per minute. Agent47 groups these into a single
active incident instead of paging the on-call team 50 times.

## How Grouping Works

### Step 1: Fingerprinting
Each alert gets a fingerprint — a stable key that identifies its "type":
- **AI-provided** (most accurate): `group_key` returned by classifier
  e.g. `a47:g:payment-gateway:outage`
- **Pre-classification fallback**: service + normalized title hash
  (strips UUIDs, IPs, numbers to find structural pattern)
  e.g. `a47:g:payment-gateway:a3f2b1c4`

### Step 2: Window Check
Each fingerprint has a time window (default: 300 seconds = 5 minutes).
- Window starts when the first alert with that fingerprint arrives.
- All subsequent matching alerts within the window are grouped.
- Window does NOT extend — it's anchored to first_seen.
- After the window expires, the next alert starts a fresh group.

### Step 3: Duplicate Determination
| Condition | Result |
|-----------|--------|
| Fingerprint not seen before | Not duplicate — creates new group |
| Fingerprint seen, within window, below cap | Duplicate — suppress actions |
| Fingerprint seen, within window, at milestone count | Not duplicate — re-notify with group context |
| Fingerprint seen, window expired | Not duplicate — fresh group |
| Group count > max_group_size (50) | Not duplicate — new sub-group |

### Milestone Re-notification
Even suppressed (duplicate) alerts trigger re-notification at these counts:
**5, 10, 25, 50** (configurable in settings.yaml: `grouping.milestone_counts`)

This tells the on-call team: "This isn't a single alert — it's an ongoing flood."

## Configuration (settings.yaml)
```yaml
grouping:
  window_seconds: 300       # How long a group stays active
  max_group_size: 50        # Max alerts per group (prevents runaway floods)
  milestone_counts: [5, 10, 25, 50]  # When to re-notify despite being duplicate
  redis_url: ""             # Leave empty for in-memory (single instance)
  redis_ttl_seconds: 3600   # Redis key expiry
```

## Storage Backends

### In-Memory (default)
- Zero dependencies — works out of the box
- Lost on restart — groups reset when agent restarts
- Single-instance only — not shared across multiple workers
- Use for: development, low volume, single-instance deployments

### Redis
- Survives restart — groups persist across agent restarts
- Shared across workers — required for multi-instance deployments
- Set `redis_url: redis://localhost:6379/0` in settings.yaml
- Use for: production, high-volume, multi-instance deployments

## Tuning Recommendations

| Scenario | Recommended window_seconds |
|----------|---------------------------|
| High-volume noisy environment | 60–120s |
| Normal production | 300s (default) |
| Low-volume, want immediate visibility | 60s |
| Recovering from outage (keep grouping) | 600–900s |

## Group Lifecycle
```
Alert #1 → NEW GROUP created (not duplicate) → action dispatched
Alert #2–4 → SUPPRESSED (duplicate) → no action
Alert #5 → MILESTONE (group of 5) → action dispatched with "group of 5" context
...
Alert #50 → MILESTONE (group of 50) → action dispatched
Alert #51 → MAX SIZE exceeded → new sub-group created (not duplicate)
[After 5 minutes of quiet]
Alert #N → WINDOW EXPIRED → fresh group (not duplicate) → action dispatched
```
