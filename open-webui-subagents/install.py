#!/usr/bin/env python3
"""Install Open WebUI Subagents into an Open WebUI 0.12.3 instance.

Creates (or updates in place):
  * the tool    `subagents`         (tool.py): subagent, subagent_tasks, subagent_report
  * the filter  `subagents_global`  (filter.py), active and global, so every model gets the tool
  * four agent models               (agents/*.md): subagent-healthcheck, subagent-researcher,
                                     subagent-reviewer, subagent-worker
and turns Open WebUI's built-in subagents (`delegate_task`) off, keeping every other
built-in setting as it was.

    python install.py --base-url http://localhost:8080 --email admin@example.com --password '...'

    # or with a credential you already have (a JWT from the browser, or an API key):
    python install.py --base-url http://localhost:8080 --token 'sk-...'

Re-running is safe: each resource prints created / updated / unchanged, and edits an
admin made in the UI to fields this installer does not own (extra tools on an agent,
its profile image, other metadata, sharing) are kept. Edit the agents' prompts in
agents/<name>.md and re-run.

    python install.py ... --uninstall      # remove the tool, the filter and the four agents

First run on a fresh instance: add --signup to create the admin account.
Only Python's standard library is used.
"""
# Vendored copy (ADR-0001): the credential-resolution / HTTP-client / TLS plumbing
# block below is one of four copies; this is the canonical copy
# (open-webui-subagents/install.py). Port a fix across all four; do not patch
# one file in isolation.

from __future__ import annotations

import argparse
import copy
import getpass
import json
import os
import pathlib
import re
import ssl
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
AGENTS_DIR = ROOT / "agents"

TOOL_ID = "subagents"
TOOL_NAME = "Subagents"
FILTER_ID = "subagents_global"
FILTER_NAME = "Subagents (every model)"
MODEL_PREFIX = "subagent-"
AGENT_NAMES = ("healthcheck", "researcher", "reviewer", "worker")
AGENT_TAG = {"name": "subagent"}
DEFAULT_BASE_MODEL = "qwen3.8-27b"

TOOL_DESCRIPTION = (
    "Background, nestable subagents run as workspace-model agents. Calls: subagent (delegate a task, "
    "returns a run id at once), subagent_tasks (status / result / list / message / interrupt / cancel / view), "
    "subagent_report (a running agent's mid-run message to its parent)."
)

FILTER_DESCRIPTION = (
    "Adds the Subagents tool to every chat request, so any model can delegate to the subagent-* agent "
    "models without a per-model attachment."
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
                "\nThat credential is not an admin's. An API key inherits its owner's role:\n"
                "the global filter, the agent models and the built-in subagent setting are admin-only,\n"
                "so use the key (or JWT) of an admin user."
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
        self.tool = prefix + TOOL_ID
        self.filter = prefix + FILTER_ID

    def model(self, name: str) -> str:
        return f"{self.prefix}{MODEL_PREFIX}{name}"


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
            f"or point --source-dir at the directory that holds tool.py and filter.py."
        )
    return path.read_text(encoding="utf-8")


def _grant_key(grant: dict) -> tuple:
    return (grant.get("principal_type"), grant.get("principal_id"), grant.get("permission"))


def _plain_grants(grants) -> list[dict]:
    return [{"principal_type": g.get("principal_type"), "principal_id": g.get("principal_id"),
             "permission": g.get("permission")} for g in grants or []]


def grants_to_send(existing, public: bool) -> list[dict] | None:
    """The `access_grants` field for an access/update, or None to leave sharing alone.

    The /access/update endpoint replaces every grant when it is sent, so send the
    existing grants plus the public read grant, and only when the public grant is
    missing. A --private run never strips sharing an admin set up.
    """
    if not public:
        return None
    current = _plain_grants(existing)
    if any(_grant_key(g) == _grant_key(PUBLIC_GRANT) for g in current):
        return None
    return current + [dict(PUBLIC_GRANT)]


