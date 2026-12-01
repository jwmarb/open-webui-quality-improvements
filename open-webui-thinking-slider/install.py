#!/usr/bin/env python3
"""Install the Thinking Slider into an Open WebUI 0.12.3 instance.

Creates (or updates in place):
  * the filter  `thinking_slider_filter`  (filter.py), active and global
  * a `thinking` slider control on every registered model whose id matches a
    profile in filter.py (PROFILE_RULES). Open WebUI shows it under the
    "Model controls" knob next to the model picker in the chat input bar.

    python install.py --base-url http://localhost:8080 --email admin@example.com --password '...'

    # or with a credential you already have (a JWT from the browser, or an API key):
    python install.py --base-url http://localhost:8080 --token 'sk-...'

Re-running is safe: each resource prints created / updated / unchanged. Only the
`thinking` control is touched; other controls, params, meta and sharing are kept.
Models without a workspace record and models built on a base model are skipped.

    python install.py ... --dry-run        # show what would change, change nothing
    python install.py ... --filter-only    # skip the per-model sliders
    python install.py ... --uninstall      # remove the filter and every `thinking` control

First run on a fresh instance: add --signup to create the admin account.
Only Python's standard library is used.
"""
# Vendored copy (ADR-0001): the credential-resolution / HTTP-client / TLS plumbing
# block below is one of four copies; the canonical one is
# open-webui-subagents/install.py. Port a fix across all four; do not patch one file
# in isolation.

from __future__ import annotations

import argparse
import ast
import getpass
import json
import os
import pathlib
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent

FILTER_ID = "thinking_slider_filter"
FILTER_NAME = "Thinking Slider"

FILTER_DESCRIPTION = (
    "Translates the Thinking slider (0-100 thinking_level) into the reasoning parameter each "
    "provider honours: reasoning_effort for Claude and gpt-oss, enable_thinking for Qwen/DeepSeek."
)

#: The model-control key this installer owns. Nothing else in model_controls is touched.
CONTROL_KEY = "thinking"
CONTROL_LABEL = "Thinking"
CONTROL_DESCRIPTION = "How much the model reasons before it answers."

#: Environment/.env names, most specific first.
ENV_KEYS = {
    "base_url": ("OPENWEBUI_URL", "OPEN_WEBUI_URL", "OPENWEBUI_BASE_URL", "WEBUI_URL"),
    "token": ("OPENWEBUI_TOKEN", "OPEN_WEBUI_TOKEN", "OPENWEBUI_JWT", "OPEN_WEBUI_JWT", "JWT", "TOKEN", "API_KEY"),
    "email": ("OPENWEBUI_EMAIL", "OPENWEBUI_USER"),
    "password": ("OPENWEBUI_PASSWORD", "PASSWORD"),
    "ca_bundle": ("OPENWEBUI_CA_BUNDLE", "CA_BUNDLE", "SSL_CERT_FILE"),
}


# --------------------------------------------------------------------------- helpers


def load_dotenv(*paths: pathlib.Path) -> dict[str, str]:
    """Minimal .env reader: KEY=VALUE, optional `export`, quotes, `#` comments."""
    values: dict[str, str] = {}
    for path in paths:
        try:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if key and key not in values:
                values[key] = value
    return values


def _first(names: tuple[str, ...], source: dict) -> str | None:
    for key in names:
        value = source.get(key)
        if value:
            return value
    return None


def setting(dotenv: dict[str, str], name: str, default=None):
    """Environment first, then .env, for every accepted alias of `name`."""
    return _first(ENV_KEYS[name], os.environ) or _first(ENV_KEYS[name], dotenv) or default


def choose_credential(
    cli: dict, env: dict, dotenv: dict
) -> tuple[str | None, str | None, str | None, str | None]:
    """Pick one credential, by layer: CLI, then environment, then .env.

    Within a layer a token beats an email+password.
    Returns (mode, value, email, password).
    """

    def pick(layer: dict) -> tuple[str, str | None] | tuple[None, None]:
        if layer.get("token"):
            return "token", layer["token"]
        if layer.get("email") or layer.get("password"):
            return "password", layer.get("email")
        return None, None

    for layer in (cli, env, dotenv):
        mode, value = pick(layer)
        if mode is None:
            continue
        if mode == "token":
            return "token", value, None, None
        email = value or cli.get("email") or env.get("email") or dotenv.get("email")
        password = (cli.get("password") or env.get("password") or dotenv.get("password"))
        return "password", None, email, password

    return None, None, None, None


