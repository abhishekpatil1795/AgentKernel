# Local Keycloak OIDC

`docker compose up --build -d` starts Keycloak at `http://localhost:8081`. The imported `agentkernel` realm has a confidential authorization-code client with PKCE. Local-only credentials are in `ops/keycloak/agentkernel-realm.json`; do not use them outside the local test stack.

Provision a tenant whose name matches `OIDC_TENANT_NAME` (default `agentkernel-oidc-demo`) and a local AgentKernel user whose username matches the Keycloak `preferred_username` claim. The local realm test identity is `oidc-approver`. Use the sign-in screen's **Continue with single sign-on** link.

The API stores the one-time state, nonce and PKCE verifier in the shared database with a five-minute expiry. The callback atomically consumes that state, then validates the ID-token signature, issuer, audience, expiry and nonce before mapping the identity to a pre-provisioned user. It hands the standard AgentKernel session to the app and removes the fragment from browser history. A replayed callback or a user without an existing tenant/username mapping is rejected.

The local callback flow was exercised in Chromium and the returned session was accepted by `/api/v1/dashboard`. Production deployment still requires a managed issuer, unique client secret, HTTPS callback, and shared state/session operations appropriate to the deployment topology.
