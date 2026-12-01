#!/usr/bin/env python3
"""Install the Open WebUI Blackhole plugins into an Open WebUI 0.12.3 instance.

Creates (or updates in place):
  * the tool    `blackhole_recall`  (tool.py), readable by every user
  * the filter  `blackhole_filter`  (filter.py), active and global
  * the action  `blackhole_action`  (action.py), active and global
  * the event   `blackhole_event`   (event.py), active (its global state is left alone)

The core package (`open_webui_blackhole/`) is embedded into every uploaded
plugin (see bootstrap.py), so a stock Open WebUI image works as is: no custom
Docker build and no `pip install`. Pass --no-bundle to upload the plain plugin
files instead, for an instance that has the package pip-installed.

    python install.py --base-url http://localhost:8080 --email admin@example.com --password '...'

    # or with a credential you already have (a JWT from the browser, or an API key):
    python install.py --base-url http://localhost:8080 --token 'sk-...'

Re-running is safe: each resource prints created / updated / unchanged, and
edits an admin made in the UI to fields this installer does not own (extra
metadata, sharing) are kept.

    python install.py ... --uninstall      # remove the three functions and the tool

First run on a fresh instance: add --signup to create the admin account.
Only Python's standard library is used.
"""
# Vendored copy (ADR-0001): the credential-resolution / HTTP-client / TLS plumbing
# block below is one of four copies; the canonical one is
# open-webui-subagents/install.py. Port a fix across all four; do not patch one file
# in isolation.

from __future__ import annotations

import argparse
import base64
import hashlib
import getpass
import json
import os
import pathlib
import re
import ssl
import sys
import urllib.error
import urllib.request
import zlib

ROOT = pathlib.Path(__file__).resolve().parent

FILTER_ID = "blackhole_filter"
FILTER_NAME = "Blackhole"
ACTION_ID = "blackhole_action"
ACTION_NAME = "Blackhole Actions"
EVENT_ID = "blackhole_event"
EVENT_NAME = "Blackhole Events"
TOOL_ID = "blackhole_recall"
TOOL_NAME = "Blackhole Recall"

FILTER_DESCRIPTION = (
    "Deterministic conversation compaction and session-aware observational memory for Open WebUI."
)
ACTION_DESCRIPTION = (
    "Four per-message buttons for Blackhole — queue compaction, view memory, export it as markdown, "
    "and inspect the effective configuration."
)
EVENT_DESCRIPTION = (
    "Blackhole housekeeping — bootstraps the ledger tables at startup, cleans up when a chat, a "
    "user's chats, or a user is deleted, and sweeps ledger rows for chats the host no longer has."
)
TOOL_DESCRIPTION = (
    "Hybrid text/regex search over the current chat history with #N drill-down, touched-file "
    "aggregation, and ledger memory-id lookup."
)


#: Environment/.env names, most specific first. The short aliases exist because
#: that is what people actually write in a .env.
ENV_KEYS = {
    "base_url": ("OPENWEBUI_URL", "OPENWEBUI_BASE_URL", "WEBUI_URL"),
    "token": ("OPENWEBUI_TOKEN", "OPENWEBUI_JWT", "JWT", "TOKEN", "API_KEY"),
    "email": ("OPENWEBUI_EMAIL", "OPENWEBUI_USER"),
    "password": ("OPENWEBUI_PASSWORD", "PASSWORD"),
    "ca_bundle": ("OPENWEBUI_CA_BUNDLE", "CA_BUNDLE", "SSL_CERT_FILE"),
}


def load_dotenv(*paths: pathlib.Path) -> dict[str, str]:
    """Minimal .env reader: KEY=VALUE, optional `export`, quotes, `#` comments.

    Real environment variables always win; this only fills the gaps. No
    dependency, no interpolation, no surprise evaluation.
    """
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


def _first(names, source) -> str | None:
    for key in names:
        value = source.get(key)
        if value:
            return value
    return None


def setting(dotenv: dict[str, str], name: str, default=None):
    """Environment first, then .env, for every accepted alias of `name`."""
    return _first(ENV_KEYS[name], os.environ) or _first(ENV_KEYS[name], dotenv) or default


