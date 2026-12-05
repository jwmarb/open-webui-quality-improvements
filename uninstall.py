#!/usr/bin/env python3
"""Detect and uninstall the Open WebUI extensions in this collection from a remote instance.

Nothing is hard-coded to one extension: the script probes the instance, reports which
of the four are actually installed (fully or partially), and removes the ones you pick.

    python uninstall.py --base-url https://chat.example.com --email admin@example.com

    # a credential you already have (a JWT from the browser, or an API key):
    python uninstall.py --base-url https://chat.example.com --token 'sk-...'

    python uninstall.py ... --list                 # detect and print, change nothing
    python uninstall.py ... --all                  # skip the picker, take every extension
    python uninstall.py ... --select 1,3           # or pick by number / key
    python uninstall.py ... --remove-config        # also delete the kept configuration
    python uninstall.py ... --dry-run              # print the plan, change nothing
    python uninstall.py ... --restore backup.json  # put back what a backup holds

Two things are separated, because they fail differently:

  * **Runtime objects** execute or activate — tools, filters/actions/events, and the
    Thinking Slider's per-model `thinking` control. They are always removed.
  * **Configuration objects** are editable workspace content the installers create — the
    Inline Visualizer's `visualize` skill and the Subagents' four `subagent-*` agent models.
    They are **kept** by default (pass --remove-config to delete them too). Nothing runs
    without its runtime object, so a kept skill or agent model is inert.

Settings that live *inside* a function or tool (its Valves) cannot survive a delete, so
every removed object is written to a JSON backup first; `--restore` rebuilds from it.
A backup is written unless --no-backup or --dry-run.

Only Python's standard library is used. The credential / HTTP / TLS plumbing is not
copied a fifth time: it is imported from the canonical installer copy described in
docs/adr/0001-installers-are-vendored-copies.md (see docs/adr/0003-*.md).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import pathlib
import re
import shlex
import sys
import time
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parent

#: Where each extension's own installer lives, relative to the collection root.
EXTENSION_DIRS = {
    "inline-visualizer": "deprecated/open-webui-inline-visualizer",
    "subagents": "open-webui-subagents",
    "blackhole": "open-webui-blackhole",
    "thinking-slider": "open-webui-thinking-slider",
}

BACKUP_FORMAT = "open-webui-quality-improvements/uninstall-backup"
BACKUP_VERSION = 1


class _NeverRaised(Exception):
    """Stands in until `load_siblings` binds the host's own error class."""


#: The canonical installer's `ApiError`, bound by `load_siblings`. Every helper catches
#: this name, so the class that raised is the class that catches — `Api` does not carry
#: its exception as an attribute, which a fake can accidentally provide.
ApiError: type[Exception] = _NeverRaised


# --------------------------------------------------------------------------- extensions


class Extension:
    """One extension as the host sees it: a set of ids and the role each plays.

    `runtime` objects are removed on every uninstall; `config` objects are kept
    unless the user asks for them to go as well.
    """

    def __init__(self, key: str, title: str, blurb: str, *, functions=(), tools=(), skills=(),
                 models=(), controls=False, legacy_models=()):
        self.key = key
        self.title = title
        self.blurb = blurb
        self.functions = tuple(functions)
        self.tools = tuple(tools)
        self.skills = tuple(skills)
        self.models = tuple(models)
        self.controls = controls
        self.legacy_models = tuple(legacy_models)

    def summary(self) -> str:
        """A one-line description of what an install consists of."""
        bits = []
        for label, ids in (("function", self.functions), ("tool", self.tools),
                           ("skill", self.skills), ("agent model", self.models)):
            if ids:
                bits.append(f"{len(ids)} {label}{'s' if len(ids) > 1 else ''}")
        if self.controls:
            bits.append("per-model sliders")
        return ", ".join(bits)

    def total_objects(self) -> int:
        return len(self.functions) + len(self.tools) + len(self.skills) + len(self.models)


EXTENSIONS = (
    Extension(
        "inline-visualizer", "Inline Visualizer",
        "Tool, global filter and the `visualize` skill.",
        tools=("inline_visualizer",),
        functions=("inline_visualizer_filter",),
        skills=("visualize",),
        legacy_models=("inline-visualizer",),
    ),
    Extension(
        "subagents", "Subagents",
        "Tool, global filter and the four agent models.",
        tools=("subagents",),
        functions=("subagents_global",),
        models=("subagent-healthcheck", "subagent-researcher", "subagent-reviewer", "subagent-worker"),
    ),
    Extension(
        "blackhole", "Blackhole",
        "Recall tool plus the filter, action and event functions.",
        tools=("blackhole_recall",),
        functions=("blackhole_filter", "blackhole_action", "blackhole_event"),
    ),
    Extension(
        "thinking-slider", "Thinking Slider",
        "Global filter and the per-model `thinking` control it feeds.",
        functions=("thinking_slider_filter",),
        controls=True,
    ),
)
EXTENSIONS_BY_KEY = {e.key: e for e in EXTENSIONS}

#: Which id each extension's installer registers for its tool/function/skill/model is
#: re-asserted against the sibling installers at import time (see `load_siblings`), so a
#: renamed resource in an installer fails loudly here instead of silently going undetected.


def load_siblings(root: pathlib.Path) -> dict:
    """Import each extension's installer as a module, without running its CLI.

    The modules are constants-plus-functions only — verified by
    `tests/test_uninstall.py::test_sibling_imports_are_inert` — so importing
    them is how this script reads the ids and the ownership predicates the installers
    actually use instead of restating them.
    """
    modules = {}
    for key, dirname in EXTENSION_DIRS.items():
        path = root / dirname / "install.py"
        if not path.is_file():
            raise SystemExit(
                f"\n{path} does not exist.\n"
                "The uninstaller reads each extension's ids and ownership rules from its own\n"
                "installer, so run it from a complete checkout — or point --extensions-root at one."
            )
        spec = importlib.util.spec_from_file_location(f"owui_ext_{key.replace('-', '_')}", path)
        if spec is None or spec.loader is None:
            raise SystemExit(f"\n{path} could not be imported as a module.")
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except Exception as exc:  # a broken checkout, not a broken server
            raise SystemExit(f"\n{path} failed to import: {exc}") from None
        modules[key] = module
    global ApiError
    ApiError = modules["subagents"].ApiError
    return modules