def certificate_help(base_url: str, exc: ssl.SSLCertVerificationError) -> str:
    return (
        f"\nTLS certificate verification failed for {base_url}.\n"
        "If the instance uses a private CA, pass --ca-bundle /path/to/ca-bundle.pem\n"
        f"Original error: {exc}\n"
    )


class ApiError(Exception):
    def __init__(self, status: int, method: str, path: str, detail: str):
        self.status = status
        self.method = method
        self.path = path
        self.detail = detail
        super().__init__(f"{method} {path} -> {status}: {detail[:300]}")


class Api:
    def __init__(
        self, base_url: str, token: str | None = None, ssl_context: ssl.SSLContext | None = None
    ):
        self.base = base_url.rstrip("/")
        self.token = token
        self.ssl_context = ssl_context

    def call(self, method: str, path: str, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=120, context=self.ssl_context) as resp:
                raw = resp.read().decode().strip()
                if not raw:
                    return None
                try:
                    return json.loads(raw)
                except json.JSONDecodeError:
                    return raw
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            raise ApiError(exc.code, method, path, detail) from None
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise SystemExit(certificate_help(self.base, reason)) from None
            if isinstance(reason, ssl.SSLError):
                raise SystemExit(
                    f"\nTLS handshake with {self.base} failed: {reason}\n"
                    "Check the hostname, the port, and whether the server requires a client certificate."
                ) from None
            raise SystemExit(
                f"\nCould not reach {self.base}: {reason}\n"
                "Check --base-url, DNS, a proxy, and that the instance is running."
            ) from None

    def get(self, path):
        return self.call("GET", path)

    def get_or_none(self, path, absent=(404,)):
        try:
            return self.call("GET", path)
        except ApiError as exc:
            if exc.status in absent:
                return None
            raise

    def post(self, path, body):
        return self.call("POST", path, body)

    def delete(self, path):
        return self.call("DELETE", path)


def identify(api: Api) -> dict:
    """Who is this credential, and is it an admin?"""
    try:
        return api.get("/api/v1/auths/") or {}
    except ApiError as exc:
        if exc.status == 401:
            raise SystemExit(
                "\nThat credential was rejected by Open WebUI.\n"
                "Use an admin JWT (browser: localStorage.token) or an admin API key "
                "(Settings -> Account -> API Keys, `sk-...`)."
            ) from None
        if exc.status != 403:
            raise
    try:
        api.get("/api/v1/users/?page=1")
    except ApiError as exc:
        if exc.status in (401, 403):
            raise SystemExit(
                "\nThat credential is not an admin's. An API key inherits its owner's role;\n"
                "the Thinking Slider filter can only be installed by an admin."
            ) from None
        raise
    return {"role": "admin", "email": "(API key owner)"}


def sign_in(api: Api, args) -> dict:
    try:
        return api.post("/api/v1/auths/signin", {"email": args.email, "password": args.password})
    except ApiError as exc:
        if exc.status not in (400, 401, 403):
            raise
        if not args.signup:
            print(
                "Sign-in failed. If this is a fresh instance, add --signup to create the admin account.",
                file=sys.stderr,
            )
            raise
    return api.post(
        "/api/v1/auths/signup",
        {"name": args.name or "Admin", "email": args.email, "password": args.password},
    )


# --------------------------------------------------------------------------- resources


def replace_imports(content: str) -> str:
    """Open WebUI rewrites these imports before storing source."""
    for old, new in (
        ("from utils", "from open_webui.utils"),
        ("from apps", "from open_webui.apps"),
        ("from main", "from open_webui.main"),
        ("from config", "from open_webui.config"),
    ):
        content = content.replace(old, new)
    return content


