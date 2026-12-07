"""
title: Model Metadata Tool
author: open-webui-auto-model-metadata
version: 1.0.0
required_open_webui_version: 0.12.3
description: Applies humanized names, descriptions, and avatars to workspace model records. The admin JWT lives in a Valve; every write is a read-modify-write through POST /api/v1/models/model/update that changes only name, meta.description, and meta.profile_image_url, and is verified by reading the record back (0.12.3 silently rejects invalid avatars with an HTTP 200).
"""

# Companion Tool for the auto-model-metadata skill. Layout of this file:
#   1. constants + pure helpers (no open_webui import; unit-tested offline)
#   2. Tools: the surface the model calls (list / get / update)
#
# Only the Python standard library plus pydantic (for the Valves form, which
# Open WebUI itself provides) are imported — nothing to pip install on the
# server. Every Open WebUI internal used here was measured on 0.12.3.

from __future__ import annotations

import base64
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

#: Avatar library: normalized relative path -> base64 of the image bytes.
#: install.py replaces the empty table below with the real one (one entry per
#: file under skill/models/, keyed by its path relative to skill/, e.g.
#: "models/qwen/default.png"). Keys are always lowercased and free of "./".
# == AVATAR TABLE (appended by install.py; do not edit between the markers) ==
AVATARS: dict = {}
# == END AVATAR TABLE ==

#: Suffixes OpenRouter-style ids carry that are not part of the model name.
ROUTE_SUFFIXES = (":free", ":batch", ":extended")

#: Maximum /api/v1/models/list pages to walk (30 records per page).
MAX_LIST_PAGES = 100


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
    """Normalize an avatar library path to its AVATARS table key: strip a
    leading ``./`` or ``/``, drop any ``skill/`` prefix, lowercase."""
    out = (path or "").strip().replace("\\", "/")
    while out.startswith("./"):
        out = out[2:]
    out = out.lstrip("/")
    if out.startswith("skill/"):
        out = out[len("skill/"):]
    return out.lower()


def avatar_data_uri(avatar_path: str) -> Optional[str]:
    """Resolve an avatar library path to a ``data:image/...;base64,`` URI, or
    None when the path is not in the embedded library. The MIME type comes
    from the image bytes (sniffed), never from the file extension, because
    0.12.3 rejects anything that is not png/jpeg/gif/webp."""
    key = normalize_avatar_key(avatar_path)
    if not key:
        return None
    data = AVATARS.get(key)
    if data is None:
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except Exception:
        return None
    mime = sniff_image_mime(raw)
    if mime is None:
        return None
    return "data:%s;base64,%s" % (mime, data)


def sniff_image_mime(raw: bytes) -> Optional[str]:
    """The data-URI MIME type for raster image bytes, or None when the bytes
    are not a PNG/JPEG/GIF/WEBP image (0.12.3 rejects SVG and everything
    else, silently coercing the field to null)."""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def build_update_form(record: dict, name: str, description: str,
                      avatar_data_uri_value: Optional[str]) -> dict:
    """The POST /api/v1/models/model/update body for one record.

    Read-modify-write: the whole record comes back with exactly three fields
    changed — ``name``, ``meta.description``, and (when an avatar is given)
    ``meta.profile_image_url``. ``meta`` is replaced wholesale by the endpoint,
    so every existing key is resent. ``is_active`` is resent because the form
    defaults it to True; ``base_model_id`` and ``access_grants`` are omitted
    so the router preserves them."""
    meta = dict(record.get("meta") or {})
    meta["description"] = description
    if avatar_data_uri_value is not None:
        meta["profile_image_url"] = avatar_data_uri_value
    return {
        "id": record["id"],
        "name": name,
        "meta": meta,
        "params": record.get("params") or {},
        "is_active": bool(record.get("is_active", True)),
    }


def states_match(record: dict, name: str, description: str,
                 avatar_data_uri_value: Optional[str]) -> bool:
    """True when the record already carries exactly the requested state —
    the idempotent skip. An avatar of None means "leave the avatar alone",
    so it never blocks an unchanged name/description from being detected."""
    meta = record.get("meta") or {}
    if record.get("name") != name:
        return False
    if (meta.get("description") or "") != description:
        return False
    if avatar_data_uri_value is not None and meta.get("profile_image_url") != avatar_data_uri_value:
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

    # -- The three documented methods --------------------------------------

    def list_models(self) -> list:
        """List every workspace model record on this instance.

        Returns a list of dicts, one per record: id, name, description (from
        meta), base_model_id, is_active, write_access. Paginates
        /api/v1/models/list (30 per page) up to %d records. Records the
        credential cannot write are included with write_access=false so the
        caller can report them instead of failing mid-run."""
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

        avatar_path is a path into the skill's avatar library (e.g.
        "models/qwen/default.png", with or without a leading "./" or "skill/");
        pass null to leave the existing avatar untouched. The path must exist
        in the embedded library or the call fails closed — it never guesses.

        Returns {"status": "updated"|"unchanged"|"dry_run"|"failed", ...}.
        dry_run=true in the Valves reports the change without writing."""
        if not model_id or not model_id.strip():
            return {"status": "failed", "error": "model_id is required"}
        if not name or not name.strip():
            return {"status": "failed", "error": "name is required"}

        # Resolve the avatar before touching anything: fail closed on a
        # missing library entry rather than dropping the avatar silently.
        avatar_uri: Optional[str] = None
        if avatar_path:
            avatar_uri = avatar_data_uri(avatar_path)
            if avatar_uri is None:
                return {
                    "status": "failed",
                    "error": "avatar %r is not in the embedded library — check the "
                             "path against skill/models/ and re-run install.py" % avatar_path,
                }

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

        if states_match(record, name, description, avatar_uri):
            return {"status": "unchanged", "id": model_id}

        if self.valves.dry_run:
            meta = record.get("meta") or {}
            return {
                "status": "dry_run",
                "id": model_id,
                "would_set": {
                    "name": name,
                    "description": description,
                    "avatar": "set" if avatar_uri is not None else "leave existing",
                },
                "current": {
                    "name": record.get("name"),
                    "description": meta.get("description"),
                    "has_avatar": bool(meta.get("profile_image_url")),
                },
            }

        form = build_update_form(record, name, description, avatar_uri)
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
        if avatar_uri is not None and after_meta.get("profile_image_url") != avatar_uri:
            problems.append("avatar was rejected (0.12.3 coerces invalid images to null)")
        if problems:
            return {"status": "failed", "id": model_id, "error": "; ".join(problems)}
        return {"status": "updated", "id": model_id}