def check_registry(siblings: dict) -> None:
    """Fail loudly if an installer's ids no longer match the registry above."""
    expectations = {
        "inline-visualizer": {"TOOL_ID": "inline_visualizer",
                              "FILTER_ID": "inline_visualizer_filter",
                              "SKILL_ID": "visualize",
                              "LEGACY_PRESET_ID": "inline-visualizer"},
        "subagents": {"TOOL_ID": "subagents", "FILTER_ID": "subagents_global"},
        "blackhole": {"TOOL_ID": "blackhole_recall", "FILTER_ID": "blackhole_filter",
                      "ACTION_ID": "blackhole_action", "EVENT_ID": "blackhole_event"},
        "thinking-slider": {"FILTER_ID": "thinking_slider_filter", "CONTROL_KEY": "thinking"},
    }
    problems = []
    for key, wanted in expectations.items():
        module = siblings[key]
        for attr, value in wanted.items():
            actual = getattr(module, attr, None)
            if actual != value:
                problems.append(f"{EXTENSION_DIRS[key]}/install.py: {attr} is {actual!r}, expected {value!r}")
    slider_filter = siblings["thinking-slider"].FILTER_ID
    if EXTENSIONS_BY_KEY["thinking-slider"].functions != (slider_filter,):
        problems.append(f"the uninstaller's Thinking Slider function list is "
                        f"{EXTENSIONS_BY_KEY['thinking-slider'].functions!r}, but "
                        f"open-webui-thinking-slider/install.py calls it {slider_filter!r}")
    sub = siblings["subagents"]
    declared = {f"{sub.MODEL_PREFIX}{name}" for name in sub.AGENT_NAMES}
    registered = set(EXTENSIONS_BY_KEY["subagents"].models)
    for missing in sorted(declared - registered):
        problems.append(f"open-webui-subagents/install.py declares agent model {missing!r}, "
                        "which the uninstaller's list lacks")
    for stale in sorted(registered - declared):
        problems.append(f"the uninstaller lists {stale!r}, which open-webui-subagents/install.py "
                        "no longer declares")
    # The helpers this script calls on the sibling modules, not just their constants: a
    # rename here would otherwise surface as an AttributeError after authentication, or
    # half way through a removal.
    needed = {
        "subagents": ("Api", "ApiError", "authenticate", "choose_credential", "load_dotenv",
                      "setting", "_first", "ENV_KEYS", "MODEL_PREFIX", "AGENT_NAMES"),
        "thinking-slider": ("CONTROL_KEY", "is_ours", "_writable", "model_form",
                            "served_model_ids"),
    }
    for key, attrs in needed.items():
        for attr in attrs:
            if not hasattr(siblings[key], attr):
                problems.append(f"{EXTENSION_DIRS[key]}/install.py no longer defines {attr}()")
    if problems:
        raise SystemExit(
            "\nAn installer's resource ids changed and the uninstaller was not updated:\n  "
            + "\n  ".join(problems)
            + "\n\nUpdate EXTENSIONS in uninstall.py to match."
        )


# --------------------------------------------------------------------------- model


class Found:
    """One object found on the instance, with everything needed to remove or rebuild it."""

    __slots__ = ("kind", "ident", "role", "payload", "note")

    def __init__(self, kind: str, ident: str, role: str, payload: dict, note: str = ""):
        self.kind = kind          # functions | tools | skills | models | controls
        self.ident = ident
        self.role = role          # runtime | config
        self.payload = payload
        self.note = note

    def summary(self) -> str:
        return self.note or ""


class Detection:
    """What is installed right now, plus what else the instance carries."""

    def __init__(self, base_url: str):
        self.base_url = base_url
        self.found: dict[str, dict[str, list[Found]]] = {
            e.key: {"functions": [], "tools": [], "skills": [], "models": [], "controls": []}
            for e in EXTENSIONS
        }
        self.inventory: dict[str, list[dict]] = {"tools": [], "functions": [], "skills": []}
        self.owned_ids: dict[str, set] = {}
        self.gaps: list[str] = []

    def objects(self, key: str) -> list[Found]:
        bucket = self.found[key]
        # Display order: what a user sees in the workspace first, side effects last.
        return [obj for kind in ("functions", "tools", "skills", "models", "controls") for obj in bucket[kind]]

    def installed(self) -> list[Extension]:
        return [e for e in EXTENSIONS if self.found[e.key]["functions"] or self.found[e.key]["tools"]
                or self.found[e.key]["skills"] or self.found[e.key]["models"] or self.found[e.key]["controls"]]

    def partial(self, ext: Extension) -> bool:
        """Some but not all of an extension's own objects are present.

        The Thinking Slider's per-model controls are a side effect, not an install unit:
        an instance with no matching model record legitimately has none.
        """
        have = sum(len(self.found[ext.key][k]) for k in ("functions", "tools", "skills", "models"))
        return 0 < have < ext.total_objects()

# --------------------------------------------------------------------------- http helpers


def get_optional(api, path: str, absent=(401, 403, 404)):
    """GET that answers None for "not there" and "not permitted" alike."""
    return api.get_or_none(path, absent=absent)


def export_list(api, path: str, what: str, gaps: list[str]) -> list[dict] | None:
    """One export call, or None when this credential may not export."""
    try:
        data = api.get(path)
    except ApiError as exc:
        if exc.status in (401, 403, 404):
            gaps.append(f"{what}: this credential cannot read the export endpoint (HTTP {exc.status}); "
                        "falling back to per-id lookups")
            return None
        raise
    if isinstance(data, dict):
        data = data.get("data") or data.get("items") or []
    return [item for item in data or [] if isinstance(item, dict)]


def index_by_id(items) -> dict[str, dict]:
    return {item.get("id"): item for item in items or [] if item.get("id")}


def plain_grants(grants, gaps: list[str] | None = None, label: str = "object") -> list[dict]:
    """The three fields an /access/update or /create body expects, nothing else.

    Export entries carry full grant records (id, resource_type, timestamps); the create
    forms take plain dicts, and an unexpected key is the kind of thing a host upgrade
    starts rejecting. A row that is not a dict, or that is missing any of the three
    fields, is dropped and reported — an all-None row would be POSTed as-is and the
    host would answer 422, silently losing the whole grant list. The gap names the
    object that owned the row, so an operator can tell which one to re-share.
    """
    out = []
    for g in grants or []:
        if not isinstance(g, dict):
            if gaps is not None:
                gaps.append(f"{label}: a malformed row was dropped (not an object: {g!r})")
            continue
        row = {"principal_type": g.get("principal_type"), "principal_id": g.get("principal_id"),
               "permission": g.get("permission")}
        if any(value is None for value in row.values()):
            if gaps is not None:
                gaps.append(f"{label}: a malformed row was dropped ({json.dumps(g, sort_keys=True)[:120]})")
            continue
        out.append(row)
    return out


def post_quiet(api, path: str, body) -> tuple[bool, str]:
    """POST that reports refusal instead of aborting a multi-object run."""
    try:
        api.post(path, body)
        return True, ""
    except ApiError as exc:
        if exc.status in (400, 401, 403, 404, 422):
            return False, f"HTTP {exc.status} {http_detail(exc)}".rstrip()
        raise


def http_detail(exc) -> str:
    """The one-line reason an ApiError carries, for a report line.

    The canonical `ApiError` has no `detail` attribute — only `status` and `body` —
    so read `body` (and tolerate a missing or non-string one) rather than trusting
    the thinking-slider's older shape.
    """
    body = getattr(exc, "body", None)
    if not isinstance(body, str):
        body = ""
    return " ".join(body.split())[:160]


def delete_quiet(api, path: str) -> tuple[bool, str, int | None]:
    """DELETE that treats "already gone" as success and reports any other refusal."""
    try:
        api.delete(path)
        return True, "", None
    except ApiError as exc:
        if exc.status == 404:
            return True, "gone already", 404
        return False, f"HTTP {exc.status} {http_detail(exc)}".rstrip(), exc.status


# --------------------------------------------------------------------------- detection