def report(kind: str, state: str, ident: str, extra: str = "") -> None:
    print(f"  {kind:<8}{state:<10}{ident}{(' ' + extra) if extra else ''}")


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

    meta = dict(existing.get("meta") or {})
    # The 0.13.3 tool update endpoint excludes access_grants from its write, so
    # sharing is a separate access/update call (that route exists in 0.12.3 too).
    content_same = (existing.get("content") == replace_imports(content)
                    and existing.get("name") == TOOL_NAME
                    and meta.get("description") == TOOL_DESCRIPTION)
    # Every user's request carries the tool id, so every user needs read access.
    grants = grants_to_send(existing.get("access_grants"), public)
    # 0.12.3 has no is_active key; a missing key means the tool is active.
    inactive = existing.get("is_active", True) is False

    if content_same and grants is None and not inactive:
        report("tool", "unchanged", ids.tool)
        return "unchanged"

    notes = []
    if not content_same:
        api.post(f"/api/v1/tools/id/{ids.tool}/update",
                 {"id": ids.tool, "name": TOOL_NAME, "content": content,
                  "meta": dict(meta, description=TOOL_DESCRIPTION)})
    if grants is not None:
        api.post(f"/api/v1/tools/id/{ids.tool}/access/update", {"access_grants": grants})
    if inactive:
        try:
            api.post(f"/api/v1/tools/id/{ids.tool}/toggle", {})
            notes.append("enabled")
        except ApiError as exc:
            # The toggle route (0.13.3 routers/tools.py:377) needs ownership or a write
            # grant, or an admin with BYPASS_ADMIN_ACCESS_CONTROL; the /update and
            # /access/update above accept a plain admin, so the content and the grants are
            # already written. Report the refused re-enable instead of killing the run.
            notes.append(f"not re-enabled (toggle refused, HTTP {exc.status})")
    report("tool", "updated", ids.tool, f"({', '.join(notes)})" if notes else "")
    return "updated"


def upsert_filter(api: Api, ids: Ids, content: str) -> str:
    """Create/update the global filter that gives the tool to every model."""
    path = f"/api/v1/functions/id/{ids.filter}"
    # The functions endpoint answers 401 (not 404) for an unknown id.
    existing = api.get_or_none(path, absent=(401, 404))
    state = "unchanged"
    if not existing:
        api.post("/api/v1/functions/create", {"id": ids.filter, "name": FILTER_NAME, "content": content,
                                              "meta": {"description": FILTER_DESCRIPTION}})
        state = "created"
    else:
        meta = dict(existing.get("meta") or {})
        if not (existing.get("content") == replace_imports(content) and existing.get("name") == FILTER_NAME
                and meta.get("description") == FILTER_DESCRIPTION):
            meta["description"] = FILTER_DESCRIPTION
            api.post(f"{path}/update", {"id": ids.filter, "name": FILTER_NAME, "content": content, "meta": meta})
            state = "updated"

    # Both toggles flip, so read the current state first: the install stays idempotent.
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
    report("filter", state, ids.filter, f"({', '.join(toggled)})" if toggled else "")
    return state


# Open WebUI 0.12.3's built-in tool categories (utils/tools.py `is_builtin_tool_enabled`),
# plus `tools` (the `create_tool` category added in 0.13.3). A model's meta.builtinTools
# maps each to a bool; an absent key means ON, so an agent that should not use one has to
# say so. Measured: a "read-only" researcher created a stray note via write_note.
# `subagents` is the replaced built-in delegate_task; it stays off for every agent.
BUILTIN_CATEGORIES = ("automations", "calendar", "channels", "chats", "code_interpreter", "files",
                      "image_generation", "knowledge", "memory", "notes", "notifications", "skills",
                      "subagents", "tasks", "time", "tools", "user_input", "web_search")


