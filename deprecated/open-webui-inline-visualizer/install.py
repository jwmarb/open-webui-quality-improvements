#!/usr/bin/env python3
"""Install the Inline Visualizer into an Open WebUI instance.

Creates (or updates in place):
  * the tool    `inline_visualizer`        (tool.py)
  * the skill   `visualize`                (skills/visualize/**, all files)
  * the filter  `inline_visualizer_filter` (filter.py), active and global

The filter is what makes this work for **every model**: Open WebUI applies a
global filter to every chat request, and the filter adds the tool and skill ids
to it. There is no model entry and nothing to attach per model.

    python install.py --base-url http://localhost:8080 --email admin@example.com --password '...'

    # or with a credential you already have (a JWT from the browser, or an API key):
    python install.py --base-url http://localhost:8080 --token 'sk-...'

First run on a fresh instance: add --signup to create the admin account.
An older install may have created an `inline-visualizer` model preset; pass
--remove-preset to delete it.
Only Python's standard library is used.
"""
# Vendored copy (ADR-0001): the credential-resolution / HTTP-client / TLS plumbing
# block below is one of four copies; the canonical one is
# open-webui-subagents/install.py. Port a fix across all four; do not patch one file
# in isolation.

from __future__ import annotations

import argparse
import getpass
import json
import os
import pathlib
import ssl
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
TOOL_FILE = ROOT / "tool.py"
SKILL_DIR = ROOT / "skills" / "visualize"

TOOL_ID = "inline_visualizer"
TOOL_NAME = "Inline Visualizer"
SKILL_ID = "visualize"
SKILL_NAME = "Visualize"
FILTER_ID = "inline_visualizer_filter"
FILTER_NAME = "Inline Visualizer (every model)"
#: Id of the preset older versions of this installer created. Only used by --remove-preset.
LEGACY_PRESET_ID = "inline-visualizer"

TOOL_DESCRIPTION = (
    "Renders interactive HTML/SVG/charts inline in the chat. Calls: show_widget (any HTML/SVG fragment), "
    "show_chart (declarative chart.js / echarts / plotly / vega-lite / mermaid). Pair with the Visualize skill."
)

