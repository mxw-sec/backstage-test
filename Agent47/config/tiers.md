# Alert Tier Definitions
# =======================
# Agent47 classifies every alert into P0–P4.
# This file is embedded into the AI classifier prompt at startup.
# Edit here to change classification behavior — no code changes needed.
# Also used by the action router to determine what actions to take.

---

## P0 — Severity Zero (Full Outage)
**Response SLA**: 2 minutes to acknowledge
**Definition**: Complete production outage, data loss in progress, active security breach,
or cascading failure affecting multiple P0 systems simultaneously.

### P0 Trigger Signals
- P0-scoped system completely down (0% availability)
- Active data loss or corruption confirmed
- Security breach with exfiltration in progress
- 3+ P0/P1 systems failing simultaneously
- Revenue processing fully halted

### P0 Actions (all executed in parallel, immediately)
1. **Squadcast**: Trigger CRITICAL urgency incident — pages primary + secondary on-call
2. **Slack**: Post to `#sev0` with full alert detail, @channel
3. **Bridge**: Open war-room (Slack huddle or Zoom bridge if configured)
4. **Ticket**: Auto-create Sev0 incident ticket with highest priority
5. **Log**: JSONL decision record with full reasoning chain

---

## P1 — Critical
**Response SLA**: 5 minutes to acknowledge
**Definition**: Significant production impact on a P1-scoped system. Users affected,
revenue potentially impacted, service severely degraded (>50% error rate).

### P1 Trigger Signals
- P1-scoped system with >50% error rate or major degradation
- Authentication failures affecting majority of users
- Payment processing partially down (some transactions failing)
- Database primary unavailable but replica serving reads
- API gateway with >30% 5xx rate
- Security incident detected (unauthorized access, anomalous data access pattern)

### P1 Actions (all executed in parallel)
1. **Squadcast**: Trigger high-urgency incident — pages on-call engineer
2. **Slack**: Post to `#incidents` with alert summary + runbook link
3. **Ticket**: Auto-create P1 priority incident ticket
4. **Log**: JSONL decision record

---

## P2 — High
**Response SLA**: 30 minutes to acknowledge
**Definition**: Non-critical production degradation OR critical system affected in
staging. Users may notice degraded experience. No immediate revenue impact.

### P2 Trigger Signals
- Error rate 20–50% on a non-critical production service
- Latency P99 >3x baseline for >5 minutes
- Disk/memory/CPU >85% on production nodes
- P1-scoped system degraded in staging environment
- Dependency failure causing user-visible slowness
- Repeated P3 alerts from same service within 15 minutes (auto-escalation)

### P2 Actions (all executed in parallel)
1. **Slack**: Post to `#alerts` with alert summary
2. **Ticket**: Auto-create P2 priority ticket, assign to service owner team
3. **Log**: JSONL decision record

---

## P3 — Medium
**Response SLA**: 4 hours
**Definition**: Elevated metrics, non-critical path issues, potential future problem.
No immediate user impact but worth tracking.

### P3 Trigger Signals
- Error rate 5–20% on non-critical service
- Latency elevated but within 2x baseline
- Disk/memory utilization 70–85%
- Scheduled job missed or late (first occurrence)
- Non-critical integration failure (analytics, reporting, non-payment webhooks)
- Repeated P4 alerts from same service within 30 minutes (auto-escalation)

### P3 Actions (all executed in parallel)
1. **Slack**: Post to `#monitoring` channel with brief summary
2. **Ticket**: Create P3 ticket in backlog
3. **Log**: JSONL decision record

---

## P4 — Low
**Response SLA**: Next business day (or daily digest)
**Definition**: Informational, minor anomalies, health check warnings, transient issues
that likely self-resolve, or grouped/deduplicated noise.

### P4 Trigger Signals
- Alert marked as resolved or recovered
- dev/staging/test environment alert
- Heartbeat or health check warning (not failure)
- Metrics within 20% of baseline
- Alert grouped with existing active group (duplicate)
- Low confidence classification from AI on non-critical service

### P4 Actions
1. **Log**: JSONL entry only
2. **Digest**: Include in daily summary (Slack or email, if configured)
3. No pages, no tickets, no immediate notifications

---

## Tier Elevation Rules
- Alert matching a **P0 system** → floor is P1 (AI may still classify higher)
- Alert matching a **P1 system** → floor is P2 (AI may still classify higher)
- Alert matching a **P2 system** → floor is P3 (AI may still classify higher)
- Alert in **production** environment + critical system match → bump up one tier
- Alert in **dev/staging** environment → cap at P3 maximum
- AI confidence <0.70 on P0/P1 decision → add `needs_human_review: true` flag

## Squadcast Routing
- P0: service defined in `config/critical_systems.md` per system (`squadcast_service`)
- P1: service defined in `config/critical_systems.md` per system
- P2+: No Squadcast page (Slack only)
- Squadcast API key set via `SQUADCAST_API_KEY` environment variable
