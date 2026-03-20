# Skill: Adding New Alert Sources
# =================================
# How to add a new alert source to Agent47.
# Takes approximately 10–15 minutes. No changes to core code required.
# New sources only require: a new Python file + settings entry + main.py registration.

## Existing Sources
| Source | File | Endpoint | Notes |
|--------|------|----------|-------|
| Generic Webhook | sources/webhook.py | POST /webhook/generic | Best-effort field mapping |
| Coralogix | sources/coralogix.py | POST /webhook/coralogix | Numeric severity mapping |

## How to Add a New Source

### Step 1: Create `sources/<provider>.py`

```python
"""sources/<provider>.py — <Provider> alert adapter."""
import logging
from fastapi import Request, HTTPException
from sources.base import AlertSource

logger = logging.getLogger("agent47.sources.<provider>")

class <Provider>Source(AlertSource):

    def _register_routes(self):
        path = self.settings.get("path", "/webhook/<provider>")
        api_key = self.settings.get("api_key", "")

        @self.router.post(path, tags=["sources"])
        async def receive(request: Request):
            # Optional auth check
            if api_key:
                provided = request.headers.get("X-API-Key", "")
                if provided != api_key:
                    raise HTTPException(status_code=401, detail="Unauthorized")

            payload = await request.json()
            alert = self.normalize(payload)
            pipeline = request.app.state.pipeline
            result = await pipeline.process_alert(alert, source="<provider>")
            return {
                "status": "accepted",
                "alert_id": alert.get("id"),
                "tier": result.get("tier"),
            }

    def normalize(self, raw: dict) -> dict:
        """Map <Provider> fields to canonical alert schema."""
        return {
            # REQUIRED FIELDS — map from provider's field names:
            "title":         raw.get("<provider_title_field>", "Alert"),
            "body":          raw.get("<provider_description_field>", ""),
            "severity_hint": raw.get("<provider_severity_field>", "unknown"),
            "service":       raw.get("<provider_service_field>", "unknown"),
            "environment":   raw.get("<provider_env_field>", "production"),
            "tags":          raw.get("<provider_labels_field>", {}),
            "raw":           raw,  # always include raw payload
            # OPTIONAL: set "id" if provider has a stable alert ID
            # "id": raw.get("<provider_id_field>"),
        }
```

### Step 2: Add to `config/settings.yaml`

Under the `sources:` section, add:
```yaml
sources:
  <provider>:
    path: "/webhook/<provider>"
    api_key: ""   # set via <PROVIDER>_API_KEY env var
```

### Step 3: Register in `agent47.py`

Add these two lines after the existing source imports:
```python
from sources.<provider> import <Provider>Source
_<provider>_source = <Provider>Source(settings=SETTINGS["sources"]["<provider>"])
app.include_router(_<provider>_source.router)
```

### Step 4: Test

```bash
# Start the agent
cd Agent47 && python agent47.py

# Send a test alert
curl -X POST http://localhost:8047/webhook/<provider> \
  -H "Content-Type: application/json" \
  -d '{"<your>": "test payload"}'

# Check the decision log
tail -1 logs/decisions.log | python3 -m json.tool
```

---

## Common Provider Field Mappings

| Provider | title | service | severity | environment |
|----------|-------|---------|----------|-------------|
| Datadog | alert_title | service (tag) | priority (P1-P5) | env (tag) |
| Prometheus/Alertmanager | labels.alertname | labels.job | labels.severity | labels.env |
| Grafana | title | ruleName | state (alerting/ok) | N/A |
| New Relic | name | entity.name | priority | N/A |
| PagerDuty inbound | payload.summary | payload.component | payload.severity | N/A |
| OpsGenie | message | source | priority | N/A |
| CloudWatch | AlarmName | Namespace | NewStateValue | N/A |

## Severity Hint Mapping
Agent47 normalizes severity hints to lowercase strings. Common mappings:

| Provider Value | Normalized |
|----------------|------------|
| CRITICAL, P0, SEV0 | critical |
| ERROR, HIGH, P1, SEV1 | error |
| WARNING, MEDIUM, P2, SEV2 | warning |
| INFO, LOW, P3 | info |
| DEBUG, P4, P5 | debug |

If your provider uses numeric severities (like Coralogix 1–6), map them
explicitly in your normalize() method as shown in sources/coralogix.py.

## Authenticating Inbound Webhooks

### API Key header (recommended)
```python
api_key = self.settings.get("api_key", "")
if api_key and request.headers.get("X-API-Key") != api_key:
    raise HTTPException(status_code=401, detail="Unauthorized")
```

### HMAC signature (for providers like GitHub, Stripe)
```python
import hmac, hashlib
secret = self.settings.get("webhook_secret", "").encode()
sig = request.headers.get("X-Hub-Signature-256", "").removeprefix("sha256=")
body = await request.body()
expected = hmac.new(secret, body, hashlib.sha256).hexdigest()
if not hmac.compare_digest(expected, sig):
    raise HTTPException(status_code=401, detail="Invalid signature")
payload = json.loads(body)
```