FILTER_DESCRIPTION = (
    "Adds the Inline Visualizer tool and the Visualize skill to every chat request, so any model can draw "
    "inline visualizations without a per-model attachment."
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
        f"       python install.py ... --ca-bundle /path/to/ca.pem\n"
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
                "\nThat credential cannot install the global filter: it is not an admin.\n"
                "An API key inherits its owner's role. Use the key of an admin user, or run with "
                "--no-filter to install the tool and skill only (attach them per model as an admin)."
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


def skill_files() -> list[dict]:
    files = []
    for path in sorted(SKILL_DIR.rglob("*")):
        if path.is_file() and path.suffix in {".md", ".json", ".txt"}:
            files.append({"path": path.relative_to(SKILL_DIR).as_posix(),
                          "content": path.read_text(encoding="utf-8")})
    if not any(f["path"] == "SKILL.md" for f in files):
        raise SystemExit(f"SKILL.md missing under {SKILL_DIR}")
    return files


# Every signed-in user may read (models/access_grants.py: has_public_read_access_grant). Not
# `anyone`: 0.12.3 strips `anyone` grants from tools and skills (filter_allowed_access_grants
# without an anyone_permission_key), which left both admin-only.
PUBLIC_GRANT = [{"principal_type": "user", "principal_id": "*", "permission": "read"}]


def _grant_key(grant: dict) -> tuple:
    return (grant.get("principal_type"), grant.get("principal_id"), grant.get("permission"))


def _plain_grants(grants) -> list[dict]:
    return [{"principal_type": g.get("principal_type"), "principal_id": g.get("principal_id"),
             "permission": g.get("permission")} for g in grants or []]


def grants_to_send(existing, public: bool) -> list[dict] | None:
    """The `access_grants` field for an /access/update write, or None to leave
    sharing alone.

    The endpoint replaces every grant when the field is sent, so send the
    existing grants plus the public read grant, and only when it is missing.
    A --private run never strips sharing an admin set up.
    """
    if not public:
        return None
    current = _plain_grants(existing)
    if any(_grant_key(g) == _grant_key(PUBLIC_GRANT[0]) for g in current):
        return None
    return current + [dict(PUBLIC_GRANT[0])]


def install_tool(api: Api, public: bool) -> None:
    content = TOOL_FILE.read_text(encoding="utf-8")
    # 0.13.3's tool list hides inactive tools (active_only=True), so a list scan
    # would miss an admin-disabled tool and wrongly take the create path: fetch by id.
    existing = api.get_or_none(f"/api/v1/tools/id/{TOOL_ID}", absent=(401, 404))
    form = {"id": TOOL_ID, "name": TOOL_NAME, "content": content,
            "meta": {"description": TOOL_DESCRIPTION}}
    if existing:
        # Every user's request carries the tool id, so every user needs read access.
        # Sharing merges via /access/update: 0.13.3's /update drops access_grants
        # from the write (0.12.3 has the endpoint too, so one code path serves both).
        api.post(f"/api/v1/tools/id/{TOOL_ID}/update", form)
        grants = grants_to_send(existing.get("access_grants"), public)
        if grants is not None:
            api.post(f"/api/v1/tools/id/{TOOL_ID}/access/update", {"access_grants": grants})
        if existing.get("is_active", True) is False:
            # The toggle route admits the owner, a write grant, or an admin with
            # BYPASS_ADMIN_ACCESS_CONTROL (routers/tools.py:377): a plain admin is
            # refused (403) here while the writes above already succeeded.
            try:
                api.post(f"/api/v1/tools/id/{TOOL_ID}/toggle", {})
                print("  tool   enabled")
            except ApiError:
                print("  tool   not re-enabled (toggle refused)")
        print(f"  tool   updated  {TOOL_ID} ({len(content)} bytes)")
    else:
        if public:
            form["access_grants"] = PUBLIC_GRANT
        api.post("/api/v1/tools/create", form)
        print(f"  tool   created  {TOOL_ID} ({len(content)} bytes)")


def install_skill(api: Api, public: bool) -> None:
    files = skill_files()
    fronts = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    description = ""
    for line in fronts.splitlines():
        if line.lower().startswith("description:"):
            description = line.split(":", 1)[1].strip()
            break
    body = {"id": SKILL_ID, "name": SKILL_NAME, "description": description,
            "data": {"files": files}}
    existing = api.get_or_none(f"/api/v1/skills/id/{SKILL_ID}")
    if existing:
        # File updates are an optimistic-concurrency write: the current version id is required.
        version = existing.get("version_id")
        if not version:
            raise SystemExit(f"skill {SKILL_ID} exists but has no version_id; refusing to overwrite it")
        body["expected_version_id"] = version
        # Sharing merges via /access/update: 0.13.3's /update drops access_grants
        # from the write (0.12.3 has the endpoint too, so one code path serves both).
        api.post(f"/api/v1/skills/id/{SKILL_ID}/update", body)
        grants = grants_to_send(existing.get("access_grants"), public)
        if grants is not None:
            api.post(f"/api/v1/skills/id/{SKILL_ID}/access/update", {"access_grants": grants})
        if existing.get("is_active", True) is False:
            # The toggle route admits the owner, a write grant, or an admin with
            # BYPASS_ADMIN_ACCESS_CONTROL (routers/skills.py:456): a plain admin is
            # refused (403) here while the writes above already succeeded.
            try:
                api.post(f"/api/v1/skills/id/{SKILL_ID}/toggle", {})
                print("  skill  enabled")
            except ApiError:
                print("  skill  not re-enabled (toggle refused)")
        print(f"  skill  updated  {SKILL_ID} ({len(files)} files)")
    else:
        if public:
            body["access_grants"] = PUBLIC_GRANT
        api.post("/api/v1/skills/create", body)
        print(f"  skill  created  {SKILL_ID} ({len(files)} files)")


def install_filter(api: Api) -> None:
    """Create/update the global filter that gives the tool to every model."""
    content = (ROOT / "filter.py").read_text(encoding="utf-8")
    form = {"id": FILTER_ID, "name": FILTER_NAME, "content": content,
            "meta": {"description": FILTER_DESCRIPTION}}
    # The functions endpoint answers 401 (not 404) for an unknown id.
    existing = api.get_or_none(f"/api/v1/functions/id/{FILTER_ID}", absent=(401, 404))
    if existing:
        api.post(f"/api/v1/functions/id/{FILTER_ID}/update", form)
        print(f"  filter updated  {FILTER_ID}")
    else:
        api.post("/api/v1/functions/create", form)
        print(f"  filter created  {FILTER_ID}")

    # Both toggles flip, so read the current state first: the install stays idempotent.
    state = api.get_or_none(f"/api/v1/functions/id/{FILTER_ID}", absent=(401, 404)) or {}
    if state.get("is_active", True) is False:
        api.post(f"/api/v1/functions/id/{FILTER_ID}/toggle", {})
        print("  filter enabled")
    if not state.get("is_global"):
        api.post(f"/api/v1/functions/id/{FILTER_ID}/toggle/global", {})
        print("  filter made global (applies to every model)")


def remove_preset(api: Api) -> None:
    models = api.get("/api/v1/models/all") or []
    if not any(m.get("id") == LEGACY_PRESET_ID for m in models):
        print(f"  preset  absent   {LEGACY_PRESET_ID}")
        return
    api.post("/api/v1/models/model/delete", {"id": LEGACY_PRESET_ID})
    print(f"  preset  deleted  {LEGACY_PRESET_ID}")


def main() -> int:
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
    ap.add_argument("--public", action="store_true", help=argparse.SUPPRESS)  # accepted, now the default
    ap.add_argument("--no-filter", action="store_true",
                    help="install the tool and skill only (attach them to models by hand)")
    ap.add_argument("--remove-preset", action="store_true",
                    help="delete the `inline-visualizer` model preset an older version created")
    args = ap.parse_args()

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

    try:
        ssl_context = build_ssl_context(args.ca_bundle, args.insecure)
    except SystemExit:
        raise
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
        if not args.password:
            args.password = os.environ.get("OPENWEBUI_PASSWORD") or getpass.getpass("Open WebUI password: ")
        session = sign_in(api, args)
        api.token = session.get("token")
        if not api.token:
            raise SystemExit(f"no token in auth response: {str(session)[:300]}")
        print(f"Signed in as {session.get('email') or args.email} on {api.base}")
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

    is_admin = (session or {}).get("role") == "admin"
    if not is_admin:
        print("  warning: this account is not an admin; the global filter can only be installed by an admin.")
    public = not args.private

    install_tool(api, public)
    install_skill(api, public)
    if args.remove_preset:
        remove_preset(api)
    if args.no_filter:
        print("  filter skipped (--no-filter): attach the tool and skill to each model by hand")
    elif not is_admin:
        raise SystemExit("\nThe filter is admin-only. Re-run as an admin, or use --no-filter and attach "
                         "the tool + skill per model in Admin Panel -> Settings -> Models.")
    else:
        install_filter(api)

    print(
        "\nDone. Every model now has the visualizer.\n"
        "  1. Settings -> Interface -> enable \"iframe Sandbox Allow Same Origin\" (prompt buttons, saved state,\n"
        "     live theme sync). Without it everything else still renders.\n"
        "  2. Ask any model for a chart, a diagram or an explainer."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
