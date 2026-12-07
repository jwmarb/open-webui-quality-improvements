"""
title: Model Metadata Tool
author: open-webui-auto-model-metadata
version: 1.1.0
required_open_webui_version: 0.12.3
description: Applies humanized names, descriptions, and avatars to workspace model records. The admin JWT lives in a Valve; every write is a read-modify-write through POST /api/v1/models/model/update that changes only name, meta.description, and meta.profile_image_url, and is verified by reading the record back (0.12.3 silently rejects invalid avatars with an HTTP 200). Avatars are written as absolute https URLs served by the published repo — no image bytes ship in the tool.
"""

# Companion Tool for the auto-model-metadata skill. Layout of this file:
#   1. constants + pure helpers (no open_webui import; unit-tested offline)
#   2. Tools: the surface the model calls (list / get / update)
#
# Only the Python standard library plus pydantic (for the Valves form, which
# Open WebUI itself provides) are imported — nothing to pip install on the
# server. Every Open WebUI internal used here was measured on 0.12.3.
#
# Precondition: the instance needs ENABLE_PROFILE_IMAGE_URL_FORWARDING=true —
# when false, the picker's profile-image request returns the default image
# silently for http(s) profile_image_url values, so avatars look unset even
# after a good write.

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# 1. Constants and pure helpers
# ---------------------------------------------------------------------------

TOOL_ID = "model_metadata_tool"

#: Avatar library: the repo-relative path of every avatar that exists in the
#: published library (e.g. "models/qwen/default.png"). install.py replaces the
#: empty list below with the real one. Keys are always lowercased and free of
#: "./". Values are not stored: avatars are served by URL from the git repo.
# == AVATAR TABLE (appended by install.py; do not edit between the markers) ==
AVATAR_PATHS: list = []
# == END AVATAR TABLE ==

#: Suffixes OpenRouter-style ids carry that are not part of the model name.
ROUTE_SUFFIXES = (":free", ":batch", ":extended")

#: Maximum /api/v1/models/list pages to walk (30 records per page).
MAX_LIST_PAGES = 100

#: Verdict cache for Tools._avatar_published(): url -> is-published, so a run
#: that updates many models HEADs each avatar URL at most once per process.
#: Positive verdicts only: a cached 404 would poison every later run of a
#: long-lived tool module and block self-healing after `git push`.
_PROBED: dict = {}

#: Probe budget for Tools._avatar_published(): after this many *consecutive*
#: transport failures, further probes are skipped for the rest of the process
#: lifetime — a blackholed egress must not make a full-library run burn the
#: HEAD timeout on every avatar. The escape hatch is the probe_avatars Valve.
PROBE_FAILURE_BUDGET = 3

#: Live probe state for the process lifetime: "failures" is the consecutive
#: transport-failure streak, "suppressed" is set (and stays set) once the
#: budget is spent. update_model_metadata annotates the payload when probes
#: are suppressed, so the skip is explicit, never silent.
_PROBE_STATE: dict = {"failures": 0, "suppressed": False}


class ToolError(Exception):
    """Raised for configuration problems (bad URL, missing JWT) — never for
    API results, which are returned as structured dicts."""


def normalize_route_id(model_id: str) -> str:
    """Normalize a model id for matching: drop a leading ``~`` (alias marker)
    and any trailing route suffixes (``:free``, ``:batch``, ``:extended``),
    lowercased. ``~openai/gpt-oss:free`` -> ``openai/gpt-oss``."""
    out = (model_id or "").strip()
    while out.startswith("~"):
        out = out[1:]
    changed = True
    while changed:
        changed = False
        for suffix in ROUTE_SUFFIXES:
            if out.lower().endswith(suffix):
                out = out[: -len(suffix)]
                changed = True
    return out.lower()


def split_provider(model_id: str) -> tuple[Optional[str], Optional[str]]:
    """Split a normalized id on the FIRST ``/`` into (provider, family).
    An id with no ``/`` has no provider segment: (None, None)."""
    out = normalize_route_id(model_id)
    if "/" not in out:
        return None, None
    provider, family = out.split("/", 1)
    return provider or None, family or None


def family_folder(provider: str) -> str:
    """The skill/models/ folder key for a provider segment: lowercase, with
    ``.`` and ``_`` folded to ``-`` (``LG AI`` -> ``lg-ai``, ``z.ai`` -> ``z-ai``)."""
    return provider.lower().replace(".", "-").replace("_", "-").replace(" ", "-")


def normalize_avatar_key(path: str) -> str:
    """Normalize an avatar library path to its AVATAR_PATHS entry: strip a
    leading ``./`` or ``/``, drop any ``skill/`` prefix, lowercase."""
    out = (path or "").strip().replace("\\", "/")
    while out.startswith("./"):
        out = out[2:]
    out = out.lstrip("/")
    if out.startswith("skill/"):
        out = out[len("skill/"):]
    return out.lower()


