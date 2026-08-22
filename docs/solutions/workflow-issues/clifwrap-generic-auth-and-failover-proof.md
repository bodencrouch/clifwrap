---
title: Keep clifwrap auth generic and prove failover on the empty account
date: 2026-08-14
category: workflow-issues
module: clifwrap
problem_type: workflow_issue
component: tooling
severity: high
applies_when:
  - "Wrapping a provider CLI behind clifwrap and minting API keys through browser auth plus a password-manager vault"
  - "Proving account failover after adding or emptying a provider account"
  - "Launching Patchright against a login page that uses Turnstile or reCAPTCHA"
  - "Matching vault passkeys when the FIDO2 item is not the same login item as the email"
  - "Reading remaining credits from either a CLI status command or a usage JSON endpoint"
symptoms:
  - "Auth engine hardcoded provider names and vault CLI names instead of reading ~/.config/clifwrap/browser-auth.toml"
  - "Patchright launch leaked automation (fixed viewport, extra Chrome args, loc.fill(), typing during Turnstile Verifying, CDP WebAuthn) and hit error 600010 or stuck Verifying"
  - "Login page defaulted to Sign Up not Log In; identifier was input#username type=text, not type=email"
  - "Setting default to an empty account was treated as failover proof even though proactive_pick and admission skipped it"
  - "`[clifwrap] <name> failed (matched retry pattern: 402); retrying with <next>` never appeared because the empty account was never attempted"
root_cause: missing_workflow_step
resolution_type: workflow_improvement
related_components:
  - authentication
tags:
  - clifwrap
  - browser-auth
  - patchright
  - turnstile
  - failover
  - vault-passkeys
  - api-keys
  - capacity-control
---

# Keep clifwrap auth generic and prove failover on the empty account

## Context

A session that was supposed to sign empty wrapped-CLI accounts into a dashboard, harvest keys, and then prove that a depleted default actually retries onto a funded account burned most of its time on assumptions that looked like the next step. Subagents and one-off scripts treated three login-page facts as already true: the identifier field was `input[type="email"]`, a Sign In control was already on the first paint, and keys would be sitting on the page after the identity-provider hop. None of those held. Identifier fields are often `input#username` or a plain text box. The first paint is frequently a bot-check widget, a view switch, or an OAuth chooser — not the password form. Keys live on settings or API-key routes after a successful dashboard landing, not on the callback URL.

The same session then made the bot-check worse by "helping." Extra Chrome args, a fixed viewport, locale/timezone/user-agent overrides, and `fill()` on the identifier were added as stealth. The widget answered with error 600010 or sat on "Verifying" forever. The official launch recipe is the opposite of extra fingerprint injection: real Chrome channel, no viewport override, no extra args. `fill()` is an instant DOM write and is exactly the signal the widget is looking for.

Password-manager lookup wasted another pass because the passkey did not live on the vault item whose login username matched the account email. It lived on a sibling item. The match that matters is the credential's `userName`, not which item's login username happens to hold the address.

Finally, capacity-aware start was mistaken for failover. The wrapper printed `starting on <funded>` and never called the empty default. That was treated as proof that retry works. The user rejected it: a start-order rewrite is not a retry. Real retry is an upstream failure (commonly 402 / quota) followed by `failed … retrying with`. Forcing the first attempt onto the empty default requires temporarily disabling `proactive_pick` and `capacity_control`, then restoring the backup. Credits endpoints also differ per wrapped CLI; remaining must be read from that provider's usage config or from a usage URL recorded in `browser-auth.toml`, not from a guessed "credits" path.

## Guidance

Treat dashboard login as a state machine, not a scripted form. Read targets from `~/.config/clifwrap/browser-auth.toml`. Do not hardcode login URLs, key prefixes, identity-provider hosts, or wrapped-CLI names in the auth engine. Probe a new dashboard with `scripts/browser-auth/clifwrap_ops.py probe --login-url` (buttons, inputs, frames; no secrets) before writing selectors. Identifier may be `input#username` (text), not `type=email`. The engine walks selectors in this order: `input[type="email"]`, then `#username` / `#email`, then name and autocomplete variants (`scripts/browser-auth/patchright_session_auth.py:42-50`). Use `view_switch` labels from config when Sign In is not the first paint (`scripts/browser-auth/patchright_session_auth.py:347-349`). After OAuth or identifier success, harvest from configured `harvest_paths` (team-id substitution included). Do not assume the key is in the current DOM (`scripts/browser-auth/patchright_session_auth.py:300-329`).