def builtin_tools_map(enabled: list[str]) -> dict:
    return {category: category in enabled and category != "subagents" for category in BUILTIN_CATEGORIES}


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """`---` delimited `key: value` lines; `[a, b]` or `a, b` become lists."""
    if not text.startswith("---"):
        return {}, text.strip()
    lines = text.splitlines()
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise ValueError("frontmatter has no closing ---") from None
    front: dict = {}
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        front[key.strip()] = value.strip()
    return front, "\n".join(lines[end + 1:]).strip()


def _as_list(value) -> list[str]:
    if not value:
        return []
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return [item.strip().strip("\"'") for item in value.split(",") if item.strip().strip("\"'")]


def load_agents(agents_dir: pathlib.Path = None) -> list[dict]:
    """Read agents/<name>.md for every starter agent."""
    agents_dir = agents_dir or AGENTS_DIR
    agents = []
    for name in AGENT_NAMES:
        path = agents_dir / f"{name}.md"
        if not path.is_file():
            raise SystemExit(f"agent prompt missing: {path}")
        front, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        if front.get("name", name) != name:
            raise SystemExit(f"{path}: frontmatter name {front.get('name')!r} does not match the file name")
        if not body:
            raise SystemExit(f"{path}: empty system prompt")
        builtin = _as_list(front.get("builtin_tools"))
        unknown = [b for b in builtin if b not in BUILTIN_CATEGORIES]
        if unknown:
            raise SystemExit(f"{path}: unknown builtin_tools {unknown}; known: {', '.join(BUILTIN_CATEGORIES)}")
        agents.append({"name": name, "description": front.get("description", ""), "system": body,
                       "callable_by": _as_list(front.get("callable_by")),
                       "fallback_models": _as_list(front.get("fallback_models")),
                       "builtin_tools": builtin})
    return agents


def build_agent_models(agents: list[dict], ids: Ids, base_model: str, fallback_models: list[str],
                       public: bool) -> list[dict]:
    """The create payloads for the agent models (docs/CONTRACT.md)."""
    models = []
    for agent in agents:
        fallbacks = list(agent["fallback_models"])
        fallbacks += [m for m in fallback_models if m not in fallbacks]
        models.append({
            "id": ids.model(agent["name"]),
            "base_model_id": base_model,
            "name": f"Subagent: {agent['name']}",
            "meta": {
                "description": agent["description"],
                "toolIds": [ids.tool],
                "skillIds": [],
                "filterIds": [],
                "subagent": {"enabled": True, "callable_by": agent["callable_by"],
                             "fallback_models": fallbacks},
                "builtinTools": builtin_tools_map(agent.get("builtin_tools", [])),
                "tags": [dict(AGENT_TAG)],
            },
            "params": {"system": agent["system"], "function_calling": "native"},
            "access_grants": [dict(PUBLIC_GRANT)] if public else [],
            "is_active": True,
        })
    return models


def merge_agent_model(desired: dict, existing: dict, explicit_base: bool) -> dict:
    """The update payload: installer-owned fields from `desired`, the rest kept.

    Owned: name, description, the system prompt, function calling, builtinTools, the
    `subagent` marker's enabled/callable_by, and our tool id and tag being
    present. Kept: everything else in meta/params (profile image, capabilities,
    knowledge...), extra tool/skill/filter ids and tags, an admin's base model
    unless --base-model was passed, fallbacks unless the installer names some,
    sharing, and is_active.
    """
    meta = copy.deepcopy(existing.get("meta") or {})
    want = desired["meta"]
    meta["description"] = want["description"]
    for key in ("toolIds", "skillIds", "filterIds"):
        current = list(meta.get(key) or [])
        meta[key] = current + [i for i in want[key] if i not in current]
    tags = list(meta.get("tags") or [])
    if not any(isinstance(t, dict) and t.get("name") == AGENT_TAG["name"] for t in tags):
        tags.append(dict(AGENT_TAG))
    meta["tags"] = tags
    marker = dict(meta.get("subagent") or {}) if isinstance(meta.get("subagent"), dict) else {}
    marker["enabled"] = True
    marker["callable_by"] = want["subagent"]["callable_by"]
    if want["subagent"]["fallback_models"] or "fallback_models" not in marker:
        marker["fallback_models"] = want["subagent"]["fallback_models"]
    meta["subagent"] = marker
    meta["builtinTools"] = want["builtinTools"]  # installer-owned: declared in agents/<name>.md

    params = copy.deepcopy(existing.get("params") or {})
    params.update(desired["params"])

    base = desired["base_model_id"] if explicit_base or not existing.get("base_model_id") \
        else existing["base_model_id"]
    form = {"id": desired["id"], "base_model_id": base, "name": desired["name"], "meta": meta, "params": params}
    return form