def detect(api, siblings: dict, prefix: str) -> Detection:
    """Probe the instance once per resource kind and build the whole picture."""
    det = Detection(api.base)

    def sid(ident: str) -> str:
        return f"{prefix}{ident}"

    tools = export_list(api, "/api/v1/tools/export", "tools", det.gaps)
    functions = export_list(api, "/api/v1/functions/export?include_valves=true", "functions", det.gaps)
    skills = export_list(api, "/api/v1/skills/export", "skills", det.gaps)

    # Detection must see inactive tools (0.13.3's list hides them) and objects the
    # credential does not own, so each registered id is probed directly as well.
    tool_by_id = index_by_id(tools)
    function_by_id = index_by_id(functions)
    skill_by_id = index_by_id(skills)

    def probe(kind: str, ident: str) -> dict | None:
        base = {"tools": "/api/v1/tools/id/", "functions": "/api/v1/functions/id/",
                "skills": "/api/v1/skills/id/"}[kind]
        return get_optional(api, base + urllib.parse.quote(ident, safe=""))

    # Workspace records are read one id at a time: 0.12.3 answers 403 to an export whose
    # `ids` names a record that is not there, and an export inlines every profile image.
    def model_record(model_id: str) -> dict | None:
        record = get_optional(api, "/api/v1/models/model?id=" + urllib.parse.quote(model_id, safe=""))
        return record if isinstance(record, dict) and record.get("id") == model_id else None

    def add(ext_key: str, kind: str, ident: str, role: str, payload: dict, note: str = "") -> None:
        det.found[ext_key][kind].append(Found(kind, ident, role, payload, note))

    for ext in EXTENSIONS:
        for ident in ext.functions:
            full = function_by_id.get(sid(ident)) or probe("functions", sid(ident))
            if not full:
                continue
            payload = {
                "id": full.get("id", sid(ident)),
                "name": full.get("name") or ident,
                "type": full.get("type") or "filter",
                "content": full.get("content") or "",
                "meta": full.get("meta") or {},
                "valves": full.get("valves") or {},
                "is_active": full.get("is_active", True) is not False,
                "is_global": bool(full.get("is_global")),
            }
            state = ("global + active" if payload["is_global"] and payload["is_active"]
                     else ("active" if payload["is_active"] else "inactive"))
            if not payload["content"]:
                state += "; source not readable, restore would be partial"
            add(ext.key, "functions", payload["id"], "runtime", payload, state)

        for ident in ext.tools:
            full = tool_by_id.get(sid(ident)) or probe("tools", sid(ident))
            if not full:
                continue
            valves = get_optional(api, f"/api/v1/tools/id/{urllib.parse.quote(sid(ident), safe='')}/valves") or {}
            payload = {
                "id": full.get("id", sid(ident)),
                "name": full.get("name") or ident,
                "content": full.get("content") or "",
                "meta": full.get("meta") or {},
                "access_grants": plain_grants(full.get("access_grants"), det.gaps, f"tool {sid(ident)}"),
                "is_active": full.get("is_active", True) is not False,
                "valves": valves if isinstance(valves, dict) else {},
            }
            notes = []
            if not payload["is_active"]:
                notes.append("disabled")
            if not payload["content"]:
                notes.append("source not readable, restore would be partial")
            add(ext.key, "tools", payload["id"], "runtime", payload, "; ".join(notes))

        for ident in ext.skills:
            full = skill_by_id.get(sid(ident)) or probe("skills", sid(ident))
            if not full:
                # A skill answers 401 for *both* "no such skill" and "you may not see this
                # one", so the export is what decides which it is: if the export answered,
                # this skill is genuinely not there. If it was refused, say we cannot tell
                # rather than report the extension partial for no reason.
                if skills is None:
                    det.gaps.append(f"skill {sid(ident)}: cannot be checked (the skills export was "
                                    "refused); it may be installed or absent")
                continue
            files = full.get("files")
            if files is None:
                files = skill_files_from_host(api, sid(ident), det.gaps)
            # `/skills/export` carries the files but not the sharing; the per-id read
            # (`SkillResponse`) carries `access_grants`, so one extra GET keeps a shared
            # skill shared across a remove/restore instead of silently privatising it.
            detail = probe("skills", sid(ident))
            grants = plain_grants((detail or {}).get("access_grants")
                                  or full.get("access_grants"), det.gaps, f"skill {sid(ident)}")
            sharing_unknown = not grants and detail is None
            payload = {
                "id": full.get("id", sid(ident)),
                "name": full.get("name") or ident,
                "description": full.get("description") or "",
                "meta": full.get("meta") or {},
                "files": files or [],
                "access_grants": grants,
                "is_active": full.get("is_active", True) is not False,
            }
            notes = []
            if not payload["files"]:
                notes.append("file contents not readable; restore will be partial")
            if sharing_unknown:
                notes.append("sharing unknown: re-share it under Workspace > Skills after a restore")
            missing = "; ".join(notes)
            add(ext.key, "skills", payload["id"], "config", payload, missing)

        for ident in ext.models:
            model_id = sid(ident)
            full = model_record(model_id)
            if not full:
                continue
            payload = {
                "id": model_id,
                "base_model_id": full.get("base_model_id"),
                "name": full.get("name") or ident,
                "meta": full.get("meta") or {},
                "params": full.get("params") or {},
                "access_grants": plain_grants(full.get("access_grants"), det.gaps, f"model {model_id}"),
                "is_active": full.get("is_active", True) is not False,
                # Kept as the host answered it: `False` is the only refusal signal. A host
                # that omits the field must not be read as "not writable", or every record
                # would look unreadable and the run would fail for no reason.
                "write_access": full.get("write_access"),
            }
            note = f"base model {payload['base_model_id'] or '(none)'}"
            if payload["write_access"] is False:
                note += "; configuration not readable, so it will not be deleted"
            add(ext.key, "models", model_id, "config", payload, note)

        for ident in ext.legacy_models:
            full = model_record(sid(ident))
            if not full:
                continue
            payload = {
                "id": sid(ident),
                "base_model_id": full.get("base_model_id"),
                "name": full.get("name") or ident,
                "meta": full.get("meta") or {},
                "params": full.get("params") or {},
                "access_grants": plain_grants(full.get("access_grants"), det.gaps, f"model {sid(ident)}"),
                "is_active": full.get("is_active", True) is not False,
                "write_access": full.get("write_access"),
                "optional": True,
            }
            add(ext.key, "models", payload["id"], "config", payload, "leftover preset from an older install")

    # The Thinking Slider's controls live on model records, not in a table of their own.
    slider = siblings["thinking-slider"]
    for obj in scan_controls(api, slider, det.gaps):
        det.found["thinking-slider"]["controls"].append(obj)

    # `owned` here means "this collection's own object", so it must be compared through
    # the same prefix the detection used, or a prefixed install reports its own objects
    # as foreign and untouchable.
    mine = {"tools": {sid(i) for i in owned_tools()},
            "functions": {sid(i) for i in owned_functions()},
            "skills": {sid(i) for i in owned_skills()}}
    det.inventory = {kind: [{"id": i.get("id"), "name": i.get("name"),
                             "owned": i.get("id") in mine[kind]}
                            for i in items or []]
                     for kind, items in (("tools", tools), ("functions", functions), ("skills", skills))}
    det.owned_ids = mine
    return det