Drive browser automation with the official recipe only. Persistent context is launched with `channel="chrome"` (or `PATCHRIGHT_CHANNEL`), headed unless explicitly disabled, and `no_viewport=True`. No locale, timezone, user-agent, or extra Chrome args (`scripts/browser-auth/patchright_session_auth.py:488-495`). Those extras leak and trip the bot-check widget.

Do not `fill()` identifiers. Click the field, select-all, backspace, then `keyboard.type(..., delay=75)` (`scripts/browser-auth/patchright_session_auth.py:153-167`). The comment on that path is the rule: `fill()` is an instant DOM write and trips bot checks.

Hands-off while the widget is pending. `challenge_state` returns failed / pending / present / solved / none; `wait_challenge_ready` may also return `ready`. Pending text is `verifying you are human` / `checking your browser`. Do not click Continue or Troubleshoot on that branch — those labels are used only after `failed`. The widget itself may still be clicked when state is `present`, and again on pending attempts 2 and 5 (`scripts/browser-auth/patchright_session_auth.py:224-257`). On `failed` (error 600010, "Verification failed" — a missing widget is `none`, not failure), Troubleshoot or reload (`scripts/browser-auth/patchright_session_auth.py:248-255`), then `wait_for_user` for 60s (`scripts/browser-auth/patchright_session_auth.py:260-275`). Fill the identifier only after the challenge is ready or solved. Re-check after fill before submitting (`scripts/browser-auth/patchright_session_auth.py:389-400`).

Attach CDP WebAuthn only after leaving the bot-check page. Virtual authenticators are a fingerprint. Prefer OAuth when a passkey exists, and install the credential only after the identity-provider hop (`scripts/browser-auth/patchright_session_auth.py:358-368`). The hop URL and button label come from `oauth_url_regex` / `oauth_button` in the auth table — not from code.

Talk to the vault only through the password-manager bridge. The auth engine must not call a password-manager CLI, must not print secrets, and must match passkeys on credential `userName` (with login username as fallback), not on "the item whose login username is this email" (`.agents/skills/clifwrap-browser-auth/scripts/vault_bridge.py:42-52`). If `has-passkey` is false for the account email, search sibling items for a FIDO credential whose `userName` equals that email before concluding there is no passkey.

Do not treat capacity-aware start as failover proof. When `proactive_pick` is enabled, the wrapper snapshots remaining, calls `select_starting_account`, and reorders the attempt list so the first upstream call is already the funded account. The notice is `starting on <name>: <reason>` — not a retry. `select_starting_account` keeps the active account only when its remaining is at or above `estimated_cost + reserve_threshold`; otherwise it picks the snapshot with the most remaining that meets preferred, then cost floor, then falls back. Admission can also persist a new default without ever running the empty account.