def choose_credential(cli: dict, env: dict, dotenv: dict) -> tuple[str | None, str | None, str | None, str | None]:
    """Pick one credential, by layer: CLI, then environment, then .env.

    Within a layer a token beats an email+password, but an explicit `--password`
    on the command line must not be overridden by a token sitting in .env — that
    surprise is exactly what a stale .env produces.
    """
    def pick(layer):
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


def build_ssl_context(ca_bundle: str | None = None, insecure: bool = False) -> ssl.SSLContext:
    context = ssl.create_default_context()
    if insecure:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    if ca_bundle:
        path = pathlib.Path(ca_bundle).expanduser()
        if not path.is_file():
            raise SystemExit(f"\n--ca-bundle: {path} does not exist or is not a file")
        context.load_verify_locations(cafile=str(path))
    return context


def certificate_help(base_url: str, error: Exception) -> str:
    host = base_url.split("//", 1)[-1].split("/", 1)[0]
    detail = getattr(error, "verify_message", None) or str(error)
    return (
        f"\nTLS certificate verification failed for {host}:\n  {detail}\n\n"
        "Python trusts its own CA store, which may be narrower than your browser's. In order of preference:\n"
        f"  1. Trust the instance's CA or a complete system bundle:\n"
        "       python install.py ... --ca-bundle /path/to/ca.pem\n"
        f"     (a full system bundle usually lives at /etc/ssl/certs/ca-certificates.crt)\n"
        "  2. Fix the chain if the server sends no intermediate: check with\n"
        f"       openssl s_client -connect {host}:443 -servername {host} </dev/null 2>/dev/null \\\n"
        "         | openssl x509 -noout -subject -issuer -dates\n"
        "  3. Last resort, skip verification for this run:\n"
        "       python install.py ... --insecure\n"
        f"     (only if you trust the network path to {host}; the credential is sent either way)"
    )


class ApiError(Exception):
    def __init__(self, status: int, method: str, path: str, body: str):
        super().__init__(f"{method} {path} -> {status}\n{body[:600]}")
        self.status = status
        self.body = body


class Api:
    def __init__(self, base_url: str, token: str | None = None, ssl_context: ssl.SSLContext | None = None):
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
        """GET that treats the given statuses as "not installed yet"."""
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
    """Who is this credential, and is it an admin?

    `/auths/` only accepts a *human* session, so a JWT answers directly while an
    API key is refused there by design. For a key, an admin-only endpoint is the
    proof: if it answers, the credential is an admin's.
    """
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
        # A valid API key: not a human session, so ask an admin-only route instead.
    try:
        api.get("/api/v1/users/?page=1")
    except ApiError as exc:
        if exc.status in (401, 403):
            raise SystemExit(
                "\nThat credential is not an admin's. An API key inherits its owner's role;\n"
                "the Blackhole functions can only be installed by an admin, so use the key (or JWT)\n"
                "of an admin user."
            ) from None
        raise
    return {"role": "admin", "email": "(API key owner)"}


def sign_in(api: Api, args) -> dict:
    try:
        return api.post("/api/v1/auths/signin", {"email": args.email, "password": args.password})
    except ApiError as exc:
        # Only bad credentials justify trying signup; a 429 or 500 must not.
        if exc.status not in (400, 401, 403):
            raise
        if not args.signup:
            print("Sign-in failed. If this is a fresh instance, add --signup to create the admin account.",
                  file=sys.stderr)
            raise
    return api.post(
        "/api/v1/auths/signup",
        {"name": args.name or "Admin", "email": args.email, "password": args.password},
    )


# --------------------------------------------------------------------------- resources

#: "Every signed-in user may read". In 0.12.3 that is the `user`/`*` wildcard
#: (models/access_grants.py:has_public_read_access_grant); `anyone`/`*` means
#: unauthenticated access and is stripped from tool and model grants.
PUBLIC_GRANT = {"principal_type": "user", "principal_id": "*", "permission": "read"}