def owned_tools() -> set:
    return {i for e in EXTENSIONS for i in e.tools}


def owned_functions() -> set:
    return {i for e in EXTENSIONS for i in e.functions}


def owned_skills() -> set:
    return {i for e in EXTENSIONS for i in e.skills}


def skill_files_from_host(api, skill_id: str, gaps: list[str]) -> list[dict]:
    """Read a skill's files the long way, for a credential that may not export."""
    listing = get_optional(api, f"/api/v1/skills/id/{urllib.parse.quote(skill_id, safe='')}/files")
    version = (listing or {}).get("version_id")
    files = []
    for entry in (listing or {}).get("files") or []:
        path = entry.get("path")
        if not path or not version:
            continue
        query = urllib.parse.urlencode({"path": path, "version_id": version})
        try:
            raw = api.get(f"/api/v1/skills/id/{urllib.parse.quote(skill_id, safe='')}/files/content?{query}")
        except ApiError as exc:
            gaps.append(f"skill {skill_id}: could not read {path} (HTTP {exc.status})")
            continue
        if isinstance(raw, str):
            files.append({"path": path, "content": raw})
        else:
            # The shared client parses a body that happens to be JSON, so a `references/*.json`
            # (or any JSON fixture) arrives as a dict and would otherwise be dropped silently.
            gaps.append(f"skill {skill_id}: {path} was not backed up (the host answered with a "
                        "non-text payload)")
    return files


def control_candidates(api, slider, gaps: list[str]) -> list[dict]:
    """The model records that can carry a slider, params included.

    Two sources, because one is not enough. `/api/v1/models/base` is a single call holding
    every record without a base model, params included. But a record can *acquire* a base
    model after the slider was attached — the installer pops an ours-slider from such a
    record (`sync_controls`: `if record.get("base_model_id"): profile = None`) — so the
    served list is scanned as well, and a served id with no record in the base call is read
    by id. Records that are neither base-less nor served are invisible to any API client;
    that limit is reported rather than guessed at.
    """
    base = get_optional(api, "/api/v1/models/base")
    records: list[dict] = []
    if isinstance(base, list):
        records = [m for m in base if isinstance(m, dict) and m.get("id")]
    else:
        gaps.append("model records: /api/v1/models/base was refused; falling back to served ids only")
    seen = {m["id"] for m in records}

    try:
        served = set(slider.served_model_ids(api))
    except Exception as exc:  # the sibling's own diagnostics are better than ours
        gaps.append(f"served model ids: could not be listed ({exc})")
        served = set()

    unreadable = 0
    for model_id in sorted(served - seen):
        path = "/api/v1/models/model?id=" + urllib.parse.quote(model_id, safe="")
        try:
            record = api.get(path)
        except ApiError as exc:
            if exc.status in (401, 403):
                unreadable += 1   # not "absent": a slider there would go unseen
            continue              # 404: a provider model with no workspace record
        if isinstance(record, dict) and record.get("id") == model_id:
            records.append(record)
    if unreadable:
        gaps.append(f"model records: {unreadable} served record(s) could not be read by this "
                    "credential, so a slider on them would not be detected")
    return records


def scan_controls(api, slider, gaps: list[str]) -> list[Found]:
    """Every `thinking` slider the Thinking Slider installer owns, with its definition."""
    out = []
    for record in control_candidates(api, slider, gaps):
        controls = (record.get("params") or {}).get("model_controls") or {}
        control = controls.get(slider.CONTROL_KEY)
        if not slider.is_ours(control):
            continue
        out.append(Found("controls", record["id"], "runtime",
                         {"model_id": record["id"], "key": slider.CONTROL_KEY, "control": control},
                         "should be removed before the filter"))
    return out


# --------------------------------------------------------------------------- reporting


def say(line: str = "") -> None:
    print(line)


def describe_object(obj: Found) -> str:
    if obj.kind == "controls":
        return f"model {obj.ident}  → `{obj.payload['key']}` control"
    if obj.kind == "models":
        return f"model {obj.ident}"
    return f"{obj.kind[:-1]} {obj.ident}"


def print_detection(det: Detection) -> None:
    say(f"Instance: {det.base_url}")
    say("")
    installed = det.installed()
    if not installed:
        say("No extension from this collection is installed on that instance.")
    else:
        say("Installed extensions:")
        for ext in installed:
            mark = " (partial)" if det.partial(ext) else ""
            say(f"  {ext.title}{mark} — {ext.summary()}")
            if ext.blurb:
                say(f"      {ext.blurb}")
            objects = det.objects(ext.key)
            for obj in objects[:6]:
                extra = f"   [{obj.summary()}]" if obj.summary() else ""
                say(f"      {describe_object(obj)}{extra}")
            if len(objects) > 6:
                say(f"      … and {len(objects) - 6} more")
    say("")

    others = []
    for kind in ("tools", "functions", "skills"):
        owned = getattr(det, "owned_ids", {}).get(kind, set())
        names = sorted(i["id"] for i in det.inventory[kind] if i["id"] and i["id"] not in owned)
        if names:
            others.append(f"{kind}: {', '.join(names)}")
    say("Elsewhere on the instance (never touched by this script):")
    if others:
        for line in others:
            say(f"  {line}")
    else:
        say("  no other tools, functions or skills are visible to this credential")
    for gap in det.gaps:
        say(f"  note: {gap}")
    say("")


# --------------------------------------------------------------------------- selection


class SelectionError(Exception):
    pass


def parse_selection(text: str, extensions: list[Extension]) -> list[str]:
    """Turn `1,3-4` / `subagents` / `a` / `n` into extension keys."""
    chosen: list[str] = []
    by_key = {e.key: e for e in extensions}
    for raw in re.split(r"[,\s]+", text.strip()):
        if not raw:
            continue
        token = raw.lower()
        if token in ("a", "all", "*"):
            return [e.key for e in extensions]
        if token in ("n", "none"):
            return []
        if token in by_key:
            chosen.append(token)
            continue
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", token)
        if not match:
            raise SelectionError(f"{raw!r} is not a number, a range, or an extension name")
        start = int(match.group(1))
        end = int(match.group(2) or start)
        if start > end:
            start, end = end, start
        for number in range(start, end + 1):
            if not 1 <= number <= len(extensions):
                raise SelectionError(f"{number} is out of range (1-{len(extensions)})")
            chosen.append(extensions[number - 1].key)
    seen = []
    for key in chosen:
        if key not in seen:
            seen.append(key)
    return seen


def interactive_select(det: Detection) -> list[str] | None:
    """Ask which extensions to remove. Returns None when the user quits."""
    installed = det.installed()
    if not installed:
        return []
    say("Select the extensions to uninstall:")
    for number, ext in enumerate(installed, 1):
        mark = " (partial)" if det.partial(ext) else ""
        say(f"  {number}) {ext.title}{mark} — {ext.summary()}")
    say("")
    while True:
        try:
            raw = input("Numbers (1,3 or 2-3), a=all, n=none, q=quit: ").strip()
        except EOFError:
            raise SystemExit("\nNo selection read from stdin. Pass --select or --all.") from None
        if raw.lower() in ("q", "quit", "exit"):
            return None
        try:
            keys = parse_selection(raw, installed)
        except SelectionError as exc:
            say(f"  {exc}")
            continue
        if not keys and raw.lower() not in ("n", "none"):
            continue
        return keys


