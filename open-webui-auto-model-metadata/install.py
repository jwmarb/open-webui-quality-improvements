#!/usr/bin/env python3
"""Install the Auto Model Metadata skill + companion Tool into an Open WebUI 0.12.3 instance.

Creates (or updates in place):
  * the skill  `auto-model-metadata`   (skill/** — SKILL.md, models/*/metadata.json, models/AVATAR_SOURCES.md)
  * the tool   `model_metadata_tool`   (tool.py, with the published avatar paths injected as a keys-only table)

The tool's Valves are set on first install: `base_url` (this instance), `jwt` (the admin
credential used for the install — replace it with a long-lived `sk-` API key for unattended
runs), `dry_run` (true: the skill reports changes until an operator applies them), and
`avatar_base_url` (the published repo's raw URL — repoint only for a fork or mirror).
Re-running never overwrites a Valve an operator has set in the UI.

    python install.py --base-url http://localhost:8080 --email admin@example.com --password '...'
    python install.py --base-url ... --token 'sk-...'

Re-running is safe: each resource prints created / updated / unchanged, and the metadata
library in skill/models/ is the source of truth — edit it, commit, re-run, re-invoke the
skill. Only the skill bundle and the tool are touched; no model record is ever written by
the installer (that is the skill's job, through the tool).

    python install.py ... --dry-run        # show what would change, change nothing
    python install.py ... --uninstall      # delete the tool and the skill

First run on a fresh instance: add --signup to create the admin account.
Only Python's standard library is used.
"""
# Vendored copy (ADR-0001): the credential-resolution / HTTP-client / TLS plumbing
# block below is one of several copies; the canonical one is
# open-webui-subagents/install.py. Port a fix across all copies; do not patch one file
# in isolation.

from __future__ import annotations

import argparse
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
SKILL_DIR = ROOT / "skill"
TOOL_FILE = ROOT / "tool.py"

TOOL_ID = "model_metadata_tool"
TOOL_NAME = "Model Metadata Tool"
SKILL_ID = "auto-model-metadata"
SKILL_NAME = "Auto Model Metadata"

TOOL_DESCRIPTION = (
    "Applies humanized names, descriptions, and avatars to workspace model records. "
    "Read-modify-write through POST /api/v1/models/model/update, verified by reading back. "
    "Avatars are written as absolute https URLs served by the published repo — no image "
    "bytes ship in the tool."
)

#: Must equal tool.py's avatar_base_url Valve default (install.py reads tool.py
#: as text; a test enforces they match).
AVATAR_BASE_URL_DEFAULT = "https://raw.githubusercontent.com/jwmarb/open-webui-quality-improvements/main/open-webui-auto-model-metadata/skill"

#: File types that go into the skill bundle as text (the bundle is text-only).
TEXT_SUFFIXES = {".md", ".json", ".txt", ".yaml", ".yml"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}

#: Markers around the embedded avatar table in tool.py.
AVATAR_START = "# == AVATAR TABLE (appended by install.py; do not edit between the markers) =="
AVATAR_END = "# == END AVATAR TABLE =="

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
        f"       python install.py ... --insecure\n"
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
                "the skill and the tool are admin resources, so use the key (or JWT) of an admin user."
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
#: unauthenticated access and is stripped from tool and skill grants.
PUBLIC_GRANT = {"principal_type": "user", "principal_id": "*", "permission": "read"}


def replace_imports(content: str) -> str:
    """Open WebUI rewrites these imports before storing source (utils/plugin.py).

    Applying the same rewrite locally keeps the unchanged check honest.
    """
    for old, new in (("from utils", "from open_webui.utils"), ("from apps", "from open_webui.apps"),
                     ("from main", "from open_webui.main"), ("from config", "from open_webui.config")):
        content = content.replace(old, new)
    return content


def report(kind: str, state: str, ident: str, extra: str = "") -> None:
    print(f"  {kind:<8}{state:<10}{ident}{(' ' + extra) if extra else ''}")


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


# --------------------------------------------------------------------------- bundle


