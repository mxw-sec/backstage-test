"""
core/triage.py
Central orchestration pipeline for Agent47.

Pipeline per alert (inline mode):
  normalize → critical_check → classify → elevate → group → route → log

High-volume batch mode:
  queue → collect 100ms window → classify_batch → post-process each → log

The CriticalSystemsChecker reads config/critical_systems.md at startup.
Edit that file to add/change critical system definitions — no code changes needed.

See skills/classification.md for classifier behavior tuning.
"""
import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Optional

import yaml

from core.classifier import AlertClassifier, ClassificationResult
from core.grouper import AlertGrouper
from core.memory import MemoryManager

logger = logging.getLogger("agent47.triage")


# ---------------------------------------------------------------------------
# Critical Systems Checker
# ---------------------------------------------------------------------------

class CriticalSystemsChecker:
    """
    Loads config/critical_systems.md at startup and checks incoming alert
    service/title fields against the P0/P1/P2 scoped system registry.

    Returns (is_critical, matched_system_name, tier_floor, tags)

    tier_floor: the minimum tier for alerts from this system
      P0 system → floor is P1 (AI may escalate higher)
      P1 system → floor is P2
      P2 system → floor is P3
    """

    # Maps section header keywords to tier floors
    SECTION_TIER_MAP = {
        "p0": "P1",  # P0 systems get a P1 floor minimum
        "p1": "P2",  # P1 systems get a P2 floor minimum
        "p2": "P3",  # P2 systems get a P3 floor minimum
    }

    TIER_ORDER = ["P0", "P1", "P2", "P3", "P4"]

    def __init__(self, config_path: str = "config/critical_systems.md"):
        # {search_term: {"name": str, "tier_floor": str, "tags": list, "owner": str}}
        self._registry: dict = {}
        self._non_critical: set = set()
        self._load(config_path)

    def _load(self, path: str):
        import re
        try:
            content = open(path, encoding="utf-8").read()
        except FileNotFoundError:
            logger.warning("Critical systems file not found: %s", path)
            return

        current_tier_floor = "P3"
        in_non_critical = False

        for line in content.splitlines():
            # Detect section headers
            header_lower = line.lower()
            if "## non-critical" in header_lower:
                in_non_critical = True
                current_tier_floor = "P3"
                continue
            elif "## p0" in header_lower:
                in_non_critical = False
                current_tier_floor = self.SECTION_TIER_MAP["p0"]
                continue
            elif "## p1" in header_lower:
                in_non_critical = False
                current_tier_floor = self.SECTION_TIER_MAP["p1"]
                continue
            elif "## p2" in header_lower:
                in_non_critical = False
                current_tier_floor = self.SECTION_TIER_MAP["p2"]
                continue

            # Match YAML-style entries: "- name: service-name"
            name_match = re.match(r'^\s*-\s+name:\s*(.+)$', line)
            if not name_match:
                # Also match simple "- service-name" entries (non-critical section)
                simple_match = re.match(r'^\s*-\s+([a-z0-9\-_]+)\s*$', line)
                if simple_match and in_non_critical:
                    self._non_critical.add(simple_match.group(1).lower().strip())
                continue

            name = name_match.group(1).strip().lower()

            if in_non_critical:
                self._non_critical.add(name)
            else:
                self._registry[name] = {
                    "name": name,
                    "tier_floor": current_tier_floor,
                    "owner": "",
                    "keywords": [],
                    "aliases": [],
                }

        # Second pass: collect keywords/aliases/owner for each entry
        current_entry = None
        for line in content.splitlines():
            name_match = re.match(r'^\s*-\s+name:\s*(.+)$', line)
            if name_match:
                current_entry = name_match.group(1).strip().lower()
                continue
            if current_entry and current_entry in self._registry:
                kw_match = re.match(r'^\s+keywords:\s*\[(.+)\]', line)
                if kw_match:
                    keywords = [k.strip().strip('"\'') for k in kw_match.group(1).split(",")]
                    self._registry[current_entry]["keywords"] = keywords
                    for kw in keywords:
                        if kw:
                            self._registry[kw.lower()] = self._registry[current_entry]
                alias_match = re.match(r'^\s+aliases:\s*\[(.+)\]', line)
                if alias_match:
                    aliases = [a.strip().strip('"\'') for a in alias_match.group(1).split(",")]
                    self._registry[current_entry]["aliases"] = aliases
                    for alias in aliases:
                        if alias:
                            self._registry[alias.lower()] = self._registry[current_entry]
                owner_match = re.match(r'^\s+owner:\s*(.+)$', line)
                if owner_match:
                    self._registry[current_entry]["owner"] = owner_match.group(1).strip()

        logger.info(
            "CriticalSystemsChecker: %d entries loaded (%d non-critical)",
            len(self._registry), len(self._non_critical),
        )

    def check(self, alert: dict) -> tuple:
        """
        Check alert against the critical systems registry.

        Returns (is_critical: bool, matched_name: str, tier_floor: str, tags: list)
        """
        service = (alert.get("service") or "").lower()
        title = (alert.get("title") or "").lower()

        # Non-critical check — explicitly excluded systems
        for nc in self._non_critical:
            if nc and nc in service:
                return False, "", "", []

        # Match against registry
        for term, meta in self._registry.items():
            if term and (term in service or term in title):
                return True, meta["name"], meta["tier_floor"], meta.get("keywords", [])

        return False, "", "", []

    def elevate_tier(self, ai_tier: str, tier_floor: str) -> str:
        """
        Apply the tier floor from critical systems check.
        Ensures the final tier is at least as severe as the floor.
        """
        if not tier_floor:
            return ai_tier
        floor_idx = self.TIER_ORDER.index(tier_floor) if tier_floor in self.TIER_ORDER else 4
        ai_idx = self.TIER_ORDER.index(ai_tier) if ai_tier in self.TIER_ORDER else 4
        # Lower index = more severe. Use the more severe of the two.
        return self.TIER_ORDER[min(floor_idx, ai_idx)]