class Ids:
    """Resource ids, optionally prefixed (for a side-by-side test install)."""

    def __init__(self, prefix: str = ""):
        if prefix and not re.fullmatch(r"[a-z0-9_]+", prefix):
            raise SystemExit("--id-prefix may only contain lowercase letters, digits and `_`")
        self.prefix = prefix
        self.filter = prefix + FILTER_ID
        self.action = prefix + ACTION_ID
        self.event = prefix + EVENT_ID
        self.tool = prefix + TOOL_ID


def replace_imports(content: str) -> str:
    """Open WebUI rewrites these imports before storing source (utils/plugin.py).

    Applying the same rewrite locally keeps the unchanged check honest.
    """
    for old, new in (("from utils", "from open_webui.utils"), ("from apps", "from open_webui.apps"),
                     ("from main", "from open_webui.main"), ("from config", "from open_webui.config")):
        content = content.replace(old, new)
    return content


def read_source(source_dir: pathlib.Path, name: str) -> str:
    path = source_dir / name
    if not path.is_file():
        raise SystemExit(
            f"\n{path} does not exist. The installer uploads it as-is; run it from a complete checkout\n"
            f"or point --source-dir at the directory that holds filter.py, tool.py, action.py and event.py."
        )
    return path.read_text(encoding="utf-8")


CORE_DIR = ROOT / "open_webui_blackhole" / "open_webui_blackhole"
BOOTSTRAP = ROOT / "bootstrap.py"
FUTURE_IMPORT = "from __future__ import annotations\n"


def core_sources(core_dir: pathlib.Path = CORE_DIR) -> dict[str, str]:
    """Module name -> source for every .py file of the core package (packages as `<pkg>.__init__`)."""
    if not (core_dir / "__init__.py").is_file():
        raise SystemExit(f"\n{core_dir} is not the core package (no __init__.py); run from a complete checkout.")
    out = {}
    for path in sorted(core_dir.rglob("*.py")):
        rel = path.relative_to(core_dir.parent).with_suffix("")
        out[".".join(rel.parts)] = path.read_text(encoding="utf-8")
    return out


def core_version(sources: dict[str, str]) -> tuple[int, ...]:
    """`__version__` of the core as an int tuple, so a newer bundle is never replaced by an older one."""
    match = re.search(r'^__version__\s*=\s*["\']([0-9.]+)', sources.get("open_webui_blackhole.__init__", ""), re.M)
    if not match:
        raise SystemExit("core package has no __version__ = \"X.Y.Z\" in __init__.py")
    return tuple(int(p) for p in match.group(1).split(".") if p)


def build_bundle(core_dir: pathlib.Path = CORE_DIR, bootstrap: pathlib.Path = BOOTSTRAP) -> str:
    """The code block spliced into each plugin: the compressed core plus the import hook."""
    sources = core_sources(core_dir)
    hook = bootstrap.read_text(encoding="utf-8")
    payload = json.dumps(sources, sort_keys=True, ensure_ascii=False).encode("utf-8")
    # The digest covers the hook too: a hook-only change must also replace the live package.
    digest = hashlib.sha256(payload + b"\0" + hook.encode("utf-8")).hexdigest()[:16]
    blob = base64.b85encode(zlib.compress(payload, 9)).decode("ascii")
    # b85 never contains quotes, backslashes or spaces, so the blob is a safe one-line literal
    # and Open WebUI's import rewriting (`from utils` -> ...) can never touch it.
    return (f"_BLACKHOLE_BUNDLE_DIGEST = {digest!r}\n_BLACKHOLE_BUNDLE_VERSION = {core_version(sources)!r}\n"
            f"_BLACKHOLE_BUNDLE = \"{blob}\"\n" + hook)


_BLOB_LINE = re.compile(r'^_BLACKHOLE_BUNDLE = "[^"\n]*"$', re.M)


def same_content(stored: str | None, desired: str) -> bool:
    """Stored plugin equals what we would upload.

    The compressed blob is ignored: zlib output can differ between machines (zlib-ng), while
    the digest line (over the uncompressed sources and the hook) already pins what it holds.
    """
    if stored is None:
        return False
    desired = replace_imports(desired)
    return stored == desired or _BLOB_LINE.sub("", stored) == _BLOB_LINE.sub("", desired)