def interactive_keep_config(det: Detection, selected: list[str]) -> bool:
    """Ask whether the kept configuration objects should stay. Default: keep."""
    config_objects = [obj for key in selected for obj in det.objects(key) if obj.role == "config"
                      and not obj.payload.get("optional")]
    if not config_objects:
        return True
    say("")
    say("Configuration these extensions created, which an uninstall can leave in place:")
    for obj in config_objects:
        say(f"  {describe_object(obj)}")
    say("Nothing runs without its tool or filter, so keeping them is safe and makes a later")
    say("reinstall pick up where you left off.")
    while True:
        try:
            raw = input("Keep this configuration? [Y/n]: ").strip().lower()
        except EOFError:
            return True
        if raw in ("", "y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        say("  answer y or n")


# --------------------------------------------------------------------------- backup


def new_backup(det: Detection, keep_config: bool, prefix: str) -> dict:
    return {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base_url": det.base_url,
        "id_prefix": prefix,
        "keep_config": keep_config,
        "objects": {"functions": [], "tools": [], "skills": [], "models": [], "controls": []},
        "extensions": {},
    }


def record_in_backup(backup: dict, obj: Found, ext_key: str, removed: bool) -> None:
    entry = dict(obj.payload)
    entry["extension"] = ext_key
    entry["role"] = obj.role
    entry["removed"] = removed
    backup["objects"][obj.kind].append(entry)
    backup["extensions"].setdefault(ext_key, {"objects": 0})["objects"] += 1


def write_backup(backup: dict, directory: pathlib.Path) -> pathlib.Path:
    """Write the backup owner-only, and never over an earlier one.

    The file holds decrypted valves, which can carry provider API keys, so it is created
    with 0600 rather than the process umask. Two runs inside the same second would share
    a filename, and the second would silently destroy the first run's only record.
    """
    directory.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    for suffix in ("", *(f"-{n}" for n in range(2, 100))):
        path = directory / f"owui-uninstall-backup-{stamp}{suffix}.json"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(backup, indent=2, sort_keys=False) + "\n")
        return path
    raise OSError(f"could not find an unused backup name in {directory}")


# --------------------------------------------------------------------------- removal


def plan_removals(det: Detection, selected: list[str], keep_config: bool,
                  remove_preset: bool) -> tuple[list[Found], list[Found]]:
    """Split the selected extensions' objects into (to remove, to keep)."""
    remove: list[Found] = []
    keep: list[Found] = []
    wanted = set(selected)
    # Kind order matters: sliders go before the filter that feeds them, so no window
    # exists where a slider can send `thinking_level` to a provider untranslated.
    for kind in ("controls", "functions", "tools", "skills", "models"):
        for ext in EXTENSIONS:
            if ext.key not in wanted:
                continue
            for obj in det.found[ext.key][kind]:
                if obj.payload.get("optional"):
                    # A leftover from an older install: only --remove-preset touches it.
                    (remove if remove_preset else keep).append(obj)
                elif obj.role == "config" and keep_config:
                    keep.append(obj)
                else:
                    remove.append(obj)
    return remove, keep


def remove_object(api, siblings: dict, obj: Found, dry_run: bool) -> tuple[bool, str]:
    """Delete one object. Returns (removed, note)."""
    if obj.kind == "controls":
        return remove_control(api, siblings["thinking-slider"], obj, dry_run)

    if obj.kind == "functions":
        path = f"/api/v1/functions/id/{urllib.parse.quote(obj.ident, safe='')}/delete"
    elif obj.kind == "tools":
        path = f"/api/v1/tools/id/{urllib.parse.quote(obj.ident, safe='')}/delete"
    elif obj.kind == "skills":
        path = f"/api/v1/skills/id/{urllib.parse.quote(obj.ident, safe='')}/delete"
    elif obj.kind == "models":
        path = "/api/v1/models/model/delete"
    else:  # pragma: no cover - guarded by the registry
        return False, f"unknown kind {obj.kind}"

    if obj.kind == "models" and obj.payload.get("write_access") is False:
        # Deleting it would need no write grant, but the backup would then hold an empty
        # prompt: the host blanks `params` for a caller without write access. Hoisted above
        # the dry-run return so a dry run reports the same refusal the real run would.
        note = "configuration not readable (no write access); remove it in Workspace > Models"
        return False, (f"would refuse: {note}" if dry_run else note)
    if dry_run:
        return True, "would be deleted"
    if obj.kind == "models":
        ok, detail = post_quiet(api, path, {"id": obj.ident})
        return (ok, "deleted" if ok else f"refused — {detail} (not an admin, or the record belongs to someone else)")
    ok, detail, status = delete_quiet(api, path)
    if ok:
        return True, detail or "deleted"
    if status in (401, 403):
        return False, f"refused — {detail} (delete it in the admin panel instead)"
    return False, detail


def remove_control(api, slider, obj: Found, dry_run: bool) -> tuple[bool, str]:
    """Detach one `thinking` control, mirroring the installer's own removal path.

    Only a real 404 counts as "already gone". A record the credential may not read is a
    failure, because the caller keeps the filter whenever a slider fails: an unreadable
    record is exactly the case where deleting the filter would leave a slider sending
    `thinking_level` to a provider untranslated.
    """
    path = "/api/v1/models/model?id=" + urllib.parse.quote(obj.ident, safe="")
    try:
        record = api.get(path)
    except ApiError as exc:
        if exc.status == 404:
            return True, "gone already"
        if exc.status in (401, 403):
            return False, ("this credential may not read the model record, so the slider cannot be "
                           "removed here; delete it in Workspace > Models")
        raise
    if not isinstance(record, dict) or record.get("id") != obj.ident:
        return True, "gone already"
    if not slider._writable(record):
        return False, "no write access to this model; remove the slider in Workspace > Models"
    controls = dict((record.get("params") or {}).get("model_controls") or {})
    if not slider.is_ours(controls.get(slider.CONTROL_KEY)):
        return True, "changed since detection; left as it is"
    if dry_run:
        return True, "would be removed"
    controls.pop(slider.CONTROL_KEY)
    params = dict(record.get("params") or {})
    params["model_controls"] = controls
    ok, detail = post_quiet(api, "/api/v1/models/model/update", slider.model_form(record, params))
    return ok, "removed" if ok else f"refused — {detail}"


# --------------------------------------------------------------------------- restore