def avatar_url(avatar_path: str, base_url: str) -> Optional[str]:
    """Resolve an avatar library path to its public URL, or None when the path
    is not in the published library or base_url is empty. The URL is built, not
    fetched: the image bytes live only in the git repo and are served from
    there (see the avatar_base_url Valve)."""
    key = normalize_avatar_key(avatar_path)
    if not key or key not in AVATAR_PATHS:
        return None
    base = (base_url or "").rstrip("/")
    if not base:
        return None
    return base + "/" + urllib.parse.quote(key, safe="/")


def build_update_form(record: dict, name: str, description: str,
                      avatar_url_value: Optional[str]) -> dict:
    """The POST /api/v1/models/model/update body for one record.

    Read-modify-write: the whole record comes back with exactly three fields
    changed — ``name``, ``meta.description``, and (when an avatar is given)
    ``meta.profile_image_url``. ``meta`` is replaced wholesale by the endpoint,
    so every existing key is resent. ``is_active`` is resent because the form
    defaults it to True; ``base_model_id`` and ``access_grants`` are omitted
    so the router preserves them."""
    meta = dict(record.get("meta") or {})
    meta["description"] = description
    if avatar_url_value is not None:
        meta["profile_image_url"] = avatar_url_value
    return {
        "id": record["id"],
        "name": name,
        "meta": meta,
        "params": record.get("params") or {},
        "is_active": bool(record.get("is_active", True)),
    }


def states_match(record: dict, name: str, description: str,
                 avatar_url_value: Optional[str]) -> bool:
    """True when the record already carries exactly the requested state —
    the idempotent skip. An avatar of None means "leave the avatar alone",
    so it never blocks an unchanged name/description from being detected."""
    meta = record.get("meta") or {}
    if record.get("name") != name:
        return False
    if (meta.get("description") or "") != description:
        return False
    # The server stores an http(s) profile_image_url verbatim, so this comparison is byte-exact.
    if avatar_url_value is not None and meta.get("profile_image_url") != avatar_url_value:
        return False
    return True


# ---------------------------------------------------------------------------
# 2. Tools: the surface the model calls
# ---------------------------------------------------------------------------