def bundle_plugin(source: str, bundle: str, name: str = "plugin") -> str:
    """Insert the bundle right after the plugin's `from __future__` import (it must stay first)."""
    if FUTURE_IMPORT not in source:
        raise SystemExit(f"{name} has no `from __future__ import annotations` line to anchor the core bundle")
    head, tail = source.split(FUTURE_IMPORT, 1)
    return f"{head}{FUTURE_IMPORT}\n{bundle}\n{tail}"


def _grant_key(grant: dict) -> tuple:
    return (grant.get("principal_type"), grant.get("principal_id"), grant.get("permission"))


def _plain_grants(grants) -> list[dict]:
    return [{"principal_type": g.get("principal_type"), "principal_id": g.get("principal_id"),
             "permission": g.get("permission")} for g in grants or []]


def grants_to_send(existing, public: bool) -> list[dict] | None:
    """The grants to POST to `/access/update`, or None to leave sharing alone.

    `/access/update` replaces every grant, so the installer sends the existing
    grants plus the public read grant, and only when that grant is missing.
    A --private run never strips sharing an admin set up.
    """
    if not public:
        return None
    current = _plain_grants(existing)
    if any(_grant_key(g) == _grant_key(PUBLIC_GRANT) for g in current):
        return None
    return current + [dict(PUBLIC_GRANT)]


def report(kind: str, state: str, ident: str, extra: str = "") -> None:
    print(f"  {kind:<8} {state:<10}{ident}{(' ' + extra) if extra else ''}")


def upsert_tool(api: Api, ids: Ids, content: str, public: bool) -> str:
    """Create or update the tool. Returns created / updated / unchanged."""
    existing = api.get_or_none(f"/api/v1/tools/id/{ids.tool}", absent=(401, 404))
    if not existing:
        form = {"id": ids.tool, "name": TOOL_NAME, "content": content,
                "meta": {"description": TOOL_DESCRIPTION},
                "access_grants": [dict(PUBLIC_GRANT)] if public else []}
        api.post("/api/v1/tools/create", form)
        report("tool", "created", ids.tool, f"({len(content)} bytes)")
        return "created"

    # Every user's request carries the tool id, so every user needs read access.
    meta = dict(existing.get("meta") or {})
    content_same = (same_content(existing.get("content"), content)
                    and existing.get("name") == TOOL_NAME
                    and meta.get("description") == TOOL_DESCRIPTION)
    grants = grants_to_send(existing.get("access_grants"), public)
    # 0.12.3 tools have no `is_active` key: missing means active.
    inactive = existing.get("is_active", True) is False
    if content_same and grants is None and not inactive:
        report("tool", "unchanged", ids.tool)
        return "unchanged"
    # 0.13.3's /update no longer writes access_grants (routers/tools.py:634), so
    # sharing moves to /access/update, which 0.12.3 has too. Each write, only
    # when needed, in this order.
    done = []
    if not content_same:
        meta["description"] = TOOL_DESCRIPTION
        api.post(f"/api/v1/tools/id/{ids.tool}/update",
                 {"id": ids.tool, "name": TOOL_NAME, "content": content, "meta": meta})
    if grants is not None:
        api.post(f"/api/v1/tools/id/{ids.tool}/access/update", {"access_grants": grants})
        done.append("shared")
    if inactive:
        # The toggle route admits the owner, a write grant, or an admin with
        # BYPASS_ADMIN_ACCESS_CONTROL (routers/tools.py:377): a plain admin is
        # refused (403) here while the /update and /access/update posts above
        # already succeeded. Report the refusal instead of aborting a
        # half-applied install.
        try:
            api.post(f"/api/v1/tools/id/{ids.tool}/toggle", {})
            done.append("enabled")
        except ApiError:
            done.append("not re-enabled (toggle refused)")
    if not content_same:
        done.insert(0, f"{len(content)} bytes")
    report("tool", "updated", ids.tool, f"({', '.join(done)})" if done else "")
    return "updated"