def restore_backup(api, siblings: dict, backup: dict) -> int:
    """Recreate whatever an uninstall removed, leaving anything present alone."""
    failures = 0
    objects = backup.get("objects") or {}
    slider = siblings["thinking-slider"]

    for entry in objects.get("functions") or []:
        ident = entry.get("id")
        if not ident:
            continue
        if get_optional(api, f"/api/v1/functions/id/{urllib.parse.quote(ident, safe='')}"):
            report_line("function", "present", ident)
            continue
        if not (entry.get("content") or "").strip():
            # An empty plugin is worse than an absent one: the backup holds no source, so
            # the restore cannot rebuild it. Skip it the way an unreadable model is refused.
            report_line("function", "skipped", ident,
                        "(the backup holds no source; restore would be partial)")
            failures += 1
            continue
        body = {"id": ident, "name": entry.get("name") or ident,
                "content": entry.get("content") or "", "meta": entry.get("meta") or {}}
        if not post_quiet(api, "/api/v1/functions/create", body)[0]:
            report_line("function", "failed", ident, "(create refused)")
            failures += 1
            continue
        state = get_optional(api, f"/api/v1/functions/id/{urllib.parse.quote(ident, safe='')}") or {}
        if (state.get("is_active", True) is not False) != (entry.get("is_active", True) is not False):
            post_quiet(api, f"/api/v1/functions/id/{urllib.parse.quote(ident, safe='')}/toggle", {})
        if bool(entry.get("is_global")) and not state.get("is_global"):
            post_quiet(api, f"/api/v1/functions/id/{urllib.parse.quote(ident, safe='')}/toggle/global", {})
        valves = entry.get("valves") or {}
        if valves:
            if not post_quiet(api, f"/api/v1/functions/id/{urllib.parse.quote(ident, safe='')}/valves/update",
                              valves)[0]:
                report_line("function", "created", ident, "(valves could not be restored)")
                failures += 1
            else:
                report_line("function", "created", ident, f"({len(valves)} valves restored)")
        else:
            report_line("function", "created", ident)

    for entry in objects.get("tools") or []:
        ident = entry.get("id")
        if not ident:
            continue
        path = f"/api/v1/tools/id/{urllib.parse.quote(ident, safe='')}"
        if get_optional(api, path):
            report_line("tool", "present", ident)
            continue
        if not (entry.get("content") or "").strip():
            # An empty plugin is worse than an absent one: the backup holds no source, so
            # the restore cannot rebuild it. Skip it the way an unreadable model is refused.
            report_line("tool", "skipped", ident,
                        "(the backup holds no source; restore would be partial)")
            failures += 1
            continue
        body = {"id": ident, "name": entry.get("name") or ident, "content": entry.get("content") or "",
                "meta": entry.get("meta") or {},
                "access_grants": entry.get("access_grants") or []}
        if not post_quiet(api, "/api/v1/tools/create", body)[0]:
            report_line("tool", "failed", ident, "(create refused)")
            failures += 1
            continue
        state = get_optional(api, path) or {}
        problems = []
        if entry.get("is_active") is False and state.get("is_active", True) is not False:
            if not post_quiet(api, f"{path}/toggle", {})[0]:
                problems.append("could not disable it")
        valves = entry.get("valves") or {}
        if not valves:
            pass
        elif post_quiet(api, f"{path}/valves/update", valves)[0]:
            report_line("tool", "created", ident, f"({len(valves)} valves restored)")
        else:
            problems.append("its valves could not be restored")
        if problems:
            report_line("tool", "created", ident, "(" + "; ".join(problems) + ")")
            failures += 1
        elif not valves:
            report_line("tool", "created", ident)

    for entry in objects.get("skills") or []:
        ident = entry.get("id")
        if not ident:
            continue
        if get_optional(api, f"/api/v1/skills/id/{urllib.parse.quote(ident, safe='')}"):
            report_line("skill", "present", ident)
            continue
        files = entry.get("files") or []
        if not files:
            report_line("skill", "failed", ident, "(the backup holds no file contents)")
            failures += 1
            continue
        body = {"id": ident, "name": entry.get("name") or ident,
                "description": entry.get("description") or "", "meta": entry.get("meta") or {},
                "files": files, "is_active": entry.get("is_active", True)}
        if entry.get("access_grants"):
            # SkillForm takes the grants on create, so sharing survives the round trip.
            body["access_grants"] = entry["access_grants"]
        if post_quiet(api, "/api/v1/skills/create", body)[0]:
            report_line("skill", "created", ident, f"({len(files)} files)")
        else:
            report_line("skill", "failed", ident, "(create refused)")
            failures += 1

    for entry in objects.get("models") or []:
        ident = entry.get("id")
        if not ident:
            continue
        try:
            existing = api.get("/api/v1/models/model?id=" + urllib.parse.quote(ident, safe=""))
        except ApiError as exc:
            if exc.status != 404:
                # Present but unreadable is not absent: creating it would be a duplicate.
                report_line("model", "failed", ident,
                            f"(already there but this credential may not read it, HTTP {exc.status})")
                failures += 1
                continue
            existing = None
        if isinstance(existing, dict) and existing.get("id") == ident:
            report_line("model", "present", ident)
            continue
        body = {"id": ident, "base_model_id": entry.get("base_model_id"),
                "name": entry.get("name") or ident, "meta": entry.get("meta") or {},
                "params": entry.get("params") or {},
                "access_grants": entry.get("access_grants") or [],
                "is_active": entry.get("is_active", True)}  # write_access stays local
        if post_quiet(api, "/api/v1/models/create", body)[0]:
            report_line("model", "created", ident)
        else:
            report_line("model", "failed", ident, "(create refused)")
            failures += 1

    for entry in objects.get("controls") or []:
        model_id = entry.get("model_id")
        key = entry.get("key") or slider.CONTROL_KEY
        control = entry.get("control")
        if not model_id or not isinstance(control, dict):
            continue
        try:
            record = api.get("/api/v1/models/model?id=" + urllib.parse.quote(model_id, safe=""))
        except ApiError as exc:
            if exc.status == 404:
                report_line("control", "failed", model_id,
                            "(no workspace record to hold it; create the model, then re-run --restore)")
                failures += 1
                continue
            raise
        if not isinstance(record, dict) or record.get("id") != model_id:
            report_line("control", "failed", model_id,
                        "(no workspace record to hold it; create the model, then re-run --restore)")
            failures += 1
            continue
        controls = dict((record.get("params") or {}).get("model_controls") or {})
        if key in controls:
            report_line("control", "present", model_id, f"(`{key}`)")
            continue
        if not slider._writable(record):
            report_line("control", "skipped", model_id, "(no write access)")
            failures += 1
            continue
        controls[key] = control
        params = dict(record.get("params") or {})
        params["model_controls"] = controls
        if post_quiet(api, "/api/v1/models/model/update", slider.model_form(record, params))[0]:
            report_line("control", "created", model_id, f"(`{key}`)")
        else:
            report_line("control", "failed", model_id, "(update refused)")
            failures += 1

    return failures


def remove_controls(api, siblings: dict, remove: list[Found], dry_run: bool = False,
                    prefix: str = ""):
    """Detach every selected slider.

    Returns (failure count or None, filter that must be kept or None).
    """
    controls = [obj for obj in remove if obj.kind == "controls"]
    if not controls:
        return None, None
    failed = 0
    for obj in controls:
        ok, note = remove_object(api, siblings, obj, dry_run)
        if not ok:
            failed += 1
        report_line("control", note, obj.ident)
    if not failed:
        return 0, None
    # The filter that feeds the sliders, by the sibling's own id (prefixed once here) —
    # an exact match, so a third-party `my_thinking_slider_filter` is never mistaken for it.
    filter_id = f"{prefix}{siblings['thinking-slider'].FILTER_ID}"
    kept = next((obj for obj in remove
                 if obj.kind == "functions" and obj.ident == filter_id), None)
    if kept is not None:
        report_line("function", "kept", kept.ident,
                    f"({failed} slider(s) could not be removed)")
    return failed, kept


