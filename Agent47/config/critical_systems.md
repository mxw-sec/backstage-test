# Critical Systems Registry
# ==========================
# Agent47 checks every alert's `service` and `title` fields against this file.
# Systems are organized by tier scope (P0, P1, P2).
# A match elevates the alert to AT LEAST the tier scope of the matched system.
#
# Matching is case-insensitive substring match against alert.service and alert.title.
# Changes take effect on agent restart (or hot-reload if enabled).

---

## P0 Systems — Severity Zero (Full Production Outage Response)
# SLA: 2 minutes | Actions: Squadcast CRITICAL page + Slack #sev0 + bridge call + ticket
#
# ┌─────────────────────────────────────────────────────────┐
# │ TEMPLATE — Copy this block to add a P0 system           │
# │                                                         │
# │ - name: <service-name>                                  │
# │   owner: <team-name>                                    │
# │   squadcast_service: <squadcast-service-id>             │
# │   slack_channel: "#sev0-<name>"                         │
# │   description: "<what this system does>"                │
# │   keywords: ["<alert-title-pattern-1>", "<pattern-2>"]  │
# │   aliases: ["<alt-name-1>", "<alt-name-2>"]             │
# └─────────────────────────────────────────────────────────┘

- name: payment-gateway
  owner: platform-team
  squadcast_service: svc-payment-prod
  slack_channel: "#sev0-payments"
  description: "Primary payment processing gateway. Handles all customer transactions."
  keywords: ["payment", "transaction", "checkout", "billing"]
  aliases: ["payment", "pgw", "stripe-proxy", "payment-api"]

- name: auth-service
  owner: identity-team
  squadcast_service: svc-auth-prod
  slack_channel: "#sev0-auth"
  description: "Authentication and session management. All logins flow through this."
  keywords: ["auth", "login", "token", "session", "401", "403"]
  aliases: ["auth", "sso", "oauth", "authentication"]

- name: primary-database
  owner: data-team
  squadcast_service: svc-db-prod
  slack_channel: "#sev0-database"
  description: "Primary RDS/Postgres cluster. Source of truth for all application data."
  keywords: ["database", "postgres", "mysql", "rds", "primary", "replication"]
  aliases: ["postgres", "mysql", "rds-primary", "db-primary", "database"]

---

## P1 Systems — Critical (Production Impact Response)
# SLA: 5 minutes | Actions: Squadcast page + Slack #incidents + ticket
#
# ┌─────────────────────────────────────────────────────────┐
# │ TEMPLATE — Copy this block to add a P1 system           │
# │                                                         │
# │ - name: <service-name>                                  │
# │   owner: <team-name>                                    │
# │   squadcast_service: <squadcast-service-id>             │
# │   slack_channel: "#incidents"                           │
# │   description: "<what this system does>"                │
# │   keywords: ["<alert-title-pattern-1>", "<pattern-2>"]  │
# │   aliases: ["<alt-name-1>", "<alt-name-2>"]             │
# └─────────────────────────────────────────────────────────┘

- name: api-gateway
  owner: platform-team
  squadcast_service: svc-apigw-prod
  slack_channel: "#incidents"
  description: "Public API gateway. Routes all external traffic to backend services."
  keywords: ["api-gateway", "apigw", "kong", "nginx-gateway", "rate limit"]
  aliases: ["apigw", "kong", "nginx-gateway", "api gateway"]

- name: kubernetes-control-plane
  owner: infra-team
  squadcast_service: svc-k8s-prod
  slack_channel: "#incidents"
  description: "Kubernetes cluster control plane. Pod scheduling and service mesh."
  keywords: ["kubernetes", "k8s", "eks", "control plane", "etcd", "scheduler"]
  aliases: ["k8s", "eks", "gke", "aks", "kubernetes"]

- name: redis-cluster
  owner: data-team
  squadcast_service: svc-redis-prod
  slack_channel: "#incidents"
  description: "Redis cluster for sessions, caching, and rate limiting."
  keywords: ["redis", "cache", "elasticache", "session store"]
  aliases: ["redis", "elasticache", "cache"]

- name: message-queue
  owner: platform-team
  squadcast_service: svc-mq-prod
  slack_channel: "#incidents"
  description: "Kafka/SQS message broker. Async event processing backbone."
  keywords: ["kafka", "rabbitmq", "sqs", "queue", "consumer lag", "broker"]
  aliases: ["kafka", "rabbitmq", "sqs", "message broker"]

- name: load-balancer
  owner: infra-team
  squadcast_service: svc-lb-prod
  slack_channel: "#incidents"
  description: "Application load balancer. Ingress for all production traffic."
  keywords: ["load balancer", "alb", "elb", "haproxy", "nginx", "ingress"]
  aliases: ["alb", "elb", "haproxy", "lb"]

- name: fraud-detection
  owner: security-team
  squadcast_service: svc-fraud-prod
  slack_channel: "#incidents"
  description: "Real-time fraud detection engine. Protects all payment flows."
  keywords: ["fraud", "risk score", "suspicious", "anomaly"]
  aliases: ["fraud", "fraud-engine", "risk-detection"]

---

## P2 Systems — High (Non-Critical Production)
# SLA: 30 minutes | Actions: Slack #alerts + ticket
#
# ┌─────────────────────────────────────────────────────────┐
# │ TEMPLATE — Copy this block to add a P2 system           │
# │                                                         │
# │ - name: <service-name>                                  │
# │   owner: <team-name>                                    │
# │   slack_channel: "#alerts"                              │
# │   description: "<what this system does>"                │
# │   keywords: ["<alert-title-pattern-1>", "<pattern-2>"]  │
# │   aliases: ["<alt-name-1>", "<alt-name-2>"]             │
# └─────────────────────────────────────────────────────────┘

- name: notification-service
  owner: product-team
  slack_channel: "#alerts"
  description: "Email/SMS/push notification delivery. User-facing but not revenue-critical."
  keywords: ["notification", "email", "sms", "push", "delivery"]
  aliases: ["notifications", "mailer", "email-service"]

- name: search-service
  owner: product-team
  slack_channel: "#alerts"
  description: "Elasticsearch-backed product search. Degradation impacts UX not transactions."
  keywords: ["search", "elasticsearch", "opensearch", "index"]
  aliases: ["search", "elasticsearch", "opensearch"]

- name: cdn
  owner: infra-team
  slack_channel: "#alerts"
  description: "CDN for static assets. Outage causes slow loads but not outages."
  keywords: ["cdn", "cloudfront", "cloudflare", "asset", "cache miss"]
  aliases: ["cloudfront", "cloudflare", "cdn"]

- name: analytics-pipeline
  owner: data-team
  slack_channel: "#alerts"
  description: "Data pipeline for analytics and reporting. Not customer-facing."
  keywords: ["analytics", "pipeline", "etl", "dbt", "airflow"]
  aliases: ["analytics", "data-pipeline", "etl"]

---

## Non-Critical — No tier elevation applied
# These entries PREVENT false elevation of known dev/test services.

- dev-environment
- staging-environment
- load-testing
- documentation-site
- sandbox
- ci-runner
- local