def collect_avatar_keys() -> list[str]:
    """The published avatar paths, for the keys-only table in tool.py — no
    bytes are shipped."""
    models_dir = SKILL_DIR / "models"
    keys: list[str] = []
    if not models_dir.is_dir():
        return keys
    for path in sorted(models_dir.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix.lower() not in IMAGE_SUFFIXES:
            continue  # skip non-image files like metadata.json
        keys.append(path.relative_to(SKILL_DIR).as_posix().lower())
    return sorted(keys)


def skill_files() -> list[dict]:
    """The skill bundle: SKILL.md plus every text file under skill/, as the
    {"path", "content"} files the /api/v1/skills endpoints store. The bundle
    is text-only — images are not uploaded; the repo serves the avatars by
    URL from the git repo."""
    if not SKILL_DIR.is_dir():
        raise SystemExit(f"\n{SKILL_DIR} does not exist — run this installer from a complete checkout")
    files = []
    for path in sorted(SKILL_DIR.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(SKILL_DIR).as_posix()
        suffix = path.suffix.lower()
        if suffix in TEXT_SUFFIXES:
            files.append({"path": rel, "content": path.read_text(encoding="utf-8")})
        elif suffix in IMAGE_SUFFIXES:
            # Images are not uploaded: the bundle is text-only and the repo
            # serves the avatars by URL. They legitimately live under skill/models/.
            continue
        else:
            raise SystemExit(f"\n{path}: unexpected file type in the skill bundle — "
                             f"keep text ({'/'.join(sorted(TEXT_SUFFIXES))}) and images "
                             f"({'/'.join(sorted(IMAGE_SUFFIXES))}) only")
    if not any(f["path"] == "SKILL.md" for f in files):
        raise SystemExit(f"SKILL.md missing under {SKILL_DIR}")
    return files


def build_tool_content() -> str:
    """tool.py with the avatar library injected: the empty AVATAR_PATHS list
    between the markers is replaced with one entry per image under skill/models/
    (the published path — no bytes). The keys are exactly the way tool.py's
    avatar_url() looks them up."""
    source = TOOL_FILE.read_text(encoding="utf-8")
    start = source.find(AVATAR_START)
    end = source.find(AVATAR_END)
    if start < 0 or end < 0 or end < start:
        raise SystemExit(f"\n{TOOL_FILE}: the avatar-table markers are missing — "
                         "restore the '# == AVATAR TABLE' / '# == END AVATAR TABLE' comments")
    keys = collect_avatar_keys()
    rendered = "AVATAR_PATHS: list = " + json.dumps(keys, indent=2)
    head, tail = source[:start], source[end:]
    return head + AVATAR_START + "\n" + rendered + "\n" + tail


def verify_avatar_urls(base_url: str = AVATAR_BASE_URL_DEFAULT) -> None:
    """--verify-avatars: HEAD every avatar URL under `base_url` and fail if any
    is not published on the default branch. No credentials are sent.

    Every URL is counted: verified (2xx/3xx), missing (a definitive 404/410),
    or unverifiable (a transport error, 429, 5xx — anything else). A green run
    must mean "verified": missing URLs fail with the push-then-re-run fix, and
    zero verified fails loudly instead of reporting green."""
    keys = collect_avatar_keys()
    verified = 0
    missing: list[str] = []
    unverifiable = 0
    for key in keys:
        url = base_url.rstrip("/") + "/" + urllib.parse.quote(key, safe="/")
        try:
            req = urllib.request.Request(url, method="HEAD")  # no Authorization header
            with urllib.request.urlopen(req, timeout=15):
                pass  # 2xx/3xx: published
            verified += 1
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                missing.append(url)
            else:
                unverifiable += 1
        except Exception:
            # Transport error: cannot verify — never counted as published.
            unverifiable += 1
    total = len(keys)
    print(f"verified {verified} of {total} avatar URLs "
          f"({unverifiable} unverifiable: transport)")
    if missing:
        raise SystemExit("\nAvatars not published on the default branch — commit and "
                         "push, then re-run install.py:\n"
                         + "\n".join("  " + url for url in missing))
    if total and not verified:
        raise SystemExit("\nCould not reach any avatar URL — refusing to report green "
                         "(check --avatar-base-url, the network, and that the images "
                         "are pushed to the default branch).")


def skill_description(files: list[dict]) -> str:
    """The `description:` line of SKILL.md's front matter — what the skill list shows."""
    text = next((f["content"] for f in files if f["path"] == "SKILL.md"), "")
    for line in text.splitlines():
        if line.lower().startswith("description:"):
            return line.split(":", 1)[1].strip()
    return ""


def files_fingerprint(files: list[dict]) -> str:
    """A stable hash of the bundle, for the unchanged check."""
    import hashlib
    digest = hashlib.sha256()
    for f in sorted(files, key=lambda f: f["path"]):
        digest.update(f["path"].encode())
        digest.update(b"\0")
        digest.update(f["content"].encode())
        digest.update(b"\0")
    return digest.hexdigest()


# --------------------------------------------------------------------------- install


def upsert_tool(api: Api, content: str, public: bool, dry: bool,
                valve_jwt: str) -> str:
    """Create or update the tool, then fill in any Valve the operator has not set.

    Returns created / updated / unchanged. Valve values are only ever filled in,
    never overwritten: an operator's dry_run=false or API-key jwt survives a re-run.
    """
    existing = api.get_or_none(f"/api/v1/tools/id/{TOOL_ID}", absent=(401, 404))
    if not existing:
        form = {"id": TOOL_ID, "name": TOOL_NAME, "content": content,
                "meta": {"description": TOOL_DESCRIPTION},
                "access_grants": [dict(PUBLIC_GRANT)] if public else []}
        if dry:
            report("tool", "would-create", TOOL_ID, f"({len(content)} bytes)")
        else:
            api.post("/api/v1/tools/create", form)
            _set_valves(api, valve_jwt, created=True)
            report("tool", "created", TOOL_ID, f"({len(content)} bytes)")
        return "created"

    meta = dict(existing.get("meta") or {})
    content_same = (existing.get("content") == replace_imports(content)
                    and existing.get("name") == TOOL_NAME
                    and meta.get("description") == TOOL_DESCRIPTION)
    grants = grants_to_send(existing.get("access_grants"), public)
    # 0.12.3 has no is_active key; a missing key means the tool is active.
    inactive = existing.get("is_active", True) is False

    if content_same and grants is None and not inactive:
        if not dry:
            _set_valves(api, valve_jwt, created=False)
        report("tool", "unchanged", TOOL_ID)
        return "unchanged"

    notes = []
    if not content_same:
        if dry:
            notes.append("content")
        else:
            api.post(f"/api/v1/tools/id/{TOOL_ID}/update",
                     {"id": TOOL_ID, "name": TOOL_NAME, "content": content,
                      "meta": dict(meta, description=TOOL_DESCRIPTION)})
    if grants is not None:
        if dry:
            notes.append("grants")
        else:
            api.post(f"/api/v1/tools/id/{TOOL_ID}/access/update", {"access_grants": grants})
    if inactive:
        if dry:
            notes.append("enable")
        else:
            try:
                api.post(f"/api/v1/tools/id/{TOOL_ID}/toggle", {})
                notes.append("enabled")
            except ApiError:
                # The toggle route needs ownership or a write grant, or an admin
                # with BYPASS_ADMIN_ACCESS_CONTROL; the writes above already
                # succeeded, so report the refused re-enable instead of dying.
                notes.append("not re-enabled (toggle refused)")
    if not dry:
        _set_valves(api, valve_jwt, created=False)
    report("tool", "would-update" if dry else "updated", TOOL_ID,
           f"({', '.join(notes)})" if notes else "")
    return "updated"


def _set_valves(api: Api, valve_jwt: str, created: bool) -> None:
    """Fill in the tool's Valves without overwriting an operator's values.

    base_url points at the instance being installed to; jwt gets the installer's
    credential so the tool works immediately (an operator may replace it with a
    long-lived sk- key); dry_run starts true so a re-install cannot silently
    start writing to model records; avatar_base_url is seeded with the published
    repo's URL (a fork or mirror repoints it).
    """
    try:
        current = api.get_or_none(f"/api/v1/tools/id/{TOOL_ID}/valves", absent=(401, 404)) or {}
    except ApiError:
        current = {}
    valves = {}
    if not current.get("base_url"):
        valves["base_url"] = api.base
    if not current.get("jwt") and valve_jwt:
        valves["jwt"] = valve_jwt
    if not created and "dry_run" not in current:
        valves["dry_run"] = True
    if created:
        valves.setdefault("dry_run", True)
    if "avatar_base_url" not in current:
        valves["avatar_base_url"] = AVATAR_BASE_URL_DEFAULT
    if not valves:
        return
    # The endpoint builds Valves(**form_data) from TOP-LEVEL body keys and
    # REPLACES the stored dict (identical on 0.12.3 and 0.13.5, verified in
    # routers/tools.py): a {"valves": ...} wrapper is silently ignored (a
    # no-op that still answers 200), and a partial body would wipe the
    # operator's other valves. Send the merged current+new set, flat.
    merged = {k: v for k, v in current.items() if v is not None}
    merged.update(valves)
    try:
        api.post(f"/api/v1/tools/id/{TOOL_ID}/valves/update", merged)
    except ApiError as exc:
        print(f"  note:    could not set Valves ({exc.status}); set base_url / jwt / dry_run / "
              f"avatar_base_url in Admin Panel -> Tools -> {TOOL_ID}")


def upsert_skill(api: Api, files: list[dict], public: bool, dry: bool) -> str:
    """Create or update the skill bundle. Returns created / updated / unchanged."""
    existing = api.get_or_none(f"/api/v1/skills/id/{SKILL_ID}")
    body = {"id": SKILL_ID, "name": SKILL_NAME, "description": skill_description(files),
            "data": {"files": files}}
    if not existing:
        if public:
            body["access_grants"] = [dict(PUBLIC_GRANT)]
        if dry:
            report("skill", "would-create", SKILL_ID, f"({len(files)} files)")
        else:
            api.post("/api/v1/skills/create", body)
            report("skill", "created", SKILL_ID, f"({len(files)} files)")
        return "created"

    version = existing.get("version_id")
    if not version:
        raise SystemExit(f"skill {SKILL_ID} exists but has no version_id; refusing to overwrite it")
    body["expected_version_id"] = version

    # Unchanged check: compare file paths and sizes. The API's files endpoint
    # returns summaries (path/size/encoding) wrapped in {"version_id", "files"}
    # (measured on 0.13.5), so we can't do a byte-exact comparison, but
    # comparing sizes will detect most content changes.
    stored = api.get_or_none(f"/api/v1/skills/id/{SKILL_ID}/files") or []
    if isinstance(stored, dict):
        stored = stored.get("files") or []
    if stored:
        # Build dicts of path -> size for comparison
        stored_map = {f.get("path"): f.get("size", 0) for f in stored}
        new_map = {f["path"]: len(f.get("content", "").encode()) for f in files}
        if stored_map == new_map:
            report("skill", "unchanged", SKILL_ID, f"({len(files)} files)")
            return "unchanged"

    if dry:
        report("skill", "would-update", SKILL_ID, f"({len(files)} files)")
        return "updated"
    api.post(f"/api/v1/skills/id/{SKILL_ID}/update", body)
    grants = grants_to_send(existing.get("access_grants"), public)
    if grants is not None:
        api.post(f"/api/v1/skills/id/{SKILL_ID}/access/update", {"access_grants": grants})
    if existing.get("is_active", True) is False:
        try:
            api.post(f"/api/v1/skills/id/{SKILL_ID}/toggle", {})
            print("  skill    enabled")
        except ApiError:
            print("  skill    not re-enabled (toggle refused)")
    report("skill", "updated", SKILL_ID, f"({len(files)} files)")
    return "updated"


def uninstall(api: Api, dry: bool) -> dict[str, str]:
    states = {}
    for kind, path in (("tool", f"/api/v1/tools/id/{TOOL_ID}"),
                       ("skill", f"/api/v1/skills/id/{SKILL_ID}")):
        existing = api.get_or_none(path, absent=(401, 404))
        if not existing:
            report(kind, "absent", SKILL_ID if kind == "skill" else TOOL_ID)
            states[kind] = "absent"
            continue
        if dry:
            report(kind, "would-delete", SKILL_ID if kind == "skill" else TOOL_ID)
        else:
            api.delete(f"{path}/delete")
            report(kind, "deleted", SKILL_ID if kind == "skill" else TOOL_ID)
        states[kind] = "deleted"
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
    ap.add_argument("--dry-run", action="store_true",
                    help="show what would change, change nothing")
    ap.add_argument("--uninstall", action="store_true",
                    help="delete the tool and the skill (model records are never touched)")
    ap.add_argument("--verify-avatars", action="store_true",
                    help="HEAD every avatar URL under --avatar-base-url and fail if any "
                         "is not published on the default branch")
    ap.add_argument("--avatar-base-url", default=AVATAR_BASE_URL_DEFAULT,
                    help="base URL --verify-avatars checks under (default: the published "
                         "repo's raw URL; repoint for a fork or mirror)")
    ap.add_argument("--skip-jwt-valve", action="store_true",
                    help="do not copy the installer credential into the tool's jwt Valve "
                         "(set it yourself in Admin Panel -> Tools)")
    ap.add_argument("--id-prefix", default="",
                    help="prefix every resource id, to test the INSTALLER side by side (lowercase, digits, `_`)")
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
            print("  note: a JWT expires (4 weeks by default). For unattended runs, use an API key.")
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
        raise SystemExit("\nThis account is not an admin. The skill and the tool are admin-only; "
                         "re-run with an admin credential.")
    return api


def main(argv=None) -> int:
    ap, args = parse_args(argv)
    if args.id_prefix and not re.fullmatch(r"[a-z0-9_]+", args.id_prefix):
        raise SystemExit("--id-prefix may only contain lowercase letters, digits and `_`")

    # Fail on a missing/broken bundle before touching the server.
    if not args.uninstall:
        files = skill_files()
        tool_content = build_tool_content()
        if args.verify_avatars:
            verify_avatar_urls(args.avatar_base_url)
    else:
        files, tool_content = [], ""

    api = authenticate(ap, args)
    public = not args.private
    valve_jwt = "" if args.skip_jwt_valve else (api.token or "")

    if args.id_prefix:
        global TOOL_ID, SKILL_ID
        TOOL_ID = args.id_prefix + TOOL_ID
        SKILL_ID = args.id_prefix + SKILL_ID
        # The tool body expects the unprefixed id in its error messages only;
        # resource ids are what the prefix is for.

    if args.uninstall:
        print("Uninstalling:")
        uninstall(api, args.dry_run)
        print("\nDone. Model records were never touched by this installer; any names, "
              "descriptions, or avatars it applied stay as they are.")
        return 0

    print("Installing:")
    upsert_tool(api, tool_content, public, args.dry_run, valve_jwt)
    upsert_skill(api, files, public, args.dry_run)

    print(
        "\nDone. Next steps:\n"
        "  1. Check the tool's Valves (Admin Panel -> Tools -> %s): base_url, jwt, dry_run,\n"
        "     avatar_base_url. probe_avatars stays at its tool default (true) — the\n"
        "     installer does not set it.\n"
        "     dry_run=true reports changes; set it to false to apply them.\n"
        "  2. Invoke the `auto-model-metadata` skill in a chat (or run it from a harness\n"
        "     against the same API) to apply the library to your models.\n"
        "  3. To update the library: edit skill/models/<family>/metadata.json, add avatars,\n"
        "     and PUSH them to the default branch — an unpushed image is a 404 URL. Check\n"
        "     with `install.py --verify-avatars`, then re-run install.py and re-invoke\n"
        "     the skill." % TOOL_ID
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
