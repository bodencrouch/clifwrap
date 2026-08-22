#!/usr/bin/env python3
"""Idempotent Patchright sign-in for any wrapped CLI provider.

Provider names and login URLs come from config, not this file.
Vault access goes through vault_bridge.py only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore

from patchright.sync_api import TimeoutError as PlaywrightTimeout
from patchright.sync_api import sync_playwright

HOME = Path.home()
CONFIG = Path(os.environ.get("CLIFWRAP_BROWSER_AUTH_TOML", HOME / ".config/clifwrap/browser-auth.toml"))
SECRETS = HOME / ".config/secrets.env"
CHROME = HOME / ".local/share/persona-sessions/chrome/cli-logins"
DEBUG = Path("/tmp/clifwrap-auth-debug")
SECRET_IO = Path(os.environ.get("CLIFWRAP_SECRET_IO", str(HOME / ".agents/skills/secret-session-hygiene/scripts/secret_io.py")))
VAULT = Path(__file__).resolve().parents[2] / ".agents/skills/clifwrap-browser-auth/scripts/vault_bridge.py"
WAIT_S = int(os.environ.get("CLIFWRAP_AUTH_WAIT_S", "60"))

CHALLENGE_FAIL = re.compile(
    r"verification failed|couldn.?t load the security challenge|error code:\s*600010|"
    r"verification expired|confirm you.?re not a robot",
    re.I,
)
CHALLENGE_PENDING = re.compile(r"verifying you are human|verify you are human|checking your browser", re.I)
IDENTIFIER_SEL = [
    'input[type="email"]',
    "input#username",
    "input#email",
    'input[name="username"]',
    'input[name="email"]',
    'input[autocomplete="email"]',
    'input[autocomplete="username"]',
]


def load_toml(path: Path) -> dict:
    return tomllib.loads(path.read_text()) if path.exists() else {}


def load_env() -> dict[str, str]:
    out: dict[str, str] = {}
    if not SECRETS.exists():
        return out
    for raw in SECRETS.read_text().splitlines():
        if not raw.strip() or raw.strip().startswith("#") or "=" not in raw:
            continue
        k, v = raw.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def vault_json(*args: str) -> dict:
    proc = subprocess.run(["python3", str(VAULT), *args], text=True, capture_output=True)
    try:
        return json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return {"ok": False}


def read_secret_file(path: str) -> str:
    p = Path(path)
    try:
        return p.read_text()
    finally:
        try:
            p.unlink()
        except OSError:
            pass


def put_env(key: str, value: str) -> None:
    proc = subprocess.run(["python3", str(SECRET_IO), "put-env", key], input=value.encode(), capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError("put-env failed")


def enable_account(provider: str, name: str) -> None:
    subprocess.run(["clifwrap", "account", "enable", provider, name], check=False, capture_output=True)


def extract_key(text: str, prefix: str, min_len: int) -> str | None:
    match = re.search(rf"{re.escape(prefix)}[A-Za-z0-9_-]{{{min_len},}}", text or "")
    return match.group(0) if match else None


def visible_text(page, limit: int = 2000) -> str:
    try:
        return (page.inner_text("body") or "")[:limit]
    except Exception:
        return ""


def snap(page, account: str, label: str) -> None:
    dest = DEBUG / account
    dest.mkdir(parents=True, exist_ok=True)
    try:
        page.screenshot(path=str(dest / f"{int(time.time())}_{label}.png"), full_page=False)
    except Exception:
        pass


def click_first(page, names: list[str], timeout: int = 3500) -> bool:
    for name in names:
        for role in ("button", "link"):
            try:
                page.get_by_role(role, name=re.compile(name, re.I)).first.click(timeout=timeout)
                return True
            except Exception:
                pass
        try:
            page.get_by_text(re.compile(rf"^{name}$", re.I)).first.click(timeout=800)
            return True
        except Exception:
            pass
    return False


def human_click_locator(page, loc) -> bool:
    try:
        box = loc.bounding_box()
        if not box:
            loc.click()
            return True
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=12)
        page.wait_for_timeout(120)
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        return True
    except Exception:
        try:
            loc.click()
            return True
        except Exception:
            return False


def fill_identifier(page, value: str) -> bool:
    for sel in IDENTIFIER_SEL:
        loc = page.locator(sel).first
        try:
            if loc.count() and loc.is_visible():
                human_click_locator(page, loc)
                page.wait_for_timeout(250)
                # fill() is an instant DOM write and trips bot checks
                loc.press("Control+A")
                loc.press("Backspace")
                page.keyboard.type(value, delay=75)
                return True
        except Exception:
            continue
    return False


def challenge_token_present(page) -> bool:
    for sel in (
        'input[name="cf-turnstile-response"]',
        "textarea#g-recaptcha-response",
        'textarea[name="g-recaptcha-response"]',
        'input[name="captcha"]',
    ):
        loc = page.locator(sel).first
        try:
            if loc.count():
                val = loc.input_value()
                if val and len(val) > 20:
                    return True
        except Exception:
            continue
    return False


def challenge_state(page) -> str:
    text = visible_text(page, 2500)
    if CHALLENGE_FAIL.search(text):
        return "failed"
    if CHALLENGE_PENDING.search(text):
        return "pending"
    if challenge_token_present(page):
        return "solved"
    for frame in page.frames:
        url = frame.url or ""
        if "challenges.cloudflare.com" in url or "recaptcha" in url:
            return "present"
    return "none"


def click_challenge_widget(page) -> bool:
    for frame in page.frames:
        url = frame.url or ""
        if "challenges.cloudflare.com" not in url and "recaptcha" not in url:
            continue
        try:
            box = frame.locator("body").bounding_box()
            if not box or box["width"] < 8:
                continue
            # checkbox sits on the left of the widget
            x = box["x"] + min(28, box["width"] / 4)
            y = box["y"] + box["height"] / 2
            page.mouse.move(x, y, steps=16)
            page.wait_for_timeout(180)
            page.mouse.click(x, y)
            return True
        except Exception:
            continue
    return False


def wait_challenge_ready(page, retries: int = 8) -> str:
    """Hands-off until the widget solves. Do not type while it says Verifying."""
    for attempt in range(retries):
        page.wait_for_timeout(1500)
        state = challenge_state(page)
        if state in {"solved", "none"}:
            return state
        if state == "present":
            page.wait_for_timeout(2500)
            state = challenge_state(page)
            if state in {"solved", "none"}:
                return state
            if state == "present":
                click_challenge_widget(page)
                page.wait_for_timeout(2500)
                state = challenge_state(page)
                if state in {"solved", "none", "present"}:
                    return "ready" if state != "failed" else "failed"
        if state == "pending":
            # leave it alone; clicking Continue/Troubleshoot here keeps it stuck
            page.wait_for_timeout(4000)
            if challenge_state(page) == "pending" and attempt in {2, 5}:
                click_challenge_widget(page)
            continue
        if state == "failed":
            snap(page, "_challenge", f"fail_{attempt}")
            if not click_first(page, [r"^Troubleshoot$", r"^Try again$", r"^Retry$"]):
                try:
                    page.reload(wait_until="domcontentloaded", timeout=30000)
                except Exception:
                    pass
            page.wait_for_timeout(3000)
            continue
    return challenge_state(page)


def wait_for_user(page, account: str, reason: str) -> str:
    print(f"WAITING {WAIT_S}s: {reason}", flush=True)
    snap(page, account, "wait")
    start = time.time()
    start_url = page.url or ""
    while time.time() - start < WAIT_S:
        if page.is_closed():
            return "page-closed"
        url = page.url or ""
        if url != start_url and not re.search(r"login|signin|sign-in|identifier|challenge", url, re.I):
            return "user-completed"
        if challenge_state(page) == "failed":
            wait_challenge_ready(page, retries=1)
        time.sleep(1.5)
    snap(page, account, "wait_timeout")
    return "user-timeout"


def install_passkey(page, cdp_cred: dict) -> None:
    client = page.context.new_cdp_session(page)
    client.send("WebAuthn.enable")
    added = client.send(
        "WebAuthn.addVirtualAuthenticator",
        {
            "options": {
                "protocol": "ctap2",
                "transport": "internal",
                "hasResidentKey": True,
                "hasUserVerification": True,
                "isUserVerified": True,
                "automaticPresenceSimulation": True,
            }
        },
    )
    client.send(
        "WebAuthn.addCredential",
        {"authenticatorId": added["authenticatorId"], "credential": cdp_cred},
    )


def harvest(page, target: dict) -> str | None:
    prefix = target["key_prefix"]
    min_len = int(target.get("key_min_len", 32))
    paths = list(target.get("harvest_paths") or [])
    current = page.url or ""
    team = re.search(r"/t/([^/?#]+)", current)
    if team:
        tid = team.group(1)
        paths = [p.replace("{team}", tid) for p in paths] + paths
    seen = set()
    for path in paths:
        url = path if path.startswith("http") else None
        if url and url in seen:
            continue
        if url:
            seen.add(url)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except Exception:
                continue
            page.wait_for_timeout(1500)
        key = extract_key(page.content(), prefix, min_len) or extract_key(visible_text(page, 8000), prefix, min_len)
        if key:
            return key
        click_first(page, [r"API keys?", r"Settings", r"Create.*key", r"Generate", r"Reveal", r"Show", r"Copy"])
        page.wait_for_timeout(800)
        key = extract_key(page.content(), prefix, min_len) or extract_key(visible_text(page, 8000), prefix, min_len)
        if key:
            return key
    return None


def already_valid(env_key: str, prefix: str) -> bool:
    val = load_env().get(env_key, "")
    return bool(val.startswith(prefix) and len(val) >= len(prefix) + 16)


def sign_in(page, account: dict, target: dict, cdp_cred: dict | None) -> tuple[str | None, str]:
    login_url = target["login_url"]
    success_re = re.compile(target.get("success_url_regex") or r"/app|/home|onboarding|dashboard", re.I)
    page.goto(login_url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(1200)
    url_now = page.url or ""
    if success_re.search(url_now) and not re.search(r"login|signin|sign-in|identifier|callback", url_now, re.I):
        key = harvest(page, target)
        return key, "already-in-app" if key else "in-app-no-key"

    for label in target.get("view_switch") or []:
        click_first(page, [label])
        page.wait_for_timeout(400)

    state = wait_challenge_ready(page)
    if state == "failed":
        wait_for_user(page, account["name"], "security-challenge-failed")
        state = challenge_state(page)
        if state == "failed":
            return None, "challenge-failed"

    if cdp_cred:
        # CDP WebAuthn is a fingerprint. Never attach on accounts.google.com — Google
        # rejects the browser as "not secure". Complete OAuth without virtual passkey.
        oauth = target.get("oauth_button")
        oauth_url_re = re.compile(target.get("oauth_url_regex") or r".")
        if oauth and click_first(page, [oauth]):
            try:
                page.wait_for_url(oauth_url_re, timeout=15000)
            except PlaywrightTimeout:
                pass
            if "accounts.google.com" in (page.url or "") and re.search(
                r"browser or app may not be secure|couldn.?t sign you in",
                visible_text(page, 2000),
                re.I,
            ):
                wait_for_user(page, account["name"], "google-blocked-automation-retry-with-chrome")
                if re.search(
                    r"browser or app may not be secure|couldn.?t sign you in",
                    visible_text(page, 2000),
                    re.I,
                ):
                    return None, "google-blocked-automation"
            try:
                page.get_by_text(account["email"], exact=False).first.click(timeout=4000)
            except Exception:
                fill_identifier(page, account["email"])
                click_first(page, [r"^Next$", r"^Continue$"])
            for _ in range(6):
                url_now = page.url or ""
                if success_re.search(url_now) or not oauth_url_re.search(url_now):
                    break
                click_first(page, [r"Use (your )?passkey", r"^Continue$", r"^Next$", r"^Try again$"])
                page.wait_for_timeout(1500)
            click_first(page, [r"^Authorize$", r"^Allow$", r"^Continue$", r"^Accept$"])
            page.wait_for_timeout(1500)
            if success_re.search(page.url or "") or "login" not in (page.url or "").lower():
                key = harvest(page, target)
                return key, "oauth-done" if key else "oauth-no-key"

    # Identifier path: never type or submit while the widget says Verifying.
    state = wait_challenge_ready(page)
    if state in {"failed", "pending"}:
        wait_for_user(page, account["name"], "security-challenge-before-fill")
        if challenge_state(page) in {"failed", "pending"}:
            return None, "challenge-stuck"
    fill_identifier(page, account["email"])
    snap(page, account["name"], "filled")
    state = wait_challenge_ready(page)
    if state in {"failed", "pending"}:
        wait_for_user(page, account["name"], "security-challenge-after-fill")
        if challenge_state(page) in {"failed", "pending"}:
            return None, "challenge-stuck"
    click_first(page, [r"^Continue$", r"^Sign in$", r"^Log in$", r"^Next$"])
    page.wait_for_timeout(1500)
    if not success_re.search(page.url or ""):
        wait_for_user(page, account["name"], "complete-sign-in")
    key = harvest(page, target)
    return key, "harvested" if key else "no-key"


def run_target(factory, provider: str, target: dict, account: dict, force: bool) -> dict:
    env_key = account["env"]
    row = {
        "provider": provider,
        "account": account["name"],
        "had_passkey": False,
        "key": False,
        "status": "",
        "skipped": False,
    }
    if not force and already_valid(env_key, target["key_prefix"]):
        row["skipped"] = True
        row["status"] = "already-valid"
        row["key"] = True
        return row
    rp = target.get("passkey_rp") or ""
    probe = vault_json("has-passkey", "--email", account["email"], *(["--rp", rp] if rp else []))
    cdp_cred = None
    if probe.get("ok"):
        got = vault_json("passkey-cdp", "--email", account["email"], *(["--rp", rp] if rp else []))
        if got.get("ok") and got.get("path"):
            cdp_cred = json.loads(read_secret_file(got["path"]))
            row["had_passkey"] = True
    profile = CHROME / f"{provider}__{account['name']}"
    profile.mkdir(parents=True, exist_ok=True)
    os.chmod(profile, 0o700)
    context = factory(str(profile))
    page = context.pages[0] if context.pages else context.new_page()
    try:
        key, status = sign_in(page, account, target, cdp_cred)
        row["status"] = status
        if key:
            put_env(env_key, key)
            enable_account(provider, account["name"])
            row["key"] = True
    except Exception as exc:
        row["error"] = type(exc).__name__ + ": " + str(exc)[:180]
    finally:
        context.close()
    return row


def functional_test(provider: str, target: dict, account: dict) -> dict:
    env_key = account["env"]
    val = load_env().get(env_key, "")
    prefix = target["key_prefix"]
    if not val.startswith(prefix):
        return {"ok": False, "reason": "no-key"}
    orig = Path.home() / ".local/state/clifwrap/originals" / provider
    if not orig.exists():
        return {"ok": True, "reason": "key-stored-no-binary"}
    env = os.environ.copy()
    env["CLIFWRAP_BYPASS"] = "1"
    env[target.get("runtime_env", env_key.split("_")[0] + "_API_KEY")] = val
    # also set the exact env name the binary expects if given
    if target.get("runtime_env"):
        env[target["runtime_env"]] = val
    args = [str(orig), *(target.get("status_args") or ["--status"])]
    proc = subprocess.run(args, env=env, text=True, capture_output=True, timeout=30)
    text = proc.stdout + proc.stderr
    ok = proc.returncode == 0 and re.search(target.get("status_ok_regex") or r"Authenticated", text)
    return {"ok": bool(ok), "returncode": proc.returncode}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", action="append", dest="providers")
    parser.add_argument("--account", action="append", dest="accounts")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--headed", action="store_true", default=os.environ.get("PATCHRIGHT_HEADED", "1") != "0")
    args = parser.parse_args()
    cfg = load_toml(CONFIG)
    providers = cfg.get("providers") or {}
    wanted_p = set(args.providers or providers)
    wanted_a = set(args.accounts or [])
    DEBUG.mkdir(parents=True, exist_ok=True)
    CHROME.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as p:
        def factory(user_data: str):
            # Official Patchright recipe: real Chrome, no viewport, no extra fingerprint args.
            return p.chromium.launch_persistent_context(
                user_data,
                channel=os.environ.get("PATCHRIGHT_CHANNEL", "chrome"),
                headless=not args.headed,
                no_viewport=True,
            )

        for provider, block in providers.items():
            if provider not in wanted_p:
                continue
            target = block.get("browser_auth") or block
            for account in target.get("accounts") or []:
                if wanted_a and account["name"] not in wanted_a:
                    continue
                print(f"== {provider}/{account['name']} ==", flush=True)
                row = run_target(factory, provider, target, account, args.force)
                row["test"] = functional_test(provider, target, account) if row.get("key") else {"ok": False}
                results.append(row)
                print(
                    f"  skip={row['skipped']} passkey={row['had_passkey']} "
                    f"key={row['key']} status={row['status']} test={row['test'].get('ok')}",
                    flush=True,
                )
    report = HOME / ".local/state/clifwrap/patchright_session_auth_report.json"
    report.write_text(json.dumps({"results": results, "ts": int(time.time())}, indent=2))
    return 0 if any(r.get("key") for r in results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