class Tools:
    class Valves(BaseModel):
        base_url: str = Field(
            default="http://localhost:8080",
            description="Base URL of this Open WebUI instance (no trailing slash).",
        )
        jwt: str = Field(
            default="",
            description="Admin JWT or API key used for the model API calls. "
            "Admin-only: a browser JWT (localStorage.token) expires; a long-lived "
            "sk- API key (Settings -> Account -> API Keys, needs ENABLE_API_KEYS) "
            "is the recommended value.",
        )
        dry_run: bool = Field(
            default=True,
            description="When true, update_model_metadata reports what it would "
            "change without writing anything. Set to false to apply.",
        )
        avatar_base_url: str = Field(
            default="https://raw.githubusercontent.com/jwmarb/open-webui-quality-improvements/main/open-webui-auto-model-metadata/skill",
            description="Base URL that serves the avatar images (raw.githubusercontent.com URL "
            "for the published repo; no trailing slash). Repoint only for a fork or mirror.",
        )
        probe_avatars: bool = Field(
            default=True,
            description="Before writing an avatar, HEAD the URL and fail closed if the image "
            "is not published yet (404). Turn off for an instance with no outbound internet.",
        )

    def __init__(self):
        self.valves = self.Valves()

    # -- HTTP plumbing ------------------------------------------------------

    def _call(self, method: str, path: str, body: Optional[dict] = None) -> Any:
        base = (self.valves.base_url or "").rstrip("/")
        if not base:
            raise ToolError("base_url Valve is empty — set it in Admin Panel -> Tools.")
        if not self.valves.jwt:
            raise ToolError("jwt Valve is empty — paste an admin JWT or API key.")
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", "Bearer %s" % self.valves.jwt)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read().decode().strip()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            if exc.code in (401, 403):
                raise ToolError(
                    "HTTP %d from the instance — the jwt Valve was rejected or "
                    "expired. Refresh it (Admin Panel -> Tools -> model-metadata-tool)."
                    % exc.code
                ) from None
            raise ToolError("HTTP %d on %s %s: %s" % (exc.code, method, path, detail)) from None
        except urllib.error.URLError as exc:
            raise ToolError("Could not reach %s: %s" % (base, exc.reason)) from None

    def _avatar_published(self, url: str) -> bool:
        """HEAD an avatar URL and report whether the image is published.

        True on 2xx/3xx; False only on a definitive 404/410. A transport
        failure (URLError, timeout, TLS) counts as published — an unreachable
        GitHub must not break the name/description writes. A malformed
        avatar_base_url Valve (scheme-less, say) is a configuration error, not
        a transport problem, and raises ToolError.

        Caching: only a definitive positive verdict (2xx/3xx) is cached in
        _PROBED. The tool module lives for the worker process's lifetime, so
        unverified verdicts must not stick: fail-open verdicts (transport
        failures, other HTTP errors) and definitive 404/410s are never
        cached — a pushed image self-heals, and a network blip cannot
        masquerade as verification.

        Budget: after PROBE_FAILURE_BUDGET consecutive transport failures the
        probes stop for the rest of the process lifetime; a blackholed egress
        must not burn the HEAD timeout on every avatar. Callers surface the
        skip (update_model_metadata annotates the returned payload).

        Deliberately not routed through _call(): that hard-codes the instance
        base URL and sends the admin JWT, which must never leave for a third
        party — this request carries no Authorization header.
        """
        if url in _PROBED:
            return _PROBED[url]
        if _PROBE_STATE["suppressed"]:
            # Budget spent: fail open without burning another timeout. The
            # caller (update_model_metadata) annotates the payload, so the
            # skip is explicit, never silent.
            return True
        try:
            req = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(req, timeout=15):
                pass  # 2xx/3xx: published
            _PROBE_STATE["failures"] = 0
            _PROBED[url] = True  # the only cached verdict: a verified positive
            return True
        except urllib.error.HTTPError as exc:
            # HTTPError is a URLError subclass and must be caught before it.
            if exc.code in (404, 410):
                # Definitive "not there": fail closed, and do NOT cache — a
                # later `git push` must be able to heal the verdict.
                return False
            # Any other HTTP error (500, 403, ...) is not evidence of absence:
            # fail open, but do NOT cache — the verdict is unverified.
            _PROBE_STATE["failures"] = 0
            return True
        except (urllib.error.URLError, OSError, http.client.HTTPException):
            # Transport failure: URLError and ssl.SSLError are OSError
            # subclasses (socket timeouts included); http.client.HTTPException
            # covers a dropped response. An unreachable GitHub is not evidence
            # the image is missing — fail open so name/description writes are
            # never blocked by it, and do NOT cache: the verdict is unverified.
            _PROBE_STATE["failures"] += 1
            if _PROBE_STATE["failures"] >= PROBE_FAILURE_BUDGET:
                _PROBE_STATE["suppressed"] = True
            return True
        except Exception as exc:
            # Anything else is a malformed Valve, not a transport problem: a
            # scheme-less avatar_base_url raises ValueError("unknown url type")
            # from Request()/urlopen(). Fail loudly instead of reporting it
            # "published".
            raise ToolError(
                "avatar_base_url Valve is not a usable URL: %s — fix or clear it "
                "in Admin Panel -> Tools" % exc) from None

    # -- The three documented methods --------------------------------------

    def list_models(self) -> list:
        """List every workspace model record on this instance.

        Returns a list of dicts, one per record: id, name, description (from
        meta), base_model_id, is_active, write_access. Paginates
        /api/v1/models/list (30 per page) up to MAX_LIST_PAGES pages. Records the
        credential cannot write are included with write_access=false so the
        caller can report them instead of failing mid-run."""
        # Avatars never appear in list responses (the endpoint strips meta.profile_image_url); compare state with get_model().
        models: list = []
        for page in range(1, MAX_LIST_PAGES + 1):
            batch = self._call("GET", "/api/v1/models/list?page=%d" % page)
            items = (batch or {}).get("items") or []
            for item in items:
                meta = item.get("meta") or {}
                models.append({
                    "id": item.get("id"),
                    "name": item.get("name"),
                    "description": meta.get("description"),
                    "base_model_id": item.get("base_model_id"),
                    "is_active": item.get("is_active", True),
                    "write_access": bool(item.get("write_access", False)),
                })
            total = (batch or {}).get("total") or 0
            if len(items) < 30 or len(models) >= total:
                break
        return models

    def get_model(self, model_id: str) -> dict:
        """Get one workspace model record by id.

        Returns the full record (name, meta including profile_image_url and
        description, params, base_model_id, is_active, write_access), or
        {"status": "failed", "error": ...} when the record does not exist or
        cannot be read. Never creates anything."""
        try:
            record = self._call("GET", "/api/v1/models/model?id=%s" % urllib.parse.quote(model_id))
        except ToolError as exc:
            return {"status": "failed", "error": str(exc)}
        if not record:
            return {"status": "failed", "error": "no workspace record for %r" % model_id}
        return {"status": "ok", "record": record}

    def update_model_metadata(self, model_id: str, name: str, description: str,
                              avatar_path: Optional[str] = None) -> dict:
        """Update one workspace model's name, description, and avatar.

        Reads the current record, changes only name, meta.description, and
        (when avatar_path is given) meta.profile_image_url, writes through
        POST /api/v1/models/model/update, and verifies the write by reading
        the record back — 0.12.3 silently rejects invalid avatars with a 200.

        avatar_path is a path into the published avatar library (e.g.
        "models/qwen/default.png", with or without a leading "./" or "skill/");
        pass null to leave the existing avatar untouched. It must be a published
        avatar in the library — the URL is built from the avatar_base_url Valve.
        Unknown paths fail closed — it never guesses.

        Returns {"status": "updated"|"unchanged"|"dry_run"|"failed", ...}.
        dry_run=true in the Valves reports the change without writing."""
        if not model_id or not model_id.strip():
            return {"status": "failed", "error": "model_id is required"}
        if not name or not name.strip():
            return {"status": "failed", "error": "name is required"}

        # Resolve the avatar before touching anything: fail closed on a path
        # that is not published rather than dropping the avatar silently.
        avatar_url_value: Optional[str] = None
        avatar_probe_skipped = False
        if avatar_path:
            # Test the base Valve first: avatar_url() returns None for an empty
            # Valve for the same reason as for an unknown path, but the fix is
            # different — an operator who cleared avatar_base_url (install.py's
            # fill will not refill a present-but-empty key) needs a message
            # about the Valve, not the library.
            if not (self.valves.avatar_base_url or "").strip():
                return {
                    "status": "failed",
                    "error": "avatar_base_url Valve is empty — set it in Admin Panel -> "
                             "Tools -> model-metadata-tool (or re-run install.py to restore "
                             "the default)",
                }
            avatar_url_value = avatar_url(avatar_path, self.valves.avatar_base_url)
            if avatar_url_value is None:
                return {
                    "status": "failed",
                    "error": "avatar %r is not a published avatar in the library (check the "
                             "path against skill/models/ and re-run install.py" % avatar_path,
                }
            if self.valves.probe_avatars:
                if _PROBE_STATE["suppressed"]:
                    # Probe budget spent: fail open, but never silently.
                    avatar_probe_skipped = True
                elif not self._avatar_published(avatar_url_value):
                    return {
                        "status": "failed",
                        "error": "avatar URL is not published yet (HTTP 404 at %s) — commit and "
                                 "push the image to the repo, then re-run install.py" % avatar_url_value,
                    }
        # A probe skipped by the budget is never silent: annotate the payloads
        # the write path returns.
        probe_note = ({"avatar_probe": "skipped — consecutive transport failures"}
                      if avatar_probe_skipped else {})

        try:
            record = self._call("GET", "/api/v1/models/model?id=%s" % urllib.parse.quote(model_id))
        except ToolError as exc:
            return {"status": "failed", "error": str(exc)}
        if not record:
            # 404: never create a record — the skill only updates existing ones.
            return {"status": "failed", "error": "no workspace record for %r — refusing to create one" % model_id}
        if not record.get("write_access", False):
            return {
                "status": "failed",
                "error": "credential has no write access to %r" % model_id,
            }

        if states_match(record, name, description, avatar_url_value):
            return {"status": "unchanged", "id": model_id, **probe_note}

        if self.valves.dry_run:
            meta = record.get("meta") or {}
            return {
                "status": "dry_run",
                "id": model_id,
                "would_set": {
                    "name": name,
                    "description": description,
                    "avatar": "set" if avatar_url_value is not None else "leave existing",
                },
                "current": {
                    "name": record.get("name"),
                    "description": meta.get("description"),
                    "has_avatar": bool(meta.get("profile_image_url")),
                },
                **probe_note,
            }

        form = build_update_form(record, name, description, avatar_url_value)
        try:
            self._call("POST", "/api/v1/models/model/update", form)
        except ToolError as exc:
            return {"status": "failed", "error": str(exc)}

        # Verify by reading back: a rejected avatar is a silent null, and a
        # rejected description or name must never be reported as success.
        try:
            after = self._call("GET", "/api/v1/models/model?id=%s" % urllib.parse.quote(model_id))
        except ToolError as exc:
            return {"status": "failed", "error": "wrote, but read-back failed: %s" % exc}
        after_meta = (after or {}).get("meta") or {}
        problems = []
        if (after or {}).get("name") != name:
            problems.append("name did not stick")
        if (after_meta.get("description") or "") != description:
            problems.append("description did not stick")
        if avatar_url_value is not None and after_meta.get("profile_image_url") != avatar_url_value:
            problems.append("avatar was rejected (the server coerced profile_image_url to null — "
                            "check the URL passes validate_image_url: https scheme with a host)")
        if problems:
            return {"status": "failed", "id": model_id, "error": "; ".join(problems)}
        return {"status": "updated", "id": model_id, **probe_note}
