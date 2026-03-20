"""
core/memory.py
Decision logging and memory compaction.

All triage decisions are logged as JSONL to logs/decisions.log.
When the file exceeds the compaction trigger threshold, the oldest entries
are summarized into logs/memory.log (long-term pattern memory) and
decisions.log is trimmed to keep only the newest N lines.

This gives Agent47:
  - Full decision audit trail (decisions.log — rolling window)
  - Long-term operational memory (memory.log — statistical summaries)
  - Bounded disk usage regardless of alert volume

Decision record format (one JSON per line):
{
  "timestamp": "ISO8601",
  "alert_id": "uuid",
  "service": "service-name",
  "title": "Alert Title",
  "source": "webhook|coralogix",
  "tier": "P0|P1|P2|P3|P4",
  "confidence": 0.95,
  "reasoning": "one sentence",
  "is_transient": false,
  "is_duplicate": false,
  "group_id": "a47:g:service:hash",
  "group_count": 1,
  "is_critical_system": true,
  "critical_system_matched": "payment-gateway",
  "needs_human_review": false,
  "actions_taken": ["squadcast_page", "slack_incidents", "ticket"],
  "classifier_latency_ms": 450
}

See skills/memory.md for compaction rules and log interpretation.
"""
import asyncio
import json
import logging
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger("agent47.memory")


class MemoryManager:
    """
    Manages JSONL decision logging and periodic compaction.

    All writes go through an async buffer that flushes every N entries
    or every flush_interval seconds (whichever comes first).
    """

    def __init__(self, settings: dict):
        self.decisions_path = Path(settings.get("decisions_log", "logs/decisions.log"))
        self.memory_path = Path(settings.get("memory_log", "logs/memory.log"))
        self.trigger_lines = settings.get("compaction_trigger_lines", 1000)
        self.keep_lines = settings.get("compaction_keep_lines", 500)
        self._lock = asyncio.Lock()
        self._buffer: list = []
        self._flush_threshold = 50   # flush buffer after N entries
        self._line_count = 0

        # Ensure log directory exists
        self.decisions_path.parent.mkdir(parents=True, exist_ok=True)
        self._count_existing_lines()

    def _count_existing_lines(self):
        """Count existing lines in decisions.log to resume the compaction counter."""
        if self.decisions_path.exists():
            try:
                with open(self.decisions_path) as f:
                    self._line_count = sum(1 for line in f if line.strip())
                logger.info("Memory: resuming with %d existing decision lines", self._line_count)
            except OSError:
                self._line_count = 0

    async def log_decision(self, decision: dict) -> None:
        """Append a decision record to decisions.log. Triggers compaction if needed."""
        line = json.dumps(decision, default=str)
        async with self._lock:
            self._buffer.append(line)
            self._line_count += 1

            if len(self._buffer) >= self._flush_threshold:
                await self._flush_unlocked()

            if self._line_count >= self.trigger_lines:
                await self._compact_unlocked()

    async def log_note(self, note: str, category: str = "note") -> None:
        """
        Log an agent memory note to memory.log.
        Use for observations, pattern detections, or anything the agent wants to remember.
        """
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "type": category,
            "note": note,
        }
        async with self._lock:
            with open(self.memory_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, default=str) + "\n")

    async def flush(self) -> None:
        """Force flush buffer to disk. Call on shutdown."""
        async with self._lock:
            await self._flush_unlocked()

    async def _flush_unlocked(self) -> None:
        """Write buffered entries to disk. Must be called with lock held."""
        if not self._buffer:
            return
        with open(self.decisions_path, "a", encoding="utf-8") as f:
            f.write("\n".join(self._buffer) + "\n")
        self._buffer.clear()

    async def _compact_unlocked(self) -> None:
        """
        Compact decisions.log:
          1. Flush remaining buffer to disk
          2. Read all lines
          3. Summarize oldest (total - keep_lines) into memory.log
          4. Rewrite decisions.log with only newest keep_lines entries
        """
        logger.info("Memory compaction triggered at %d lines", self._line_count)
        await self._flush_unlocked()

        try:
            all_lines = [
                line for line in self.decisions_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        except OSError:
            logger.warning("Memory: could not read decisions.log for compaction")
            return

        if len(all_lines) <= self.keep_lines:
            return

        to_compact = all_lines[: -self.keep_lines]
        to_keep = all_lines[-self.keep_lines :]

        # Build statistical summary of compacted lines
        summary = self._summarize(to_compact)
        compaction_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "type": "compaction",
            "lines_compacted": len(to_compact),
            "lines_retained": len(to_keep),
            "summary": summary,
        }

        # Append summary to memory.log (long-term memory, never deleted)
        with open(self.memory_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(compaction_entry, default=str) + "\n")

        # Rewrite decisions.log with only retained lines
        self.decisions_path.write_text("\n".join(to_keep) + "\n", encoding="utf-8")
        self._line_count = len(to_keep)

        logger.info(
            "Memory compaction complete: %d lines compacted, %d retained",
            len(to_compact), len(to_keep),
        )

    @staticmethod
    def _summarize(lines: list) -> dict:
        """
        Generate statistical summary of compacted decision lines.
        Becomes the long-term pattern memory for the agent.
        """
        tier_counts: Counter = Counter()
        service_counts: Counter = Counter()
        source_counts: Counter = Counter()
        group_hits = 0
        critical_hits = 0
        human_review_needed = 0
        total = len(lines)
        latencies = []

        for line in lines:
            try:
                d = json.loads(line)
                tier_counts[d.get("tier", "unknown")] += 1
                service_counts[d.get("service", "unknown")] += 1
                source_counts[d.get("source", "unknown")] += 1
                if d.get("is_duplicate"):
                    group_hits += 1
                if d.get("is_critical_system"):
                    critical_hits += 1
                if d.get("needs_human_review"):
                    human_review_needed += 1
                lat = d.get("classifier_latency_ms")
                if lat is not None:
                    latencies.append(int(lat))
            except (json.JSONDecodeError, TypeError):
                pass

        avg_latency = int(sum(latencies) / len(latencies)) if latencies else 0

        return {
            "total_alerts": total,
            "tier_distribution": dict(tier_counts.most_common()),
            "top_services_by_volume": dict(service_counts.most_common(10)),
            "sources": dict(source_counts.most_common()),
            "deduplication_rate": round(group_hits / max(total, 1), 3),
            "critical_system_rate": round(critical_hits / max(total, 1), 3),
            "human_review_rate": round(human_review_needed / max(total, 1), 3),
            "avg_classifier_latency_ms": avg_latency,
        }
