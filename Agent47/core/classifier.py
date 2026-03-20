"""
core/classifier.py
AI-powered alert classifier using AWS Bedrock (claude-haiku).

Design goals:
  - <2s per classification call (leaves 1s budget for I/O in 3s SLA)
  - Batch up to 10 alerts per Bedrock call for high-volume efficiency
  - Graceful fallback to rule-based classification on timeout/error
  - Model config loaded from config/model.yaml — change model without touching code
  - Auth via IAM role / instance profile — no API keys in config or code

Classifier prompt is built from:
  1. config/tiers.md  — tier definitions (what each tier means)
  2. skills/classification.md — classification rules and signal patterns
Both files are loaded at startup and cached — edit them to tune classification.
"""
import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import boto3
import yaml
from botocore.config import Config as BotoConfig

logger = logging.getLogger("agent47.classifier")

# Strict JSON output schema — Bedrock must return exactly this structure
RESPONSE_SCHEMA = {
    "tier": "P0|P1|P2|P3|P4",
    "confidence": "float 0.0-1.0",
    "reasoning": "max 100 chars — factual, one sentence",
    "is_transient": "bool — will likely self-resolve without intervention",
    "group_key": "service_name:alert_category e.g. payment-gateway:outage",
}

# Valid tiers for output validation
VALID_TIERS = {"P0", "P1", "P2", "P3", "P4"}

# Cache loaded at startup
_CLASSIFICATION_SKILL_CACHE: Optional[str] = None
_TIERS_CONFIG_CACHE: Optional[str] = None


