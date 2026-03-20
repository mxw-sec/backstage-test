"""
core/grouper.py
Alert deduplication and transient alert grouping.

Strategy:
  - Primary key: group_key from AI classifier (service:category)
  - Secondary key: normalized title + service hash (pre-classification dedup)
  - Backend: Redis (preferred for multi-instance) with in-memory fallback
  - Window: configurable, default 300 seconds
  - Group cap: prevents runaway floods from masking new issues

Grouping behavior:
  - First alert in a window → NOT a duplicate, creates the group
  - Subsequent matching alerts → IS a duplicate, suppressed from actions
  - Milestone counts (5, 10, 25, 50) → re-notify even if duplicate
  - Window expires → next alert starts a fresh group

See skills/grouping.md for full rules.
"""
import asyncio
import hashlib
import logging
import re
import time
from typing import Optional

logger = logging.getLogger("agent47.grouper")


class InMemoryGroupStore:
    """
    Thread-safe in-memory group store with TTL eviction.
    Suitable for single-instance deployments.

    Structure:
      {group_key: {"count": int, "first_seen": float, "last_seen": float,
                   "alerts": [id,...], "_expires": float}}
    """

    def __init__(self, ttl_seconds: int):
        self._store: dict = {}
        self._ttl = ttl_seconds
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> Optional[dict]:
        async with self._lock:
            self._evict_expired()
            return self._store.get(key)

    async def set(self, key: str, value: dict, ttl: Optional[int] = None) -> None:
        async with self._lock:
            value["_expires"] = time.time() + (ttl or self._ttl)
            self._store[key] = value

    async def increment(self, key: str, alert_id: str = "") -> int:
        """Atomically increment group count. Returns new count."""
        async with self._lock:
            if key in self._store:
                self._store[key]["count"] += 1
                self._store[key]["last_seen"] = time.time()
                if alert_id:
                    self._store[key]["alerts"].append(alert_id)
                return self._store[key]["count"]
            return 0

    def _evict_expired(self):
        now = time.time()
        expired = [k for k, v in self._store.items() if v.get("_expires", 0) < now]
        for k in expired:
            del self._store[k]

    async def close(self):
        pass  # nothing to close for in-memory


class AlertGrouper:
    """
    Groups and deduplicates alerts within configurable time windows.

    Usage:
        is_dup, group_id, count = await grouper.check_and_group(alert, group_key_hint)

    Returns:
        is_duplicate (bool): True = suppress this alert (it's part of an existing group)
        group_id (str):      The group key this alert belongs to
        group_count (int):   Total alerts in this group (including current)
    """

    def __init__(self, settings: dict):
        self.window_seconds = settings.get("window_seconds", 300)
        self.max_group_size = settings.get("max_group_size", 50)
        self.milestone_counts = set(settings.get("milestone_counts", [5, 10, 25, 50]))
        self.redis_url = settings.get("redis_url", "")
        self.redis_ttl = settings.get("redis_ttl_seconds", 3600)
        self._store: Optional[object] = None
        self._is_redis = False

    async def connect(self):
        if self.redis_url:
            try:
                import redis.asyncio as aioredis
                client = aioredis.from_url(
                    self.redis_url,
                    decode_responses=True,
                    socket_connect_timeout=2,
                )
                await client.ping()
                self._store = client
                self._is_redis = True
                logger.info("Grouper: connected to Redis at %s", self.redis_url)
                return
            except Exception as e:
                logger.warning("Grouper: Redis unavailable (%s), using in-memory store", e)

        self._store = InMemoryGroupStore(ttl_seconds=self.redis_ttl)
        logger.info("Grouper: using in-memory store (single-instance mode)")

    async def close(self):
        if self._store:
            await self._store.close()

    def _make_fingerprint(self, alert: dict, group_key_hint: Optional[str] = None) -> str:
        """
        Generate a stable group key from alert fields.

        Priority:
          1. AI-provided group_key (most accurate)
          2. service + normalized title hash (pre-classification fallback)
        """
        if group_key_hint and ":" in group_key_hint:
            return f"a47:g:{group_key_hint}"

        service = (alert.get("service") or "unknown").lower().strip()
        title = alert.get("title", "")
        # Normalize: strip numbers, UUIDs, IPs, timestamps — keeps structural pattern
        normalized = re.sub(r"\b[\da-f]{8,}\b|\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}|\d+", "N", title.lower())
        normalized = re.sub(r"\s+", " ", normalized).strip()
        title_hash = hashlib.md5(normalized.encode()).hexdigest()[:8]
        return f"a47:g:{service}:{title_hash}"

    async def check_and_group(
        self,
        alert: dict,
        group_key_hint: Optional[str] = None,
    ) -> tuple:
        """
        Main grouping check.

        Returns (is_duplicate: bool, group_id: str, group_count: int)
        """
        fingerprint = self._make_fingerprint(alert, group_key_hint)
        alert_id = alert.get("id", "")

        if self._is_redis:
            return await self._check_redis(fingerprint, alert_id)
        else:
            return await self._check_memory(fingerprint, alert_id)

    async def _check_memory(self, fingerprint: str, alert_id: str) -> tuple:
        now = time.time()
        existing = await self._store.get(fingerprint)

        if existing is None:
            # New group — first occurrence
            await self._store.set(fingerprint, {
                "count": 1,
                "first_seen": now,
                "last_seen": now,
                "alerts": [alert_id],
            })
            return False, fingerprint, 1

        age = now - existing["first_seen"]

        if age > self.window_seconds:
            # Window expired — fresh group
            await self._store.set(fingerprint, {
                "count": 1, "first_seen": now, "last_seen": now, "alerts": [alert_id],
            })
            return False, fingerprint, 1

        count = existing["count"] + 1

        if count > self.max_group_size:
            # Group too large — force new sub-group
            new_fingerprint = f"{fingerprint}:{int(now)}"
            await self._store.set(new_fingerprint, {
                "count": 1, "first_seen": now, "last_seen": now, "alerts": [alert_id],
            })
            return False, new_fingerprint, 1

        # Increment existing group
        await self._store.increment(fingerprint, alert_id)

        # Re-notify at milestone counts even though it's a duplicate
        is_milestone = count in self.milestone_counts
        return (not is_milestone), fingerprint, count

    async def _check_redis(self, fingerprint: str, alert_id: str) -> tuple:
        """Redis-backed grouping using atomic INCR + TTL."""
        now = time.time()
        count = await self._store.incr(fingerprint)

        if count == 1:
            # First occurrence — set TTL
            await self._store.expire(fingerprint, self.window_seconds)
            return False, fingerprint, 1

        if count > self.max_group_size:
            new_fingerprint = f"{fingerprint}:{int(now)}"
            await self._store.incr(new_fingerprint)
            await self._store.expire(new_fingerprint, self.window_seconds)
            return False, new_fingerprint, 1

        is_milestone = count in self.milestone_counts
        return (not is_milestone), fingerprint, count
