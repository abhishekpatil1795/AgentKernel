# Hosted demo (Render + Neon)

The [hosted demo](https://agentkernel-cloud-demo.onrender.com/) is live. The [GitHub Pages sandbox](https://abhishekpatil1795.github.io/AgentKernel/) remains available as a browser-only fallback. The local kernel remains loopback-only. This is a synthetic portfolio demo, not production infrastructure.

- Render: one free Python web service, serving the existing real console and a co-located synthetic execution loop; no paid background worker.
- Neon: fresh dedicated PostgreSQL database, direct TLS connection for initialization. Set DATABASE_URL only in Render's secret environment settings; never in GitHub, logs or chat.
- PostgreSQL: serialize correctness-critical writes with a transaction-scoped advisory lock, preserve immutable definitions via triggers and preserve tenant foreign keys. This is intentionally a low-throughput reference design.
- Public profile: exact HTTPS Render host, same-origin writes, bounded body, authentication rate limit, HSTS, bounded public demo tenant/member/agent/workflow/run counts. Existing auth and authorization remain.
- No real credentials reused, external model calls, real transactions or sensitive data.
- Free compute can sleep and resume; queued jobs can pause while Render sleeps. The free service's synthetic worker only works while the service process is available.

## Verification gate

1. GitHub Actions PostgreSQL regression suite must pass against disposable CI PostgreSQL.
2. Verify hosted origin handling and health checks; review remaining security risks.
3. Create a dedicated free Neon project and empty database, configure a TLS-enabled database connection in Render's secret environment. No database credentials in GitHub.
4. Create a free Render web service from this candidate branch. Verify readiness confirms PostgreSQL, register a fictional workspace, execute a synthetic workflow, test separate approver, logout, and persistent state after reload.
5. Only after the confirmed deployment, update the README and repository website link to the verified Render URL.

Do not expose the local-only developmental entry point, and do not replace the existing live link before the new service is verified.

## Deployment verification — December 22, 2026

- [Public readiness](https://agentkernel-cloud-demo.onrender.com/api/v1/health/ready): `status=ready`, `storage=postgresql`, `mode=hosted-synthetic`.
- [PostgreSQL regression CI](https://github.com/abhishekpatil1795/AgentKernel/actions/runs/50981629989) and [local regression CI](https://github.com/abhishekpatil1795/AgentKernel/actions/runs/50981629785) passed for deployed commit `cb171c2`.
- The hosted console registered a fictional workspace, toggled theme, provisioned and launched a synthetic workflow, signed out, signed back in, and showed the same persisted run in `waiting approval` with four units spent. The separately authorized approval completion was not manually exercised on the hosted instance.
- Initial startup attempts failed due to database authentication. The dedicated Neon role password was rotated; the failed Render service was replaced and the replacement deployed successfully. The credential remains only in the service's environment settings, not Git.
- Render free compute, Neon free database, Singapore region; cold starts and quota limits apply. This is a portfolio demonstration, not a production-ready service.