# ---------------------------------------------------------------------------
# Alert Rate Tracker
# ---------------------------------------------------------------------------

class AlertRateTracker:
    """Track alert ingestion rate over a rolling window."""

    def __init__(self, window_seconds: int = 60):
        self._window = window_seconds
        self._timestamps: list = []

    def record_and_get_rate(self) -> float:
        """Record a new alert and return current rate (alerts/min)."""
        now = time.monotonic()
        self._timestamps.append(now)
        cutoff = now - self._window
        self._timestamps = [t for t in self._timestamps if t > cutoff]
        # Rate normalized to alerts/minute
        return len(self._timestamps) * (60 / self._window)


# ---------------------------------------------------------------------------
# Triage Pipeline
# ---------------------------------------------------------------------------

class TriagePipeline:
    """
    Main orchestration class. Wires all subsystems together.

    Modes:
      - Inline (low volume):  process each alert sequentially through full pipeline
      - Batch queue (high vol): collect 100ms windows, classify in bulk, post-process
    """

    def __init__(
        self,
        settings: dict,
        grouper: AlertGrouper,
        memory: MemoryManager,
    ):
        self.settings = settings
        self.grouper = grouper
        self.memory = memory

        model_config_path = settings.get("model_config_file", "config/model.yaml")
        self.classifier = AlertClassifier(model_config_path=model_config_path)

        # Import here to avoid circular import
        from actions.router import ActionRouter
        self.action_router = ActionRouter(settings=settings)

        critical_systems_file = settings.get("critical_systems_file", "config/critical_systems.md")
        self.critical_checker = CriticalSystemsChecker(critical_systems_file)

        self._rate_tracker = AlertRateTracker()
        self._low_threshold = settings.get("scaling", {}).get("low_volume_threshold", 10)

        # Batch queue for high-volume mode
        self._batch_queue: asyncio.Queue = asyncio.Queue()
        self._batch_task: Optional[asyncio.Task] = None
        self._batch_size = settings.get("ai", {}).get("batch_size", 10)
        self._batch_window = settings.get("ai", {}).get("batch_window_ms", 100) / 1000

    async def process_alert(self, raw_payload: dict, source: str) -> dict:
        """
        Main entry point called by all source adapters.
        Auto-selects inline vs. batch mode based on current alert rate.
        Always returns within ~3 seconds.
        """
        start = time.monotonic()
        alert = self._ensure_canonical(raw_payload, source)

        current_rate = self._rate_tracker.record_and_get_rate()

        if current_rate <= self._low_threshold:
            result = await self._process_inline(alert)
        else:
            result = await self._process_via_queue(alert)

        total_ms = int((time.monotonic() - start) * 1000)
        if total_ms > 2500:
            logger.warning(
                "Alert %s exceeded 2.5s target: %dms (tier=%s)",
                alert["id"], total_ms, result.get("tier"),
            )
        else:
            logger.info(
                "Alert %s → tier=%s confidence=%.2f %dms",
                alert["id"], result.get("tier"), result.get("confidence", 0), total_ms,
            )

        return result

    def _ensure_canonical(self, payload: dict, source: str) -> dict:
        """Fill all canonical fields with defaults where missing."""
        now = datetime.now(timezone.utc).isoformat()
        return {
            "id":            payload.get("id") or str(uuid.uuid4()),
            "source":        source,
            "title":         payload.get("title", "Untitled Alert"),
            "body":          payload.get("body", payload.get("description", "")),
            "severity_hint": str(payload.get("severity_hint", payload.get("severity", "unknown"))).lower(),
            "service":       str(payload.get("service", payload.get("application", "unknown"))).lower(),
            "environment":   str(payload.get("environment", payload.get("env", "production"))).lower(),
            "tags":          payload.get("tags", {}),
            "timestamp_utc": payload.get("timestamp_utc", now),
            "raw":           payload,
        }

    async def _process_inline(self, alert: dict) -> dict:
        """Full pipeline for a single alert. Used in low-volume mode."""
        # Step 1: Critical systems check
        is_critical, matched_system, tier_floor, _ = self.critical_checker.check(alert)

        # Step 2: AI classification
        classification = await self.classifier.classify_single(alert)

        # Step 3: Apply critical system tier floor
        if is_critical:
            original_tier = classification.tier
            classification.tier = self.critical_checker.elevate_tier(classification.tier, tier_floor)
            if classification.tier != original_tier:
                logger.info(
                    "Tier elevated %s→%s for critical system '%s'",
                    original_tier, classification.tier, matched_system,
                )

        # Step 4: Grouping / deduplication
        is_dup, group_id, group_count = await self.grouper.check_and_group(
            alert, group_key_hint=classification.group_key
        )

        # Step 5: Route actions (skip if duplicate, unless it's a milestone count)
        action_result = {}
        if not is_dup:
            action_result = await self.action_router.route(
                alert=alert,
                classification=classification,
                group_id=group_id,
                group_count=group_count,
                is_duplicate=False,
            )

        # Step 6: Log decision
        decision = self._build_decision(
            alert, classification, group_id, group_count,
            is_dup, is_critical, matched_system, action_result,
        )
        await self.memory.log_decision(decision)
        return decision

    async def _process_classified(self, alert: dict, classification: ClassificationResult) -> dict:
        """Post-classification steps — used by batch path."""
        is_critical, matched_system, tier_floor, _ = self.critical_checker.check(alert)
        if is_critical:
            classification.tier = self.critical_checker.elevate_tier(classification.tier, tier_floor)

        is_dup, group_id, group_count = await self.grouper.check_and_group(
            alert, group_key_hint=classification.group_key
        )

        action_result = {}
        if not is_dup:
            action_result = await self.action_router.route(
                alert=alert,
                classification=classification,
                group_id=group_id,
                group_count=group_count,
                is_duplicate=False,
            )

        decision = self._build_decision(
            alert, classification, group_id, group_count,
            is_dup, is_critical, matched_system, action_result,
        )
        await self.memory.log_decision(decision)
        return decision

    async def _process_via_queue(self, alert: dict) -> dict:
        """Queue alert for batch processing. Returns result via Future."""
        loop = asyncio.get_event_loop()
        future: asyncio.Future = loop.create_future()
        await self._batch_queue.put((alert, future))

        if self._batch_task is None or self._batch_task.done():
            self._batch_task = asyncio.create_task(self._batch_worker())

        return await future

    async def _batch_worker(self):
        """Drain the batch queue, classify in bulk."""
        while True:
            batch = []
            futures = []

            deadline = time.monotonic() + self._batch_window
            while len(batch) < self._batch_size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    alert, future = await asyncio.wait_for(
                        self._batch_queue.get(), timeout=remaining
                    )
                    batch.append(alert)
                    futures.append(future)
                except asyncio.TimeoutError:
                    break

            if not batch:
                break  # Queue drained, worker exits

            try:
                classifications = await self.classifier.classify_batch(batch)
                results = await asyncio.gather(*[
                    self._process_classified(alert, classification)
                    for alert, classification in zip(batch, classifications)
                ], return_exceptions=True)

                for future, result in zip(futures, results):
                    if not future.done():
                        if isinstance(result, Exception):
                            future.set_exception(result)
                        else:
                            future.set_result(result)

            except Exception as e:
                logger.error("Batch worker error: %s", e)
                for future in futures:
                    if not future.done():
                        future.set_exception(e)

    @staticmethod
    def _build_decision(
        alert: dict,
        classification: ClassificationResult,
        group_id: str,
        group_count: int,
        is_dup: bool,
        is_critical: bool,
        matched_system: str,
        action_result: dict,
    ) -> dict:
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "alert_id": alert["id"],
            "service": alert["service"],
            "title": alert["title"],
            "source": alert["source"],
            "environment": alert["environment"],
            "tier": classification.tier,
            "confidence": round(classification.confidence, 3),
            "reasoning": classification.reasoning,
            "is_transient": classification.is_transient,
            "is_duplicate": is_dup,
            "group_id": group_id,
            "group_count": group_count,
            "is_critical_system": is_critical,
            "critical_system_matched": matched_system,
            "needs_human_review": classification.needs_human_review,
            "actions_taken": action_result.get("actions", []),
            "classifier_latency_ms": classification.latency_ms,
            "classifier_model": classification.model,
        }