def read_source(name: str) -> str:
    path = ROOT / name
    if not path.is_file():
        raise SystemExit(f"\n{path} does not exist. Run the installer from the plugin directory.")
    return path.read_text(encoding="utf-8")


def same_content(stored: str | None, desired: str) -> bool:
    if stored is None:
        return False
    desired = replace_imports(desired)
    return stored == desired


def report(kind: str, state: str, ident: str, extra: str = "") -> None:
    suffix = f" ({extra})" if extra else ""
    print(f"  {kind:<8} {state:<17} {ident}{suffix}")


# --------------------------------------------------------------------------- actions


def upsert_filter(api: Api, source: str) -> str:
    """Create/update the filter function and ensure it is active and global."""
    path = f"/api/v1/functions/id/{FILTER_ID}"
    existing = api.get_or_none(path, absent=(401, 404))
    state = "unchanged"

    if not existing:
        form = {
            "id": FILTER_ID,
            "name": FILTER_NAME,
            "content": source,
            "meta": {"description": FILTER_DESCRIPTION},
        }
        api.post("/api/v1/functions/create", form)
        state = "created"
    else:
        meta = dict(existing.get("meta") or {})
        if not (
            same_content(existing.get("content"), source)
            and existing.get("name") == FILTER_NAME
            and meta.get("description") == FILTER_DESCRIPTION
        ):
            meta["description"] = FILTER_DESCRIPTION
            form = {
                "id": FILTER_ID,
                "name": FILTER_NAME,
                "content": source,
                "meta": meta,
            }
            api.post(f"{path}/update", form)
            state = "updated"

    # Ensure active and global.
    current = api.get_or_none(path, absent=(401, 404)) or {}
    toggled = []
    if current.get("is_active", True) is False:
        api.post(f"{path}/toggle", {})
        toggled.append("enabled")
    if not current.get("is_global"):
        api.post(f"{path}/toggle/global", {})
        toggled.append("made global")
    if toggled and state == "unchanged":
        state = "updated"

    report("filter", state, FILTER_ID, ", ".join(toggled) if toggled else "")
    return state


def load_profiles(source: str) -> tuple[tuple, dict]:
    """PROFILE_RULES and PROFILES from filter.py, read without importing it.

    One source of truth: the slider steps the installer attaches are exactly the
    levels the filter knows how to translate.
    """
    found: dict[str, object] = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in ("PROFILE_RULES", "PROFILES"):
                found[name] = ast.literal_eval(node.value)
    if set(found) != {"PROFILE_RULES", "PROFILES"}:
        raise SystemExit("filter.py must define PROFILE_RULES and PROFILES as plain literals")
    return found["PROFILE_RULES"], found["PROFILES"]  # type: ignore[return-value]


def profile_for(model_id: str, rules: tuple) -> str | None:
    mid = model_id.strip().lower()
    for profile, pattern in rules:
        if re.search(pattern, mid):
            return profile
    return None


def build_control(profile: str, profiles: dict) -> dict:
    """The `thinking` ModelControl for a profile (display=slider, one option per step)."""
    spec = profiles[profile]
    control: dict = {
        "label": CONTROL_LABEL,
        "display": "slider",
        "description": CONTROL_DESCRIPTION,
        "options": {key: {"label": label, "params": {"thinking_level": level}}
                    for key, label, level, _params in spec["steps"]},
    }
    if spec.get("default") is not None:
        control["default"] = spec["default"]
    return control


def _canonical_control(control: dict | None) -> dict | None:
    """Compare controls the way the server stores them (`display: menu` and a None
    default are dropped on save). Option order is kept: it is the slider order."""
    if not isinstance(control, dict):
        return None
    out = {k: v for k, v in control.items() if v is not None}
    if out.get("display") == "menu":
        out.pop("display")
    order = list((out.get("options") or {}).keys())
    return {"order": order, **json.loads(json.dumps(out, sort_keys=True))}