def _load_text(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


@dataclass
class ClassificationResult:
    alert_id: str
    tier: str
    confidence: float
    reasoning: str
    is_transient: bool
    group_key: str
    latency_ms: int
    model: str = ""
    needs_human_review: bool = field(init=False)

    def __post_init__(self):
        # Flag for manual review if confidence is low on high-severity classifications
        self.needs_human_review = (
            self.tier in ("P0", "P1") and self.confidence < 0.70
        )

    def to_dict(self) -> dict:
        return {
            "tier": self.tier,
            "confidence": self.confidence,
            "reasoning": self.reasoning,
            "is_transient": self.is_transient,
            "group_key": self.group_key,
            "latency_ms": self.latency_ms,
            "model": self.model,
            "needs_human_review": self.needs_human_review,
        }


class RuleBasedFallbackClassifier:
    """
    Keyword-based fallback when Bedrock is unavailable or times out.
    Uses severity_hint + keyword matching against tier signal patterns.
    Not as accurate as AI, but ensures <3s SLA is never broken.
    """

    CRITICAL_KEYWORDS = frozenset([
        "down", "outage", "unavailable", "0 healthy", "no instances",
        "complete failure", "data loss", "breach", "compromised",
        "exfiltration", "unreachable", "crash", "fatal",
    ])
    HIGH_KEYWORDS = frozenset([
        "degraded", "elevated error", "high latency", "partial failure",
        "timeout spike", "memory pressure", "approaching limit", "spike",
        "failing", "errors", "unhealthy",
    ])
    RESOLVED_KEYWORDS = frozenset([
        "resolved", "recovered", "ok", "normal", "restored",
        "heartbeat", "debug", "test", "info",
    ])
    CRITICAL_SEVERITY_HINTS = frozenset(["critical", "fatal", "emergency", "p0", "p1"])
    HIGH_SEVERITY_HINTS = frozenset(["error", "high", "warning", "p2"])

    def classify(self, alert: dict, is_critical_system: bool = False) -> ClassificationResult:
        start = time.monotonic()
        title = (alert.get("title", "") or "").lower()
        body = (alert.get("body", "") or "").lower()
        severity = (alert.get("severity_hint", "") or "").lower()
        env = (alert.get("environment", "") or "").lower()
        text = f"{title} {body}"

        # Environment cap: dev/staging can't be higher than P3
        env_is_prod = env in ("production", "prod", "")

        if any(k in text for k in self.RESOLVED_KEYWORDS):
            tier = "P4"
        elif not env_is_prod:
            tier = "P3"
        elif any(k in text for k in self.CRITICAL_KEYWORDS) or severity in self.CRITICAL_SEVERITY_HINTS:
            tier = "P0" if is_critical_system else "P1"
        elif any(k in text for k in self.HIGH_KEYWORDS) or severity in self.HIGH_SEVERITY_HINTS:
            tier = "P1" if is_critical_system else "P2"
        else:
            tier = "P2" if is_critical_system else "P3"

        service = alert.get("service", "unknown")
        return ClassificationResult(
            alert_id=alert.get("id", "unknown"),
            tier=tier,
            confidence=0.0,  # signal that this was a fallback
            reasoning="rule-based fallback (bedrock unavailable)",
            is_transient=any(k in text for k in self.RESOLVED_KEYWORDS),
            group_key=f"{service}:fallback",
            latency_ms=int((time.monotonic() - start) * 1000),
            model="rule-based-fallback",
        )


class AlertClassifier:
    """
    Primary AI classifier using AWS Bedrock.

    Modes:
      classify_single(alert)   → single Bedrock call, low-volume path
      classify_batch(alerts)   → one Bedrock call for N alerts, high-volume path
    """

    def __init__(self, model_config_path: str = "config/model.yaml"):
        self._model_cfg = self._load_model_config(model_config_path)
        self._model_id = self._model_cfg["bedrock"]["model_id"]
        self._max_tokens = self._model_cfg["bedrock"]["max_tokens"]
        self._temperature = self._model_cfg["bedrock"]["temperature"]
        self._timeout = self._model_cfg["bedrock"]["timeout_seconds"]
        self._fallback_enabled = self._model_cfg.get("fallback", {}).get("enabled", True)
        self._fallback_classifier = RuleBasedFallbackClassifier()
        self._system_prompt = self._build_system_prompt()
        self._client = self._init_bedrock_client()
        logger.info(
            "AlertClassifier initialized: model=%s region=%s",
            self._model_id, self._model_cfg["bedrock"]["region"],
        )

    @staticmethod
    def _load_model_config(path: str) -> dict:
        with open(path) as f:
            return yaml.safe_load(f)

    def _init_bedrock_client(self):
        return boto3.client(
            "bedrock-runtime",
            region_name=self._model_cfg["bedrock"]["region"],
            config=BotoConfig(
                connect_timeout=self._timeout,
                read_timeout=self._timeout,
                retries={"max_attempts": 1},  # no retries — we have fallback
            ),
        )

    def _build_system_prompt(self) -> str:
        """
        Load tier definitions + classification skill instructions.
        Both are read from Markdown config files — edit those to change behavior.
        """
        global _CLASSIFICATION_SKILL_CACHE, _TIERS_CONFIG_CACHE

        if _TIERS_CONFIG_CACHE is None:
            _TIERS_CONFIG_CACHE = _load_text("config/tiers.md")
        if _CLASSIFICATION_SKILL_CACHE is None:
            _CLASSIFICATION_SKILL_CACHE = _load_text("skills/classification.md")

        return f"""You are Agent47, an expert Site Reliability Engineer performing alert triage.
Respond with ONLY valid JSON — no markdown, no explanation, no extra text.

## Tier Definitions
{_TIERS_CONFIG_CACHE}

## Classification Instructions
{_CLASSIFICATION_SKILL_CACHE}

## Output Schema (return EXACTLY this structure)
Single alert: {json.dumps(RESPONSE_SCHEMA)}
Batch input: return a JSON ARRAY of objects in the same order as input.

Rules:
- tier: exactly one of P0, P1, P2, P3, P4
- confidence: 0.0–1.0 (calibrated — 0.95+ only when certain)
- reasoning: one factual sentence, max 100 characters
- is_transient: true if alert will likely self-resolve without intervention
- group_key: "service_name:category" — category from: outage|degradation|capacity|security|job|infra|unknown
"""

    def _format_alert(self, alert: dict) -> str:
        """Compact alert representation for the classifier prompt."""
        return (
            f"title={alert.get('title', '')!r} "
            f"service={alert.get('service', 'unknown')!r} "
            f"severity_hint={alert.get('severity_hint', 'unknown')!r} "
            f"environment={alert.get('environment', 'production')!r} "
            f"body={str(alert.get('body', ''))[:300]!r} "
            f"tags={alert.get('tags', {})}"
        )

    def _call_bedrock(self, user_message: str, max_tokens_override: int = None) -> str:
        """
        Synchronous Bedrock call (run in thread pool for async contexts).
        Returns raw text response.
        """
        body = {
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": max_tokens_override or self._max_tokens,
            "temperature": self._temperature,
            "system": self._system_prompt,
            "messages": [{"role": "user", "content": user_message}],
        }
        response = self._client.invoke_model(
            modelId=self._model_id,
            contentType="application/json",
            accept="application/json",
            body=json.dumps(body),
        )
        result = json.loads(response["body"].read())
        return result["content"][0]["text"].strip()

    def _parse_single_response(self, raw: str, alert_id: str, latency_ms: int) -> ClassificationResult:
        """Parse and validate a single classification JSON response."""
        # Strip any accidental markdown code fences
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
        data = json.loads(raw)
        tier = data.get("tier", "P3")
        if tier not in VALID_TIERS:
            tier = "P3"
        return ClassificationResult(
            alert_id=alert_id,
            tier=tier,
            confidence=float(data.get("confidence", 0.5)),
            reasoning=str(data.get("reasoning", ""))[:120],
            is_transient=bool(data.get("is_transient", False)),
            group_key=str(data.get("group_key", "unknown:unknown")),
            latency_ms=latency_ms,
            model=self._model_id,
        )

    async def classify_single(self, alert: dict) -> ClassificationResult:
        """Classify one alert. Used in low-volume inline mode."""
        start = time.monotonic()
        user_msg = f"Classify this alert:\n{self._format_alert(alert)}"

        try:
            loop = asyncio.get_event_loop()
            raw = await asyncio.wait_for(
                loop.run_in_executor(None, self._call_bedrock, user_msg),
                timeout=self._timeout,
            )
            latency_ms = int((time.monotonic() - start) * 1000)
            return self._parse_single_response(raw, alert.get("id", "unknown"), latency_ms)

        except asyncio.TimeoutError:
            logger.error("Bedrock timeout for alert %s — using fallback", alert.get("id"))
            return self._fallback_classifier.classify(alert)

        except Exception as e:
            logger.error("Bedrock error for alert %s: %s — using fallback", alert.get("id"), e)
            return self._fallback_classifier.classify(alert)

    async def classify_batch(self, alerts: list) -> list:
        """
        Classify multiple alerts in a single Bedrock call.
        Returns results in the same order as input.
        Falls back to parallel individual classification on error.
        """
        if len(alerts) == 1:
            return [await self.classify_single(alerts[0])]

        start = time.monotonic()
        numbered = "\n".join(
            f"[{i + 1}] {self._format_alert(a)}"
            for i, a in enumerate(alerts)
        )
        user_msg = f"Classify these {len(alerts)} alerts (respond with JSON array in order):\n{numbered}"
        max_tokens = min(self._max_tokens * len(alerts), 4096)

        try:
            loop = asyncio.get_event_loop()
            raw = await asyncio.wait_for(
                loop.run_in_executor(
                    None,
                    lambda: self._call_bedrock(user_msg, max_tokens_override=max_tokens),
                ),
                timeout=self._timeout,
            )
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
            data_list = json.loads(raw)
            if not isinstance(data_list, list):
                data_list = [data_list] * len(alerts)

        except asyncio.TimeoutError:
            logger.error("Bedrock batch timeout — falling back to individual classification")
            return await asyncio.gather(*[self.classify_single(a) for a in alerts])

        except Exception as e:
            logger.error("Bedrock batch error: %s — falling back to individual", e)
            return await asyncio.gather(*[self.classify_single(a) for a in alerts])

        latency_ms = int((time.monotonic() - start) * 1000)
        per_alert_ms = latency_ms // len(alerts)

        results = []
        for i, (alert, data) in enumerate(zip(alerts, data_list)):
            tier = data.get("tier", "P3")
            if tier not in VALID_TIERS:
                tier = "P3"
            results.append(ClassificationResult(
                alert_id=alert.get("id", f"batch-{i}"),
                tier=tier,
                confidence=float(data.get("confidence", 0.5)),
                reasoning=str(data.get("reasoning", ""))[:120],
                is_transient=bool(data.get("is_transient", False)),
                group_key=str(data.get("group_key", "unknown:unknown")),
                latency_ms=per_alert_ms,
                model=self._model_id,
            ))
        return results
