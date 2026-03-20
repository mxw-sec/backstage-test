"""
Agent47 — AI-Powered Alert Triage Agent
========================================
FastAPI application entry point.

Startup sequence:
  1. Load config/settings.yaml + config/model.yaml
  2. Initialize AlertGrouper (connect to Redis or in-memory)
  3. Initialize MemoryManager (open log files)
  4. Build TriagePipeline (loads AI classifier + critical systems)
  5. Mount source routers (webhook, coralogix, ...)
  6. Start serving requests

To add a new alert source:
  See skills/sources.md — takes ~10 minutes, no changes to this file.

To change tier behavior or critical systems:
  Edit config/tiers.md or config/critical_systems.md respectively.

To upgrade the AI model:
  Edit config/model.yaml — change model_id, restart.

Environment variables (see .env.example):
  Required: none (all have defaults or are optional)
  Optional: SLACK_WEBHOOK_URL, SQUADCAST_API_KEY, WEBHOOK_SECRET,
            CORALOGIX_API_KEY, TICKET_API_URL, TICKET_API_TOKEN
  AWS Auth: via IAM role/instance profile (no explicit credentials needed)
"""
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
import yaml
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# --- Configuration loading ---

def load_settings(path: str = "config/settings.yaml") -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


# Change working directory to Agent47/ if running from project root
_HERE = Path(__file__).parent
if Path.cwd() != _HERE:
    os.chdir(_HERE)

SETTINGS = load_settings()

logging.basicConfig(
    level=getattr(logging, SETTINGS["server"]["log_level"], logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("agent47")


# --- Application lifespan (startup / shutdown) ---

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize all subsystems on startup, clean up on shutdown."""
    logger.info("=" * 60)
    logger.info("Agent47 starting up")
    logger.info("=" * 60)

    # Load optional .env file for local development
    env_file = Path(".env")
    if env_file.exists():
        from dotenv import load_dotenv
        load_dotenv(env_file)
        logger.info("Loaded .env file")

    # Initialize grouper (Redis or in-memory)
    from core.grouper import AlertGrouper
    grouper = AlertGrouper(settings=SETTINGS["grouping"])
    await grouper.connect()

    # Initialize memory manager (log files)
    from core.memory import MemoryManager
    memory = MemoryManager(settings=SETTINGS["logging"])

    # Initialize triage pipeline (loads AI classifier + critical systems)
    from core.triage import TriagePipeline
    pipeline = TriagePipeline(
        settings=SETTINGS,
        grouper=grouper,
        memory=memory,
    )

    # Attach to app state for access in route handlers
    app.state.pipeline = pipeline
    app.state.memory = memory
    app.state.settings = SETTINGS

    logger.info(
        "Agent47 ready — listening on %s:%d",
        SETTINGS["server"]["host"],
        SETTINGS["server"]["port"],
    )

    yield  # --- Application running ---

    logger.info("Agent47 shutting down — flushing logs")
    await memory.flush()
    await grouper.close()
    logger.info("Agent47 shutdown complete")


# --- FastAPI application ---

app = FastAPI(
    title="Agent47 — Alert Triage Agent",
    description=(
        "AI-powered alert triage: monitors alert streams, "
        "classifies severity P0–P4, groups transient alerts, "
        "and routes to tier-appropriate actions in <3 seconds."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["POST", "GET"],
    allow_headers=["*"],
)


# --- Source routers ---
# Each source normalizes its payload and hands off to the triage pipeline.
# To add a new source: see skills/sources.md

from sources.webhook import WebhookSource
from sources.coralogix import CoralogixSource

_webhook_source = WebhookSource(settings=SETTINGS["sources"]["webhook"])
_coralogix_source = CoralogixSource(settings=SETTINGS["sources"]["coralogix"])

app.include_router(_webhook_source.router)
app.include_router(_coralogix_source.router)


# --- Health and status endpoints ---

@app.get("/health", tags=["system"])
async def health():
    """Liveness probe. Returns 200 if agent is running."""
    return {"status": "ok", "agent": "Agent47", "version": "1.0.0"}


@app.get("/status", tags=["system"])
async def status():
    """Readiness probe with basic stats."""
    settings = app.state.settings
    return {
        "status": "ready",
        "agent": "Agent47",
        "sources": ["webhook", "coralogix"],
        "bedrock_region": settings.get("model_config_file", "config/model.yaml"),
        "grouping_backend": "redis" if settings["grouping"].get("redis_url") else "in-memory",
        "log_path": settings["logging"]["decisions_log"],
    }


# --- Entry point ---

if __name__ == "__main__":
    uvicorn.run(
        "agent47:app",
        host=SETTINGS["server"]["host"],
        port=SETTINGS["server"]["port"],
        workers=1,  # use 1 worker in dev; production: set workers in settings.yaml
        log_level=SETTINGS["server"]["log_level"].lower(),
        reload=False,
    )