def is_ours(control: dict | None) -> bool:
    """A `thinking` control this installer wrote: every option carries exactly
    `{"thinking_level": <int>}`. Anything else is an admin's own control, left alone."""
    if not isinstance(control, dict):
        return False
    options = control.get("options")
    if not isinstance(options, dict) or not options:
        return False
    for option in options.values():
        params = option.get("params") if isinstance(option, dict) else None
        if not (isinstance(params, dict) and set(params) == {"thinking_level"}
                and isinstance(params["thinking_level"], int) and not isinstance(params["thinking_level"], bool)):
            return False
    return True


def model_form(model: dict, params: dict) -> dict:
    """An update form that changes only params.

    access_grants and is_active are omitted, so the server keeps both. The image
    and voice-avatar fields are omitted too: /model/update restores the stored
    values for any of them the form leaves out, and resending them would re-run
    their validators.
    """
    meta = {k: v for k, v in (model.get("meta") or {}).items()
            if k not in ("profile_image_url", "background_image_url", "voice_avatar", "chat_variables_schema")}
    return {
        "id": model["id"],
        "base_model_id": model.get("base_model_id"),
        "name": model["name"],
        "meta": meta,
        "params": params,
        "commit_message": "Thinking Slider installer",
    }


def served_model_ids(api: Api) -> list[str]:
    """Ids the instance serves right now (its providers' live model lists)."""
    data = api.get("/api/models") or {}
    items = data.get("data", []) if isinstance(data, dict) else data
    return sorted({m["id"] for m in items if isinstance(m, dict) and m.get("id")})


def all_record_ids(api: Api) -> list[str]:
    """Every workspace-record id, served or not (inactive overrides, models whose
    provider is down). Used by uninstall so no slider outlives the filter.

    `/api/v1/models/base` (records without a base model) inlines profile images, so
    it is only called on uninstall, never on the routine install path.
    """
    data = api.get("/api/v1/models/base") or []
    if isinstance(data, dict):
        data = data.get("data") or data.get("items") or []
    return sorted({m["id"] for m in data if isinstance(m, dict) and m.get("id")})


def model_record(api: Api, model_id: str) -> dict | None:
    """The workspace record for one model, or None when it has none.

    Fetched one at a time on purpose: /api/v1/models/all inlines every profile
    image and runs to megabytes on a real instance.
    """
    record = api.get_or_none("/api/v1/models/model?id=" + urllib.parse.quote(model_id, safe=""),
                             absent=(401, 404))
    return record if isinstance(record, dict) and record.get("id") == model_id else None


def save_controls(api: Api, record: dict, controls: dict) -> None:
    params = dict(record.get("params") or {})
    params["model_controls"] = controls
    api.post("/api/v1/models/model/update", model_form(record, params))