def upsert_function(api: Api, source: str, func_id: str, name: str, description: str,
                    make_global: bool) -> str:
    """Create/update one function (filter, action or event) and reconcile its toggles.

    0.12.3 functions have no access grants: `FunctionForm` ignores the field and
    `FunctionModel` does not carry it, so none is sent. Tools do have grants.

    `make_global` is False for the event function: it only needs to be active,
    and an admin's global toggle (in either direction) is left untouched.
    Returns created / updated / unchanged.
    """
    path = f"/api/v1/functions/id/{func_id}"
    # The functions endpoint answers 401 (not 404) for an unknown id.
    existing = api.get_or_none(path, absent=(401, 404))
    state = "unchanged"
    if not existing:
        form = {"id": func_id, "name": name, "content": source,
                "meta": {"description": description}}
        api.post("/api/v1/functions/create", form)
        state = "created"
    else:
        meta = dict(existing.get("meta") or {})
        if not (same_content(existing.get("content"), source) and existing.get("name") == name
                and meta.get("description") == description):
            meta["description"] = description
            form = {"id": func_id, "name": name, "content": source, "meta": meta}
            api.post(f"{path}/update", form)
            state = "updated"

    # Both toggles flip, so read the current state first: the install stays idempotent.
    current = api.get_or_none(path, absent=(401, 404)) or {}
    toggled = []
    if current.get("is_active", True) is False:
        api.post(f"{path}/toggle", {})
        toggled.append("enabled")
    if make_global and not current.get("is_global"):
        api.post(f"{path}/toggle/global", {})
        toggled.append("made global")
    if toggled and state == "unchanged":
        state = "updated"
    report("function", state, func_id, f"({', '.join(toggled)})" if toggled else "")
    return state


def uninstall(api: Api, ids: Ids, functions: bool, tool: bool) -> None:
    """Delete what the installer owns; anything already gone is reported as absent."""
    if functions:
        for kind, func_id in (("filter", ids.filter), ("action", ids.action), ("event", ids.event)):
            path = f"/api/v1/functions/id/{func_id}"
            if api.get_or_none(path, absent=(401, 404)):
                api.delete(f"{path}/delete")
                report(kind, "deleted", func_id)
            else:
                report(kind, "absent", func_id)
    if tool:
        path = f"/api/v1/tools/id/{ids.tool}"
        if api.get_or_none(path, absent=(401, 404)):
            api.delete(f"{path}/delete")
            report("tool", "deleted", ids.tool)
        else:
            report("tool", "absent", ids.tool)


# --------------------------------------------------------------------------- main

def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default=None,
                    help="or set OPENWEBUI_URL (env or .env). Default http://localhost:8080")
    ap.add_argument("--ca-bundle", default=None,
                    help="PEM bundle to trust in addition to Python's CA store, e.g. /etc/ssl/certs/ca-certificates.crt "
                         "or your instance's CA. Also OPENWEBUI_CA_BUNDLE / SSL_CERT_FILE")
    ap.add_argument("--insecure", action="store_true",
                    help="skip TLS verification (self-signed instance on a trusted network; last resort)")
    ap.add_argument("--email", default=None, help="admin email (not needed with --token)")
    ap.add_argument("--password", default=None,
                    help="or set OPENWEBUI_PASSWORD / you will be prompted (not needed with --token)")
    ap.add_argument("--token", default=None,
                    help="admin JWT or API key (`sk-...`); or set OPENWEBUI_TOKEN. Skips sign-in entirely.")
    ap.add_argument("--print-api-key", action="store_true",
                    help="after signing in with a password, create/rotate the admin API key and print it, "
                         "so later runs can use --token instead of a password")
    ap.add_argument("--name", default=None, help="name for a newly signed-up admin account")
    ap.add_argument("--signup", action="store_true", help="create the account if sign-in fails (fresh instance)")
    ap.add_argument("--private", action="store_true",
                    help="do not grant read access to every user (single-user instances only)")
    scope = ap.add_mutually_exclusive_group()
    scope.add_argument("--functions-only", action="store_true",
                       help="install (or uninstall) only the filter, action and event functions, not the tool")
    scope.add_argument("--tool-only", action="store_true",
                       help="install (or uninstall) only the blackhole_recall tool, not the functions")
    ap.add_argument("--source-dir", default=None,
                    help="directory holding filter.py, tool.py, action.py and event.py (default: beside this script)")
    ap.add_argument("--id-prefix", default="",
                    help="prefix every resource id, to test the INSTALLER side by side (lowercase, digits, `_`). "
                         "Note: the core package's database tables are not prefixed, so a prefixed install "
                         "still shares Blackhole's ledger data; and every user gets a second set of "
                         "buttons and a second filter switch in each chat")
    ap.add_argument("--no-bundle", action="store_true",
                    help="upload the plugin files without the embedded core package (only for an instance "
                         "that has `open_webui_blackhole` pip-installed in its backend)")
    ap.add_argument("--export-dir", default=None,
                    help="write the bundled plugin files to this directory for pasting in the Admin Panel, "
                         "and exit without contacting any server")
    ap.add_argument("--uninstall", action="store_true",
                    help="delete the three functions and the tool (the core package and its tables stay)")
    return ap, ap.parse_args(argv)


