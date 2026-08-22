#!/usr/bin/env python3
"""Generic ops for wrapped CLIs: credits, login probe, real retry-failover proof.

No provider names in this file. All URLs, prefixes, and prove args come from
~/.config/clifwrap/browser-auth.toml (and clifwrap config for account lists).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore

HOME = Path.home()
AUTH_TOML = Path(os.environ.get("CLIFWRAP_BROWSER_AUTH_TOML", HOME / ".config/clifwrap/browser-auth.toml"))
CLIFWRAP_TOML = Path(os.environ.get("CLIFWRAP_CONFIG", HOME / ".config/clifwrap/config.toml"))
SECRETS = HOME / ".config/secrets.env"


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


def auth_target(cfg: dict, provider: str) -> dict:
    block = (cfg.get("providers") or {}).get(provider) or {}
    return block.get("browser_auth") or block


def path_get(obj, dotted: str):
    cur = obj
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def remaining_for(target: dict, env_key: str, secrets: dict[str, str]) -> tuple[int | None, int | None, str]:
    token = secrets.get(env_key, "")
    prefix = target.get("key_prefix") or ""
    if prefix and not token.startswith(prefix):
        return None, None, "no-key"
    url = target.get("usage_url")
    if not url:
        return None, None, "no-usage-url"
    req = urllib.request.Request(
        url,
        headers={
            target.get("usage_auth_header", "Authorization"): f"{target.get('usage_auth_scheme', 'Bearer')} {token}".strip()
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode())
    except Exception as exc:
        return None, None, type(exc).__name__
    remaining_path = target.get("usage_remaining_path")
    used_path = target.get("usage_used_path")
    limit_path = target.get("usage_limit_path")
    remaining = path_get(payload, remaining_path) if remaining_path else None
    used = path_get(payload, used_path) if used_path else None
    limit = path_get(payload, limit_path) if limit_path else None
    if remaining is None and isinstance(used, int) and isinstance(limit, int):
        remaining = limit - used
    return (
        int(remaining) if remaining is not None else None,
        int(limit) if limit is not None else None,
        "ok",
    )


def cmd_credits(provider: str | None) -> int:
    cfg = load_toml(AUTH_TOML)
    secrets = load_env()
    names = [provider] if provider else list((cfg.get("providers") or {}))
    for name in names:
        target = auth_target(cfg, name)
        print(f"== {name} ==")
        for account in target.get("accounts") or []:
            rem, limit, status = remaining_for(target, account["env"], secrets)
            if status != "ok":
                print(f"  {account['name']}: {status}")
            else:
                print(f"  {account['name']}: {rem} / {limit}")
    return 0


def cmd_probe(login_url: str) -> int:
    from patchright.sync_api import sync_playwright

    profile = Path(tempfile.mkdtemp(prefix="clifwrap-probe-"))
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(profile),
            channel=os.environ.get("PATCHRIGHT_CHANNEL", "chrome"),
            headless=False,
            no_viewport=True,
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(login_url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4000)
        info = {
            "url": page.url,
            "buttons": [],
            "inputs": [],
            "frames": [f.url for f in page.frames],
            "text_head": re.sub(r"\s+", " ", (page.inner_text("body") or ""))[:400],
        }
        locs = page.get_by_role("button")
        for i in range(min(locs.count(), 20)):
            t = (locs.nth(i).inner_text() or "").strip()
            if t:
                info["buttons"].append(t[:80])
        for el in page.locator("input").all()[:20]:
            try:
                info["inputs"].append(
                    {
                        "type": el.get_attribute("type"),
                        "name": el.get_attribute("name"),
                        "id": el.get_attribute("id"),
                        "autocomplete": el.get_attribute("autocomplete"),
                        "visible": el.is_visible(),
                    }
                )
            except Exception:
                pass
        ctx.close()
    print(json.dumps(info, indent=2))
    print(
        "hints: if Sign Up is the default, set view_switch=[\"Log In\"]; "
        "if the identifier is input#username (type=text), the auth engine already tries that; "
        "if a bot-check iframe is present, do not type until it says Success."
    )
    return 0


def _lowest_credit_account(target: dict, secrets: dict[str, str]) -> dict | None:
    best = None
    best_rem = None
    for account in target.get("accounts") or []:
        rem, _limit, status = remaining_for(target, account["env"], secrets)
        if status == "no-key":
            continue
        if rem is None:
            continue
        if best is None or rem < best_rem:
            best, best_rem = account, rem
    return best


def _patch_config_for_forced_first_attempt(text: str, provider: str) -> str:
    """Disable proactive pick + capacity gate so the default account is actually called first."""
    header = f"[providers.{provider}]\n"
    if header not in text:
        raise SystemExit(f"missing {header.strip()} in clifwrap config")
    if f"proactive_pick" not in text.split(header, 1)[1][:400]:
        text = text.replace(header, header + "proactive_pick = false\n", 1)
    else:
        text = re.sub(
            rf"(?m)^(\[providers\.{re.escape(provider)}\][^\[]*?)proactive_pick\s*=\s*\w+",
            rf"\1proactive_pick = false",
            text,
            count=1,
        )
    cap = f"[providers.{provider}.capacity_control]"
    if cap in text:
        text = text.replace(cap, f"[providers.{provider}.capacity_control_DISABLED_FOR_FAILOVER_TEST]")
    return text


def cmd_prove_failover(provider: str) -> int:
    cfg = load_toml(AUTH_TOML)
    target = auth_target(cfg, provider)
    secrets = load_env()
    empty = _lowest_credit_account(target, secrets)
    if not empty:
        print("no account with a usable usage reading")
        return 2
    prove_args = list(target.get("prove_args") or ["--status"])
    backup = CLIFWRAP_TOML.with_suffix(".toml.bak-prove-failover")
    shutil.copy2(CLIFWRAP_TOML, backup)
    previous = subprocess.check_output(["clifwrap", "account", "default", provider], text=True)
    try:
        CLIFWRAP_TOML.write_text(_patch_config_for_forced_first_attempt(CLIFWRAP_TOML.read_text(), provider))
        subprocess.run(["clifwrap", "account", "use", provider, empty["name"]], check=True, capture_output=True)
        env = os.environ.copy()
        env.pop("CLIFWRAP_BYPASS", None)
        proc = subprocess.run(
            [provider, *prove_args],
            env=env,
            text=True,
            capture_output=True,
            timeout=90,
        )
        err = proc.stderr or ""
        out = proc.stdout or ""
        print(err, end="")
        failed = re.search(rf"\[clifwrap\] {re.escape(empty['name'])} failed", err)
        retry = re.search(r"retrying with (\S+)", err)
        ok = proc.returncode == 0 and bool(failed and retry)
        print(
            f"prove: start={empty['name']} failed={bool(failed)} "
            f"retry={retry.group(1) if retry else '-'} exit={proc.returncode} ok={ok}"
        )
        if not ok and out:
            print(out[:400])
        return 0 if ok else 2
    finally:
        shutil.move(str(backup), CLIFWRAP_TOML)
        # restore default named in the saved `account default` line if we can
        m = re.search(r"default account:\s+(\S+)", previous)
        if m:
            subprocess.run(["clifwrap", "account", "use", provider, m.group(1)], check=False, capture_output=True)


def main() -> int:
    p = argparse.ArgumentParser(prog="clifwrap_ops")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("credits", help="Print remaining/limit per account from usage_url")
    c.add_argument("--provider")
    pr = sub.add_parser("probe", help="Dump login-page structure (no secrets)")
    pr.add_argument("--login-url", required=True)
    pf = sub.add_parser("prove-failover", help="Call the lowest-credit account first; expect retry")
    pf.add_argument("--provider", required=True)
    args = p.parse_args()
    if args.cmd == "credits":
        return cmd_credits(args.provider)
    if args.cmd == "probe":
        return cmd_probe(args.login_url)
    return cmd_prove_failover(args.provider)


if __name__ == "__main__":
    raise SystemExit(main())