class Tally:
    """Per-state counts plus the failures, so one bad model never stops the run."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def add(self, state: str) -> None:
        self.counts[state] = self.counts.get(state, 0) + 1

    @property
    def failed(self) -> int:
        return self.counts.get("failed", 0)


def _writable(record: dict) -> bool:
    # GET /models/model blanks `params` for a caller without write access
    # (BYPASS_ADMIN_ACCESS_CONTROL=false and a record owned by someone else).
    # Writing back from that view would wipe the record's params, so never do it.
    return record.get("write_access") is True


def _apply(api: Api, tally: Tally, record: dict, controls: dict, mid: str, state: str,
           dry_run: bool, extra: str = "") -> None:
    if dry_run:
        tally.add(state)
        report("slider", "would be " + state, mid, extra)
        return
    try:
        save_controls(api, record, controls)
    except ApiError as exc:
        tally.add("failed")
        report("slider", "failed", mid, f"{exc.status}: {exc.detail.strip()[:160]}")
        return
    tally.add(state)
    report("slider", state, mid, extra)


def sync_controls(api: Api, source: str, dry_run: bool) -> Tally:
    """Attach/refresh the `thinking` slider on every served model that matches a
    profile, and remove our slider from served models that no longer match.

    Skipped, and reported: matching models with no workspace record (a slider
    lives on the record), records this credential cannot write, and records
    whose `thinking` control is an admin's own. Records built on a base model
    never get one (they are agents/presets with their own tuning).
    """
    rules, options = load_profiles(source)
    tally = Tally()
    for mid in served_model_ids(api):
        profile = profile_for(mid, rules)
        record = model_record(api, mid)
        if record is None:
            if profile is not None:
                tally.add("skipped")
                report("slider", "skipped", mid, "no workspace record: save it once under Workspace > Models")
            continue
        if record.get("base_model_id"):
            profile = None
        controls = dict((record.get("params") or {}).get("model_controls") or {})
        current = controls.get(CONTROL_KEY)

        if current is not None and not is_ours(current):
            if profile is not None:
                tally.add("skipped")
                report("slider", "skipped", mid, f"has its own `{CONTROL_KEY}` control")
            continue
        if profile is None:
            if current is None:
                continue  # not ours and nothing to clean up
            if not _writable(record):
                tally.add("skipped")
                report("slider", "skipped", mid, "no write access; stale slider left")
                continue
            controls.pop(CONTROL_KEY)
            _apply(api, tally, record, controls, mid, "removed", dry_run)
            continue

        desired = build_control(profile, options)
        if _canonical_control(current) == _canonical_control(desired):
            tally.add("unchanged")
            report("slider", "unchanged", mid, profile)
            continue
        if not _writable(record):
            tally.add("skipped")
            report("slider", "skipped", mid, "no write access: not your record and BYPASS_ADMIN_ACCESS_CONTROL is off?")
            continue
        controls[CONTROL_KEY] = desired
        _apply(api, tally, record, controls, mid, "updated" if current is not None else "added", dry_run, profile)
    return tally


def remove_controls(api: Api, dry_run: bool) -> Tally:
    """Remove our `thinking` control from every record that has one, served or not."""
    tally = Tally()
    for mid in sorted(set(all_record_ids(api)) | set(served_model_ids(api))):
        record = model_record(api, mid)
        if record is None:
            continue
        controls = dict((record.get("params") or {}).get("model_controls") or {})
        if not is_ours(controls.get(CONTROL_KEY)):
            continue
        if not _writable(record):
            tally.add("failed")
            report("slider", "failed", mid, "no write access; remove it in Workspace > Models")
            continue
        controls.pop(CONTROL_KEY)
        _apply(api, tally, record, controls, mid, "removed", dry_run)
    return tally


def uninstall(api: Api, dry_run: bool) -> int:
    """Sliders first, then the filter, and the filter only if every slider is gone:
    a slider left with no filter would send `thinking_level` to the provider raw."""
    tally = remove_controls(api, dry_run)
    path = f"/api/v1/functions/id/{FILTER_ID}"
    if tally.failed:
        report("filter", "kept", FILTER_ID, f"{tally.failed} slider(s) could not be removed")
        return 1
    if api.get_or_none(path, absent=(401, 404)):
        if not dry_run:
            api.delete(f"{path}/delete")
        report("filter", "would be deleted" if dry_run else "deleted", FILTER_ID)
    else:
        report("filter", "absent", FILTER_ID)
    return 0


def filter_state(api: Api, source: str) -> str:
    """What upsert_filter would do, without doing it (for --dry-run)."""
    existing = api.get_or_none(f"/api/v1/functions/id/{FILTER_ID}", absent=(401, 404))
    if not existing:
        return "would be created"
    same = (same_content(existing.get("content"), source) and existing.get("name") == FILTER_NAME
            and (existing.get("meta") or {}).get("description") == FILTER_DESCRIPTION
            and existing.get("is_active", True) is not False and existing.get("is_global"))
    return "unchanged" if same else "would be updated"


# --------------------------------------------------------------------------- main


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--base-url", default=None,
                    help="Open WebUI base URL (default: OPENWEBUI_URL, else http://localhost:8080)")
    ap.add_argument("--ca-bundle", default=None, help="PEM bundle for a private CA (default: OPENWEBUI_CA_BUNDLE)")
    ap.add_argument("--insecure", action="store_true", help="Skip TLS certificate verification")
    ap.add_argument("--email", default=None, help="admin email (not needed with --token)")
    ap.add_argument("--password", default=None, help="admin password (not needed with --token)")
    ap.add_argument("--token", default=None, help="JWT or API key (sk-...)")
    ap.add_argument("--name", default=None, help="name for a newly signed-up admin account")
    ap.add_argument("--signup", action="store_true", help="create the account if sign-in fails (fresh instance)")
    ap.add_argument("--uninstall", action="store_true",
                    help="remove every `thinking` slider this installer added, then the filter")
    ap.add_argument("--filter-only", action="store_true", help="install only the filter, not the sliders")
    ap.add_argument("--dry-run", action="store_true", help="report what would change without changing anything")
    args = ap.parse_args(argv)
    if args.uninstall and args.filter_only:
        ap.error("--uninstall removes the sliders before the filter; it cannot be combined with --filter-only")

    # .env next to this installer, then in the working directory (this folder stays self-contained).
    dotenv = load_dotenv(ROOT / ".env", pathlib.Path.cwd() / ".env")

    base_url = args.base_url or setting(dotenv, "base_url") or "http://localhost:8080"

    ca_bundle = args.ca_bundle or setting(dotenv, "ca_bundle")
    ssl_context = None
    if args.insecure:
        ssl_context = ssl.create_default_context()
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE
    elif ca_bundle:
        if not pathlib.Path(ca_bundle).expanduser().is_file():
            raise SystemExit(f"\nCA bundle {ca_bundle} does not exist.")
        ssl_context = ssl.create_default_context(cafile=str(pathlib.Path(ca_bundle).expanduser()))

    # Choose credential.
    cli = {"token": args.token, "email": args.email, "password": args.password}
    def layer(source: dict) -> dict:
        return {name: _first(ENV_KEYS[name], source) for name in ("token", "email", "password")}

    mode, value, email, password = choose_credential(cli, layer(dict(os.environ)), layer(dotenv))

    if mode == "token":
        token = value
    elif mode == "password":
        if not email:
            raise SystemExit("\nPassword auth needs --email (or OPENWEBUI_EMAIL).")
        if not password:
            if not sys.stdin.isatty():
                raise SystemExit("\nPassword auth needs --password (or OPENWEBUI_PASSWORD) when not run interactively.")
            password = getpass.getpass(f"Password for {email}: ")
        token = None
    else:
        raise SystemExit(
            "\nNo credential. Pass --token, or --email + --password, "
            "or set OPENWEBUI_TOKEN / OPENWEBUI_JWT in the environment / .env."
        )

    if base_url.startswith("http://") and urllib.parse.urlsplit(base_url).hostname not in ("localhost", "127.0.0.1", "::1"):
        print("warning: sending an admin credential over plain HTTP.", file=sys.stderr)
    args.email, args.password = email, password
    api = Api(base_url, token=token, ssl_context=ssl_context)

    # Authenticate, then insist on an admin: functions and other users' models need one.
    if not token:
        token = sign_in(api, args).get("token")
        if not token:
            raise SystemExit("\nSign-in did not return a token.")
        api.token = token
    who = identify(api)
    if who.get("role") != "admin":
        raise SystemExit(f"\n{who.get('email') or 'This account'} is not an admin. "
                         "The Thinking Slider can only be installed by an admin.")

    print(f"Connected to {base_url}")

    source = read_source("filter.py")
    status = 0
    try:
        if args.uninstall:
            status = uninstall(api, args.dry_run)
        else:
            if args.dry_run:
                report("filter", filter_state(api, source), FILTER_ID)
            else:
                # Filter first: a slider that reaches a model before the filter does
                # would send `thinking_level` to the provider untranslated.
                upsert_filter(api, source)
            if not args.filter_only:
                tally = sync_controls(api, source, args.dry_run)
                if not tally.counts:
                    print("  slider   (no served model matches a thinking profile)")
                status = 1 if tally.failed else 0
    except ApiError as exc:
        # Every step is idempotent, so a partial run converges when re-run.
        raise SystemExit(
            f"\nStopped: {exc}\n"
            "What is listed above was applied; nothing else changed. Re-run the same command to finish."
        ) from None

    print("\nDone." if status == 0 else "\nFinished with failures (listed above). Re-run to retry them.")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