def execute(api, siblings: dict, remove: list[Found], dry_run: bool, prefix: str = "") -> tuple[int, int]:
    """Run a whole removal in the safe order, reporting each object.

    Returns (failures, control_failures): the second is what keeps the filter that feeds
    the sliders, so the dry-run summary can tell a slider failure from a model refusal.
    """
    control_failures, kept = remove_controls(api, siblings, remove,
                                             dry_run=dry_run, prefix=prefix)
    failures = control_failures or 0
    for obj in remove:
        if obj.kind == "controls" or obj is kept:
            continue
        ok, note = remove_object(api, siblings, obj, dry_run=dry_run)
        if not ok:
            failures += 1
        report_line(obj.kind[:-1], note, obj.ident)
    return failures, control_failures or 0


def report_line(kind: str, state: str, ident: str, extra: str = "") -> None:
    print(f"  {kind:<9}{state:<18}{ident}{(' ' + extra) if extra else ''}")


# --------------------------------------------------------------------------- cli


def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default=None,
                    help="or set OPENWEBUI_URL (env or .env). Default http://localhost:8080")
    ap.add_argument("--ca-bundle", default=None,
                    help="PEM bundle to trust in addition to Python's CA store, e.g. "
                         "/etc/ssl/certs/ca-certificates.crt. Also OPENWEBUI_CA_BUNDLE / SSL_CERT_FILE")
    ap.add_argument("--insecure", action="store_true",
                    help="skip TLS verification (self-signed instance on a trusted network; last resort)")
    ap.add_argument("--email", default=None, help="admin email (not needed with --token)")
    ap.add_argument("--password", default=None,
                    help="or set OPENWEBUI_PASSWORD / you will be prompted (not needed with --token)")
    ap.add_argument("--token", default=None,
                    help="admin JWT or API key (`sk-...`); or set OPENWEBUI_TOKEN. Skips sign-in entirely.")
    ap.add_argument("--print-api-key", action="store_true",
                    help="after signing in, create/rotate the admin API key and print it")
    ap.add_argument("--name", default=None, help="name for a newly signed-up admin account")
    ap.add_argument("--signup", action="store_true", help="create the account if sign-in fails")

    ap.add_argument("--extensions-root", default=None, metavar="DIR",
                    help="the collection checkout holding the four extension folders "
                         "(default: the directory this script lives in)")

    scope = ap.add_mutually_exclusive_group()
    scope.add_argument("--list", action="store_true",
                       help="detect and print what is installed, then exit without changing anything")
    scope.add_argument("--all", action="store_true", help="uninstall every detected extension")
    scope.add_argument("--select", default=None, metavar="SEL",
                       help="comma-separated numbers (1,3), ranges (2-4) or extension names")
    scope.add_argument("--restore", default=None, metavar="FILE",
                       help="recreate whatever the named backup file holds; removes nothing")

    config = ap.add_mutually_exclusive_group()
    config.add_argument("--keep-config", dest="keep_config", action="store_true", default=None,
                        help="keep the editable configuration (the `visualize` skill, the agent models) "
                             "[default]")
    config.add_argument("--remove-config", dest="keep_config", action="store_false",
                        help="delete that configuration as well")

    ap.add_argument("--remove-preset", action="store_true",
                    help="also delete the `inline-visualizer` model preset an older visualizer "
                         "installer left behind")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and change nothing")
    ap.add_argument("--yes", "-y", action="store_true", help="do not ask for confirmation")
    ap.add_argument("--backup-dir", default=None, metavar="DIR",
                    help="where to write the JSON backup (default: the working directory)")
    ap.add_argument("--no-backup", action="store_true", help="do not write a backup")
    ap.add_argument("--id-prefix", default="", metavar="PREFIX",
                    help="the prefix used when the extension was installed with one (lowercase, digits, `_`)")
    args = ap.parse_args(argv)
    if args.restore and args.dry_run:
        ap.error("--restore creates objects, so it cannot be combined with --dry-run")
    return ap, args


def resolve_credential_layers(canonical, root: pathlib.Path):
    """CLI > environment > .env, with every extension's `.env` as the last layer."""
    files = [pathlib.Path.cwd() / ".env", root / ".env"]
    files += [root / dirname / ".env" for dirname in EXTENSION_DIRS.values()]
    merged: dict[str, str] = {}
    for path in files:
        for key, value in canonical.load_dotenv(path).items():
            merged.setdefault(key, value)
    return merged


def authenticate(ap, args, canonical, root: pathlib.Path):
    """Resolve credentials and hand off to the canonical installer's auth block."""
    dotenv = resolve_credential_layers(canonical, root)
    if not args.base_url:
        args.base_url = canonical.setting(dotenv, "base_url") or "http://localhost:8080"
    if not args.ca_bundle:
        args.ca_bundle = canonical.setting(dotenv, "ca_bundle")

    def layer(source):
        return {name: canonical._first(canonical.ENV_KEYS[name], source)
                for name in ("token", "email", "password")}

    cli = {"token": args.token, "email": args.email, "password": args.password}
    mode, token, email, password = canonical.choose_credential(
        cli, layer(os.environ), layer(dotenv))
    # The line above intentionally mirrors the installers: CLI, then environment, then .env.
    if mode is None:
        ap.error("pass --token (a JWT or an API key), or --email (and --password). Both, and the URL,\n"
                 "may come from .env: OPENWEBUI_TOKEN / JWT, OPENWEBUI_URL, OPENWEBUI_EMAIL.")
    args.token, args.email, args.password = token, email, password
    if not args.token and not args.email:
        ap.error("--password needs --email (or OPENWEBUI_EMAIL)")

    return canonical.authenticate(ap, args)


def main(argv=None) -> int:
    """Entry point. An unexpected ApiError anywhere in the run ends as a one-line
    failure, not a traceback — the same shape the rest of the script reports."""
    ap, args = parse_args(argv)
    try:
        return _main(ap, args)
    except ApiError as exc:
        detail = http_detail(exc)
        print(f"  failed: HTTP {exc.status} {detail}".rstrip())
        return 1


