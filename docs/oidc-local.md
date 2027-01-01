# Local Keycloak OIDC

Local Compose uses an authorization-code client with PKCE at `http://localhost:8081/realms/agentkernel`. Local credentials are for disposable development only.

Use the tenant named by `OIDC_TENANT_NAME` and a provisioned local identity. For an approver, complete invitation enrollment first. A trusted administrator must verify the pair of issuer and stable subject with the identity provider, then insert `issuer, subject, tenant_id, user_id` into `oidc_identities` using parameterized SQL. The issuer is the exact configured issuer without a trailing slash. Each issuer and subject maps to one local identity. Display names and email addresses confer no access.

The login request saves the nonce and PKCE verifier with a five-minute one-use state and binds it to an HttpOnly SameSite=Lax cookie. The callback checks the cookie before consuming state. It validates the token and looks up the provisioned subject. Browser navigation returns to the root with an HttpOnly SameSite=Strict session cookie. HTTPS redirects enable the Secure flag. Cookie writes require an exact origin. Use HTTPS, a unique client secret and a managed issuer outside local development.

Run `npm run test:oidc` after provisioning the test identity. The mocked unit flow runs without Keycloak.