def upsert_agent_model(api: Api, desired: dict, existing: dict | None, public: bool, explicit_base: bool) -> str:
    if existing is None:
        api.post("/api/v1/models/create", desired)
        report("model", "created", desired["id"])
        return "created"
    form = merge_agent_model(desired, existing, explicit_base)
    # The 0.13.3 model update endpoint excludes access_grants from its write, so
    # sharing is a separate access/update call (that route exists in 0.12.3 too).
    grants = grants_to_send(existing.get("access_grants"), public)
    content_same = (form["name"] == existing.get("name")
                    and form["base_model_id"] == existing.get("base_model_id")
                    and form["meta"] == (existing.get("meta") or {})
                    and form["params"] == (existing.get("params") or {}))
    if content_same and grants is None:
        report("model", "unchanged", desired["id"])
        return "unchanged"
    notes = []
    if not content_same:
        api.post("/api/v1/models/model/update", form)
    if grants is not None:
        api.post("/api/v1/models/model/access/update", {"id": desired["id"], "access_grants": grants})
        notes.append("shared")
    report("model", "updated", desired["id"], f"({', '.join(notes)})" if notes else "")
    return "updated"


def check_base_model(api: Api, base_model: str) -> bool:
    """Warn (but carry on) when the base model is not served right now."""
    try:
        listing = api.get("/api/models") or {}
    except ApiError as exc:
        print(f"  warning: could not list models to check --base-model ({exc.status}); continuing.")
        return False
    served = {m.get("id") for m in (listing.get("data") if isinstance(listing, dict) else listing) or []}
    if base_model not in served:
        print(f"  warning: base model {base_model!r} is not among the models this instance serves now;\n"
              f"           the agents are installed anyway. Pass --base-model to pick another.")
        return False
    return True


def set_builtin_subagents(api: Api, enabled: bool) -> str:
    """Flip only ENABLE_SUBAGENTS, posting the rest of the config back as it was."""
    config = api.get("/api/v1/configs/subagents") or {}
    if config.get("ENABLE_SUBAGENTS") is enabled:
        report("builtin", "unchanged", f"ENABLE_SUBAGENTS={str(enabled).lower()}")
        return "unchanged"
    config = dict(config)
    config["ENABLE_SUBAGENTS"] = enabled
    api.post("/api/v1/configs/subagents", config)
    report("builtin", "updated", f"ENABLE_SUBAGENTS={str(enabled).lower()}")
    return "updated"


def all_models(api: Api) -> dict[str, dict]:
    return {m.get("id"): m for m in api.get("/api/v1/models/all") or []}