def _main(ap, args) -> int:
    root = pathlib.Path(args.extensions_root).expanduser().resolve() if args.extensions_root else ROOT

    if args.id_prefix and not re.fullmatch(r"[a-z0-9_]+", args.id_prefix):
        ap.error("--id-prefix may only contain lowercase letters, digits and `_`")

    siblings = load_siblings(root)
    check_registry(siblings)
    canonical = siblings["subagents"]

    # Validate the backup before touching the network: a wrong path or a foreign file
    # should fail in a second, not after a sign-in.
    restore_path = pathlib.Path(args.restore).expanduser() if args.restore else None
    backup_to_restore = load_backup(restore_path) if restore_path else None

    try:
        api = authenticate(ap, args, canonical, root)
    except SystemExit:
        raise
    except Exception as exc:  # the canonical block exits with SystemExit for user errors
        raise SystemExit(f"\n{exc}") from None

    prefix = args.id_prefix

    if backup_to_restore is not None:
        return run_restore(api, siblings, backup_to_restore, restore_path, prefix)

    det = detect(api, siblings, prefix)
    print_detection(det)

    if args.list:
        return 0

    installed = det.installed()
    if not installed:
        return 0

    if args.all:
        selected = [e.key for e in installed]
    elif args.select is not None:
        try:
            selected = parse_selection(args.select, installed)
        except SelectionError as exc:
            raise SystemExit(f"\n--select: {exc}") from None
    elif sys.stdin.isatty():
        picked = interactive_select(det)
        if picked is None:
            print("Nothing to do.")
            return 0
        selected = picked
    else:
        raise SystemExit(
            "\nNo selection: stdin is not a terminal. Pass --select (e.g. --select 1,3), --all,\n"
            "or --list to see what is there."
        )

    if not selected:
        print("No extension selected. Nothing to do.")
        return 0

    if args.keep_config is None:
        if sys.stdin.isatty() and not args.yes:
            keep_config = interactive_keep_config(det, selected)
        else:
            keep_config = True
            print("Configuration objects are kept (pass --remove-config to delete them too).")
    else:
        keep_config = args.keep_config

    remove, keep = plan_removals(det, selected, keep_config, args.remove_preset)
    plan_all = list(remove) + list(keep)   # the plan as shown, for the closing notes

    say("")
    say("Plan:")
    if not remove:
        say("  nothing to remove")
    for obj in remove:
        say(f"  remove  {describe_object(obj)}")
    for obj in keep:
        reason = "leftover preset; pass --remove-preset" if obj.payload.get("optional") else "configuration kept"
        say(f"  keep    {describe_object(obj)}   ({reason})")
    say("")

    if args.dry_run:
        say("Uninstalling:")
        problems, control_failures = execute(api, siblings, remove, dry_run=True, prefix=prefix)
        say("")
        say("Dry run: nothing was deleted and no backup was written.")
        if problems:
            if control_failures:
                say(f"This run would finish with {problems} failure(s): an object it cannot remove keeps "
                    "the filter it feeds.")
            else:
                say(f"This run would finish with {problems} failure(s) (listed above).")
            return 1
        return 0

    if remove and not args.yes:
        if not sys.stdin.isatty():
            raise SystemExit("\nRefusing to delete without confirmation. Pass --yes (or --dry-run).")
        try:
            answer = input(f"Delete {len(remove)} object(s)? [y/N]: ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes"):
            print("Nothing was deleted.")
            return 0

    say("Uninstalling:")

    # The backup is written before the first delete, and a write failure stops the run.
    # What the file protects is the state of the instance *right now*: a Ctrl-C, a killed
    # terminal or a server that dies mid-run must never leave the objects gone with no
    # record of them. `removed` therefore means "in this plan", not "already deleted" —
    # and restore skips whatever turns out to still be present.
    backup_path = None
    if args.no_backup:
        say("  (no backup: --no-backup)")
    elif remove or keep:
        backup = new_backup(det, keep_config, prefix)
        planned = {(obj.kind, obj.ident) for obj in remove}
        for key in selected:
            for obj in det.objects(key):
                record_in_backup(backup, obj, key, (obj.kind, obj.ident) in planned)
        directory = (pathlib.Path(args.backup_dir).expanduser() if args.backup_dir
                     else pathlib.Path.cwd())
        try:
            backup_path = write_backup(backup, directory)
        except OSError as exc:
            if remove:
                say(f"  could not write the backup to {directory} ({exc}); nothing was deleted.")
                say("  fix --backup-dir, or pass --no-backup to delete without a backup.")
                return 1
        if backup_path is not None:
            say(f"  backup written to {backup_path}")
            say(f"  restore it with: python {shlex.quote(sys.argv[0])} --restore "
                f"{shlex.quote(str(backup_path))}")
            say("  (credentials are required: pass --token/--email, or set OPENWEBUI_TOKEN / "
                "OPENWEBUI_EMAIL, or a .env — the backup does not carry them)")
            say("")

    # Sliders go first, and a slider that cannot be removed keeps its filter: the two
    # are one unit, and the installer's own uninstall refuses to split them.
    failures, _ = execute(api, siblings, remove, dry_run=False, prefix=prefix)
    say("")

    if keep:
        say("Kept (configuration): " + ", ".join(obj.ident for obj in keep))

    notes = []
    blackhole_ids = {prefix + i for i in EXTENSIONS_BY_KEY["blackhole"].functions}
    if any(obj.kind == "functions" and obj.ident in blackhole_ids for obj in remove):
        notes.append("Blackhole's ledger tables (blackhole_ledger_entry, blackhole_state, blackhole_config)\n"
                     "  stay in the database and are not reachable over the API; drop them if you want them gone.")
    sub_ids = {prefix + i for i in EXTENSIONS_BY_KEY["subagents"].tools + EXTENSIONS_BY_KEY["subagents"].functions}
    if any(obj.kind in ("tools", "functions") and obj.ident in sub_ids for obj in plan_all):
        notes.append("The Subagents installer may have turned Open WebUI's built-in subagents off; this\n"
                     "  script cannot tell and leaves the setting alone. Check Admin Panel -> Settings ->\n"
                     "  Subagents, or GET " + api.base + "/api/v1/configs/subagents and POST it back with\n"
                     "  ENABLE_SUBAGENTS: true.")
    if notes:
        say("")
        for note in notes:
            say(f"Note: {note}")

    say("")
    if failures:
        say(f"Finished with {failures} failure(s) (listed above). Re-run to retry them.")
        return 1
    say("Done.")
    return 0


def load_backup(path: pathlib.Path) -> dict:
    """Read and validate a backup file — before any network call, so a typo fails fast."""
    if not path.is_file():
        raise SystemExit(f"\n{path} does not exist.")
    try:
        backup = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"\n{path} is not a readable backup: {exc}") from None
    if not isinstance(backup, dict) or backup.get("format") != BACKUP_FORMAT:
        found = backup.get("format") if isinstance(backup, dict) else type(backup).__name__
        raise SystemExit(f"\n{path} is not a backup written by this script (format: {found!r}).")
    if backup.get("version", 0) > BACKUP_VERSION:
        raise SystemExit(f"\n{path} was written by a newer version of this script "
                         f"(backup version {backup.get('version')}).")
    return backup


def run_restore(api, siblings: dict, backup: dict, path: pathlib.Path, prefix: str) -> int:
    if (backup.get("id_prefix") or "") != prefix:
        taken = backup.get("id_prefix") or ""
        print(f"  note: the backup was taken with --id-prefix {taken!r}, this run uses {prefix!r}; "
              f"a restore recreates exactly the ids stored in the backup, so --id-prefix does not rewrite them.")
    if backup.get("base_url") and backup["base_url"].rstrip("/") != api.base.rstrip("/"):
        print(f"  note: the backup came from {backup['base_url']}, not {api.base}. Restoring here "
              "anyway; models and guards it names must exist on this instance too.")
    print(f"Restoring from {path} (taken {backup.get('created_at') or 'unknown'} "
          f"from {backup.get('base_url') or 'unknown'}):")
    failures = restore_backup(api, siblings, backup)
    print("")
    if failures:
        print(f"Finished with {failures} failure(s) (listed above).")
        return 1
    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