def authenticate(ap, args) -> Api:
    # CLI > environment > .env (a .env in the working directory or beside this script).
    dotenv = load_dotenv(pathlib.Path.cwd() / ".env", ROOT / ".env")
    args.base_url = args.base_url or setting(dotenv, "base_url") or "http://localhost:8080"
    args.ca_bundle = args.ca_bundle or setting(dotenv, "ca_bundle")
    cli = {"token": args.token, "email": args.email, "password": args.password}
    env = {name: _first(ENV_KEYS[name], os.environ) for name in ("token", "email", "password")}
    # .env holds the aliases (JWT=, TOKEN=...), so normalise it to the same keys.
    file_layer = {name: _first(ENV_KEYS[name], dotenv) for name in ("token", "email", "password")}
    mode, token, email, password = choose_credential(cli, env, file_layer)
    if mode is None:
        ap.error("pass --token (JWT or API key), or --email (and --password). "
                 "Both, and the URL, may come from .env: OPENWEBUI_TOKEN / JWT, OPENWEBUI_URL, OPENWEBUI_EMAIL.")
    args.token, args.email, args.password = token, email, password

    ssl_context = build_ssl_context(args.ca_bundle, args.insecure)
    if args.insecure:
        print("  warning: TLS verification is OFF for this run (--insecure).")
    if args.base_url.startswith("http://") and "localhost" not in args.base_url and "127.0.0.1" not in args.base_url:
        print("  warning: sending an admin credential over plain HTTP.")

    api = Api(args.base_url, ssl_context=ssl_context)
    if args.token:
        api.token = args.token.strip()
        kind = "API key" if api.token.startswith("sk-") else "JWT"
        session = identify(api)
        print(f"Authenticated with {'an API key' if kind == 'API key' else 'a JWT'} "
              f"as {session.get('email') or '?'} on {api.base}")
        if kind == "JWT":
            print("  note: a JWT expires (4 weeks by default). For CI, pass an API key instead.")
    else:
        if not args.email:
            ap.error("--password needs --email (or OPENWEBUI_EMAIL)")
        if not args.password:
            args.password = os.environ.get("OPENWEBUI_PASSWORD") or getpass.getpass("Open WebUI password: ")
        session = sign_in(api, args)
        api.token = session.get("token")
        if not api.token:
            raise SystemExit(f"no token in auth response: {str(session)[:300]}")
        print(f"Signed in as {session.get('email') or args.email} on {api.base}")
    if (session or {}).get("role") != "admin":
        raise SystemExit("\nThis account is not an admin. The Blackhole functions can only be installed by an "
                         "admin; re-run with an admin credential.")

    if args.print_api_key:
        try:
            key = (api.post("/api/v1/auths/api_key", {}) or {}).get("api_key")
        except ApiError as exc:
            key = None
            if exc.status == 403:
                print("  API keys are disabled on this instance (ENABLE_API_KEYS=true), "
                      "so keep using --email/--password or a JWT.")
            else:
                print(f"  could not create an API key ({exc.status}); continuing.")
        if key:
            print(f"  API key for later runs: {key}")
            print(f"  use it with: --token {key}   (or OPENWEBUI_TOKEN)")

    return api