Real retry is only the attempt loop after a failed upstream call. A failed attempt is retryable only if it matches `retry_patterns`, `retry_exit_codes`, or `retry_on_any_error`. If another account remains, the wrapper persists that next default and prints `[clifwrap] <account> failed (<reason>); retrying with <next>`. That stderr line is the proof the user accepted. A quota-class failure on the empty default (whatever pattern the live provider table lists — this session's table matched `402`) followed by that line is the demonstration. A start-order rewrite that never invokes the empty default is not. Packaged catalog patterns include `quota` / `usage limit`; do not assume `402` is built in.

`proactive_pick` defaults to true whenever the provider has `status_command` or `usage`. To force the first attempt onto the empty persisted default, use `scripts/browser-auth/clifwrap_ops.py prove-failover --provider <name>`: it backs up the provider table, sets `proactive_pick = false`, disables `capacity_control` for that provider, runs the configured `prove_args` on the lowest-credit account, then restores the backup in `finally`. Do not leave the override in the live table.

Credits APIs are not interchangeable. `scripts/browser-auth/clifwrap_ops.py credits` reads each provider's `usage_url` plus `usage_remaining_path` or `usage_used_path` / `usage_limit_path` from the auth table. If remaining is absent, it is `limit - used`. One wrapped CLI may expose remaining directly; another may expose used/limit only. Do not copy another provider's path or invent a `/credits` endpoint.

After a key lands: store it through the secret I/O helper, `clifwrap account enable`, then the configured `status_args` (default `--status`). Skip unless `--force` is a local prefix-and-length check on the stored env value, not a live status call.

## Why This Matters

Each of the burned assumptions costs a full headed session: bot-check cooldown, human wait, vault unlock, and a wrapped-CLI call that never exercised the path under test. Per this session's conclusion, extra fingerprint injection coincided with 600010 / "Verifying" hangs that look like "the widget is broken" and invite more stealth args. Matching a passkey to the wrong vault item looks like "this account has no passkey," which pushes the flow onto the identifier path and back into the widget.

Misreading `starting on` as failover is worse than a wasted login: it ships a false proof. Capacity-aware start is working as designed when it skips the empty default. The user asked whether retry works after the empty account is actually attempted. Only the `failed … retrying with` line after a retryable upstream failure answers that. If operators "prove" retry by watching start-order notices, they will not notice when retry classification, 402 patterns, or the attempt loop regress.

Leaving `proactive_pick = false` (or a stripped `capacity_control`) in the live table after a forced-default test permanently undoes headroom-first start. The next real command will burn the empty default again — the opposite of what the feature is for.

Guessing a credits path reports the wrong remaining, so start selection either clings to a depleted default or skips a funded one. The failure mode is not missing code; it is not reading the config that is already there.

## When to Apply

- A wrapped-CLI account is disabled or its env key is empty, and the task is dashboard login, passkey attach, or key harvest.
- A login page is stuck on a bot-check widget (error 600010, "Verification failed", "Verifying" that never completes).
- A subagent or script is about to assume `type=email`, a visible Sign In button, or keys on the post-OAuth page.
- Browser launch is being "hardened" with viewport, locale, user-agent, or extra Chrome args, or identifiers are being `fill()`'d.
- Password-manager lookup returns no passkey for an email that should have one — check sibling items' credential `userName` before giving up.
- Someone offers `starting on <funded>` (or a changed default with no upstream call) as proof that failover works.
- The test requires the empty persisted default to be the first attempt: run `prove-failover`, which disables `proactive_pick` and `capacity_control` from a backup, runs once, and restores.
- Remaining quota is needed for scheduling or for choosing which account to enable: run `credits` or read that provider's usage HTTP config.

## Examples

**Login selectors (before / after).** Before: `page.fill('input[type="email"]', email)` then click Sign In, then scrape the current URL for a key. After: wait until `challenge_state` is not `pending`/`failed`; optionally click configured `view_switch` labels; locate identifier via the shared selector list (`type=email` first, then `#username` / name / autocomplete); `keyboard.type` with delay; harvest by walking `harvest_paths` after a success-URL match. If the first paint is OAuth and a passkey exists, take that path and attach CDP only after the configured identity-provider URL appears.

**Launch recipe (before / after).** Before: persistent context with `--disable-blink-features=AutomationControlled`, a 1280×720 viewport, `en-US` locale, a spoofed user-agent, and `fill()` on the identifier — widget returns 600010 or "Verifying" indefinitely. After: `launch_persistent_context(user_data, channel="chrome", headless=False, no_viewport=True)` and typed keystrokes only. On 600010: Troubleshoot/reload, then the 60s human wait. Do not add more args.

**Passkey lookup (before / after).** Before: open the vault item whose login username is the account email, see no FIDO credential, conclude "no passkey," type the identifier, retrigger the widget. After: call the password-manager bridge `has-passkey` / `passkey-cdp` with that email; if empty, inspect other items for `fido2Credentials[].userName` equal to the email. Use that credential. The item title and login username are not the join key.

**Failover proof (before / after).** Before: default account is empty; wrapper prints `starting on funded: funded selected with remaining N >= preferred P`; funded command succeeds; report "failover works." User rejects. After: `python3 scripts/browser-auth/clifwrap_ops.py prove-failover --provider <name>` so the empty default runs first; expect a retryable failure (a configured pattern such as `quota`, or `402` if that string is in the live table) and stderr `[clifwrap] <empty> failed (<reason>); retrying with <funded>`; the script restores config and the previous default. That line is the only accepted proof. Per this session's live table: start on the lowest-credit account, `failed (matched retry pattern: 402); retrying with` a funded account, exit 0.

**Remaining quota (before / after).** Before: GET a guessed `/credits` and read `credits` or copy another provider's JSON path; start selection then ranks accounts on a number that is not remaining. After: `python3 scripts/browser-auth/clifwrap_ops.py credits` using each provider's `usage_url` plus remaining or used/limit paths. Different wrapped CLIs keep different shapes; the config is the contract.

## Related

- `.agents/skills/clifwrap-browser-auth/SKILL.md` — launch recipe, no-`fill()`, challenge wait, vault-bridge-only, trap checklist.
- `scripts/browser-auth/patchright_session_auth.py` — identifier list, challenge state machine, harvest paths, official launch factory.
- `scripts/browser-auth/clifwrap_ops.py` — credits, login probe, restore-safe failover proof.
- `.agents/skills/clifwrap-browser-auth/scripts/vault_bridge.py` — passkey match on credential `userName`.
- Wrapper package ops/config (sibling tree): proactive pick and capacity skip are product features; they do not document the operator proof procedure this learning adds.
