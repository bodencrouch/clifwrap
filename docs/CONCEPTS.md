# Concepts

Shared domain vocabulary for this project — entities, named processes, and status concepts with project-specific meaning. Seeded with core domain vocabulary, then accretes as ce-compound and ce-compound-refresh process learnings; direct edits are fine. Glossary only, not a spec or catch-all.

## Wrapped CLI operations

### Wrapped CLI
A third-party command-line tool invoked through clifwrap so account selection, retries, and capacity checks happen before the real binary runs.

### Account
A named identity under one provider, with its own env key and enablement. Distinct from a vault login item: the same email can appear on both, but they are not the same object.

### Browser auth
The headed Patchright flow that signs an Account into a provider dashboard and harvests an API key into the secret store. Targets (login URL, key prefix, harvest routes, identity-provider button) come from config, not from the engine.

### Key harvest
Walking configured post-login routes for a token that matches the provider's key prefix. The key is not expected on the identity-provider callback page.

### Vault passkey
A FIDO credential stored in the password-manager vault. The join key is the credential's `userName`, which can live on a sibling vault item whose login username is a different address.

### Challenge widget
The bot-check iframe (Turnstile, reCAPTCHA, or similar) on a login page. While it says it is verifying the visitor, automation must not type or submit Continue. The engine classifies error 600010 and a stuck verifying spinner as failed or pending widget outcomes.

## Capacity and retry

### Proactive pick
Reordering the attempt list so the first upstream call is already a funded Account. The notice is `starting on`, not a retry. Defaults on when the provider has a status command or a usage endpoint.

### Capacity control
Admission that can execute, queue, shed, or re-point the default Account using remaining quota plus a reserve threshold — before any wrapped command runs.

### Failover
Retry after a retryable upstream failure (commonly quota / 402). Proof is stderr `failed … retrying with`. Distinct from Proactive pick: a start-order rewrite that never calls the empty Account is not Failover.

## Flagged ambiguities

- "'failover' had been used for both Proactive pick (`starting on`) and retry-after-failure — these are distinct."
- "'account' had been used for both a clifwrap Account and a vault login item — these are distinct."