def uninstall(api: Api, ids: Ids, agents: bool = True, extension: bool = True) -> dict[str, str]:
    """Delete what the installer owns; anything already gone is reported as absent."""
    states = {}
    if agents:
        models = all_models(api)
        for name in AGENT_NAMES:
            model_id = ids.model(name)
            if model_id in models:
                api.post("/api/v1/models/model/delete", {"id": model_id})
                states[model_id] = "deleted"
            else:
                states[model_id] = "absent"
            report("model", states[model_id], model_id)
    if extension:
        if api.get_or_none(f"/api/v1/functions/id/{ids.filter}", absent=(401, 404)):
            api.delete(f"/api/v1/functions/id/{ids.filter}/delete")
            states[ids.filter] = "deleted"
        else:
            states[ids.filter] = "absent"
        report("filter", states[ids.filter], ids.filter)
        if api.get_or_none(f"/api/v1/tools/id/{ids.tool}", absent=(401, 404)):
            api.delete(f"/api/v1/tools/id/{ids.tool}/delete")
            states[ids.tool] = "deleted"
        else:
            states[ids.tool] = "absent"
        report("tool", states[ids.tool], ids.tool)
    return states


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
    ap.add_argument("--base-model", default=None,
                    help=f"model the agents run on (default {DEFAULT_BASE_MODEL}). Passing it also re-points "
                         "existing agents; without it, a base model an admin changed in the UI is kept")
    ap.add_argument("--fallback-model", action="append", default=[], metavar="MODEL",
                    help="model to retry on when an agent's model fails; repeat for a chain. "
                         "Appended to every agent's fallback list")
    ap.add_argument("--keep-builtin", action="store_true",
                    help="leave Open WebUI's built-in subagents (delegate_task) as they are")
    ap.add_argument("--uninstall", action="store_true",
                    help="delete the agent models, the filter and the tool (the built-in stays off)")
    scope = ap.add_mutually_exclusive_group()
    scope.add_argument("--agents-only", action="store_true",
                       help="install (or uninstall) only the agent models, not the tool and filter")
    scope.add_argument("--no-agents", action="store_true",
                       help="install (or uninstall) only the tool and filter, not the agent models")
    ap.add_argument("--source-dir", default=None,
                    help="directory holding tool.py and filter.py (default: beside this script)")
    ap.add_argument("--id-prefix", default="",
                    help="prefix every resource id, to test the INSTALLER side by side (lowercase, digits, `_`). "
                         "The tool itself expects the unprefixed ids, so a prefixed install cannot run agents")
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

    if (session or {}).get("role") != "admin":
        raise SystemExit("\nThis account is not an admin. The global filter, the agent models and the built-in "
                         "subagent setting are admin-only; re-run with an admin credential.")
    return api


def main(argv=None) -> int:
    ap, args = parse_args(argv)
    ids = Ids(args.id_prefix)
    source_dir = pathlib.Path(args.source_dir).expanduser().resolve() if args.source_dir else ROOT
    agents = not args.no_agents
    extension = not args.agents_only

    # Fail on a missing file before touching the server.
    if not args.uninstall:
        tool_source = read_source(source_dir, "tool.py") if extension else None
        filter_source = read_source(source_dir, "filter.py") if extension else None
        agent_specs = load_agents() if agents else []

    api = authenticate(ap, args)
    public = not args.private

    if args.uninstall:
        print("Uninstalling:")
        uninstall(api, ids, agents=agents, extension=extension)
        print(
            "\nDone. Open WebUI's built-in subagents were left as they are (the installer cannot know\n"
            "whether they were on before). To turn them back on: Admin Panel -> Settings -> Subagents,\n"
            "or POST the object from GET /api/v1/configs/subagents back with \"ENABLE_SUBAGENTS\": true."
        )
        return 0

    print("Installing:")
    if extension:
        upsert_tool(api, ids, tool_source, public)
        upsert_filter(api, ids, filter_source)
    if agents:
        base_model = args.base_model or DEFAULT_BASE_MODEL
        check_base_model(api, base_model)
        existing = all_models(api)
        for desired in build_agent_models(agent_specs, ids, base_model, args.fallback_model, public):
            upsert_agent_model(api, desired, existing.get(desired["id"]), public,
                               explicit_base=args.base_model is not None)
    if args.keep_builtin:
        report("builtin", "kept", "(--keep-builtin)")
    else:
        set_builtin_subagents(api, False)

    print(
        "\nDone. Every model can now delegate with the `subagent` tool to: "
        + ", ".join(ids.model(n) for n in AGENT_NAMES) + ".\n"
        "  Edit an agent's prompt in agents/<name>.md and re-run, or edit the model in Workspace -> Models\n"
        "  (extra tools you attach there are kept on re-install).\n"
        "  Live run panels need Settings -> Interface -> \"iframe Sandbox Allow Same Origin\"."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
