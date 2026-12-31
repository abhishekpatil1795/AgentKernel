# Optional EffectPlane extensions

## Offline contract drafting

`agentkernel.effectplane.drafter.draft_openapi_contracts()` reads an already available OpenAPI mapping and returns immutable `DraftContract` records. It does not call an LLM or make network requests. Only operations with an explicit `x-effectplane-class` extension are drafted. A draft remains `status="draft"`; a human must create and approve the contract through the tenant-scoped EffectPlane API before the worker can dispatch it.

Supported operation extensions are `x-effectplane-class`, `x-effectplane-idempotency-ttl`, `x-effectplane-lookup`, `x-effectplane-compensate`, `x-effectplane-compensation-lookup`, and `x-effectplane-precondition`. Drafts without lookup handlers carry a warning. The drafter requires an operation ID and rejects unsupported effect classes.

## Outbound gateway

`EffectGateway.forward(GatewayRequest(...))` is a restricted Python facade over `EffectDispatcher`. Every request carries a tenant, run, node, active contract, worker ID, fencing token, resource ID, validated arguments, and reservation. The PostgreSQL ledger remains responsible for tenant scoping, current policy and approval checks, immutable payload digests, budget holds, audit receipts, and Tx 1/Tx 2 ordering. The gateway accepts an adapter supplied by the host; it does not discover hosts, create routes, or expose an arbitrary URL proxy.

Both extensions are opt-in library components and are not mounted as new public HTTP routes by default.