def main(argv=None) -> int:
    ap, args = parse_args(argv)
    ids = Ids(args.id_prefix)
    source_dir = pathlib.Path(args.source_dir).expanduser().resolve() if args.source_dir else ROOT
    functions = not args.tool_only
    tool = not args.functions_only

    # Fail on a missing file before touching the server.
    if not args.uninstall:
        filter_source = read_source(source_dir, "filter.py") if functions else None
        action_source = read_source(source_dir, "action.py") if functions else None
        event_source = read_source(source_dir, "event.py") if functions else None
        tool_source = read_source(source_dir, "tool.py") if tool else None
        if not args.no_bundle:
            bundle = build_bundle()
            filter_source, action_source, event_source, tool_source = (
                bundle_plugin(src, bundle, name) if src is not None else None
                for src, name in ((filter_source, "filter.py"), (action_source, "action.py"),
                                  (event_source, "event.py"), (tool_source, "tool.py")))

    if args.export_dir and args.uninstall:
        ap.error("--export-dir writes files for pasting; it cannot be combined with --uninstall")
    if args.export_dir:
        out_dir = pathlib.Path(args.export_dir).expanduser()
        out_dir.mkdir(parents=True, exist_ok=True)
        for name, src in (("filter.py", filter_source), ("action.py", action_source),
                          ("event.py", event_source), ("tool.py", tool_source)):
            if src is not None:
                (out_dir / name).write_text(src, encoding="utf-8")
                report("file", "written", str(out_dir / name), f"({len(src)} bytes)")
        print("\nPaste each file into the Admin Panel as described in INSTALL.md 2b."
              + ("\n  --no-bundle: these files do NOT carry the core; they need it pip-installed (INSTALL.md 1)."
                 if args.no_bundle else ""))
        return 0

    api = authenticate(ap, args)
    public = not args.private

    if args.uninstall:
        print("Uninstalling:")
        uninstall(api, ids, functions=functions, tool=tool)
        print(
            "\nDone. The Blackhole plugins are removed from this instance.\n"
            "  The blackhole_* database tables are not touched: drop them when you are sure no\n"
            "  instance will use them (see INSTALL.md). The embedded core is gone once the server\n"
            "  restarts; a pip-installed copy, if you made one, stays until `pip uninstall`."
        )
        return 0

    print("Installing:")
    if functions:
        upsert_function(api, filter_source, ids.filter, FILTER_NAME, FILTER_DESCRIPTION,
                        make_global=True)
        upsert_function(api, action_source, ids.action, ACTION_NAME, ACTION_DESCRIPTION,
                        make_global=True)
        upsert_function(api, event_source, ids.event, EVENT_NAME, EVENT_DESCRIPTION,
                        make_global=False)
    if tool:
        upsert_tool(api, ids, tool_source, public)

    print(
        "\nDone. Blackhole is installed on this instance.\n"
        + ("  1. The core package is embedded in the plugins: nothing to install in the backend.\n"
           if not args.no_bundle else
           "  1. --no-bundle: the core package must be pip-installed in the backend's Python;\n"
           "     without it every plugin logs `core not available` and does nothing.\n") +
        
        "  2. The filter is global and always on (no per-chat switch): every chat of every model\n"
        "     is compacted and observed. Switch parts off with its compaction_enabled /\n"
        "     memory_enabled valves.\n"
        "  3. Give every model blackhole_recall by adding it to a global tool-injecting filter's\n"
        "     tool_ids valve (e.g. subagents_global), or attach it per model / per chat.\n"
        "  4. Keep Open WebUI's built-in context compaction off (off by default in 0.12.3) so that\n"
        "     only one compactor runs."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
