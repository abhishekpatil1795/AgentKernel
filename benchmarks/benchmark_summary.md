# EffectPlane benchmark

Seed `17` · 100 paired runs · fault-injected ASGI mock · PostgreSQL temporary schema.

| Strategy | Confirmed | Missing | Duplicates | Reconciliations | p95 wall seconds |
|---|---:|---:|---:|---:|---:|
| simple_retry | 100 | 0 | 0 | 0 | 0.008755 |
| effectplane | 100 | 0 | 0 | 69 | 0.186246 |

The simple-retry baseline uses a stable idempotency key and retries one 5xx once. EffectPlane persists dispatch intent, then reconciles uncertain outcomes through lookup. This run is local test infrastructure, not a live-provider performance claim.
