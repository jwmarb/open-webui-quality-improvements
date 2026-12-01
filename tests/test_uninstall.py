#!/usr/bin/env python
"""Offline tests for uninstall.py, against an in-process fake Open WebUI.

The fake sits at the `api` seam: `FakeApi` is the canonical installer's `Api` with the
socket replaced, keeping tools, functions, skills and models in memory and answering the
way the host does where it matters to the uninstaller (exports, per-id reads, 401 for an
unknown function, DELETE routes, valves, workspace records with `write_access`). Every
call is recorded, so a test can assert both the exact payloads and the order.

  python tests/test_uninstall.py
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import os
import pathlib
import shlex
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent


def load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


inst = load("owui_uninstall", ROOT / "uninstall.py")

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -> {detail}"))


def expect_raises(kind, fn, needle: str, name: str) -> None:
    try:
        fn()
    except kind as exc:
        check(needle.lower() in str(exc).lower(), name, str(exc)[:200])
    else:
        check(False, name, f"no {kind.__name__} raised")


def expect_argparse_error(fn, needle: str, name: str) -> None:
    """argparse writes its complaint to stderr and exits 2."""
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            fn()
    except SystemExit as exc:
        check(exc.code == 2 and needle.lower() in err.getvalue().lower(), name,
              f"code={exc.code} stderr={err.getvalue()[:200]}")
    else:
        check(False, name, "no SystemExit raised")


def expect_exit(fn, needle: str, name: str) -> None:
    try:
        fn()
    except SystemExit as exc:
        check(needle.lower() in str(exc).lower(), name, str(exc)[:240])
    else:
        check(False, name, "no SystemExit raised")


# --------------------------------------------------------------------------- fixtures

ADMIN_JWT = "jwt.admin.token"
ADMIN_KEY = "sk-admin"
FAKE_URL = "http://localhost.fake"


def grant(principal_id="*", permission="read", resource="x"):
    return {"id": f"g-{principal_id}-{permission}", "resource_type": "model", "resource_id": resource,
            "principal_type": "user", "principal_id": principal_id, "permission": permission,
            "created_at": 1}


def a_tool(ident, name=None, active=True, valves=None, content=None):
    return {"id": ident, "name": name or ident, "content": content or f"# {ident}\nclass Tools:\n    pass\n",
            "meta": {"description": f"{ident} description"}, "specs": [],
            "access_grants": [grant()], "is_active": active,
            "_valves": valves or {}}


#: The host derives a function's `type` from the class its module defines
#: (`utils/plugin.py`: Action -> 'action', Event -> 'event', Filter -> 'filter'), so the
#: fake derives it the same way instead of forcing one type on everything.
FUNCTION_CLASS = {"filter": "Filter", "action": "Action", "event": "Event"}


def function_type(content: str) -> str:
    for kind, marker in (("event", "class Event"), ("action", "class Action"),
                         ("filter", "class Filter")):
        if marker in content:
            return kind
    return "filter"


def a_function(ident, name=None, active=True, is_global=True, valves=None, content=None,
               kind="filter"):
    return {"id": ident, "name": name or ident, "type": kind,
            "content": content or f"# {ident}\nclass {FUNCTION_CLASS[kind]}:\n    pass\n",
            "meta": {"description": f"{ident} description"}, "valves": valves or {},
            "is_active": active, "is_global": is_global}


def a_skill(ident, name=None, files=None, grants=None):
    files = files or [{"path": "SKILL.md", "content": f"---\nname: {ident}\n---\nbody\n"},
                      {"path": "references/a.md", "content": "alpha\n"}]
    return {"id": ident, "name": name or ident, "description": f"{ident} description",
            "meta": {}, "files": files, "is_active": True,
            "_grants": grants if grants is not None else [grant("someone-else", "read")]}


def a_model(ident, base_model_id="qwen3.8-27b", meta=None, params=None):
    return {"id": ident, "base_model_id": base_model_id, "name": f"Model {ident}",
            "meta": meta or {"description": "an agent"}, "params": params or {"system": "prompt"},
            "access_grants": [grant()], "is_active": True}


def thinking_control():
    return {"label": "Thinking", "display": "slider", "description": "How much the model reasons.",
            "options": {"off": {"label": "Off", "params": {"thinking_level": 0}},
                        "max": {"label": "Max", "params": {"thinking_level": 100}}},
            "default": "off"}


class State:
    """One fake instance. `seed_all()` is every extension installed on 0.13.3."""

    def __init__(self, host: str = "0.13.3"):
        self.host = host
        self.tools: dict[str, dict] = {}
        self.functions: dict[str, dict] = {}
        self.skills: dict[str, dict] = {}
        self.models: dict[str, dict] = {}
        self.served: list[str] = ["qwen3.8-27b", "another-model"]
        self.calls: list[tuple[str, str, object]] = []
        self.no_export = False          # make the export routes 403, forcing per-id probes
        self.readonly_models: set[str] = set()
        #: records whose per-id GET answers 401: the admin can see them in /models/base
        #: (which ignores per-record access) but may not read or write them.
        self.unreadable_models: set[str] = set()
        #: the host omits `write_access` from the per-id view (some versions do).
        self.no_write_access_field = False
        #: skills whose per-id read answers 401 while the export still lists them: the
        #: grants are then unknowable, which is not the same as "not shared".
        self.unreadable_skills: set[str] = set()
        self.on_first_delete = None      # called just before the first deleting call
        self.base_urls: list[str] = []
        #: the per-id skill view omits `files`, forcing the long-way read.
        self.no_files_in_view = False

    # -- seeding
    def seed_all(self):
        self.tools["inline_visualizer"] = a_tool(
            "inline_visualizer", "Inline Visualizer",
            valves={"enabled": True, "tool_ids": "inline_visualizer"})
        self.functions["inline_visualizer_filter"] = a_function(
            "inline_visualizer_filter", "Inline Visualizer (every model)",
            valves={"enabled": True, "inject_skill": True})
        self.skills["visualize"] = a_skill("visualize", "Visualize")

        self.tools["subagents"] = a_tool(
            "subagents", "Subagents",
            valves={"model": "qwen3.8-27b", "max_runs": 4})
        self.functions["subagents_global"] = a_function(
            "subagents_global", "Subagents (every model)", valves={"enabled": True})
        for name in ("healthcheck", "researcher", "reviewer", "worker"):
            self.models[f"subagent-{name}"] = a_model(f"subagent-{name}")

        self.tools["blackhole_recall"] = a_tool("blackhole_recall", "Blackhole Recall")
        for ident, name in (("blackhole_filter", "Blackhole"),
                            ("blackhole_action", "Blackhole Actions"),
                            ("blackhole_event", "Blackhole Events")):
            kind = {"blackhole_action": "action", "blackhole_event": "event"}.get(ident, "filter")
            self.functions[ident] = a_function(ident, name, is_global=kind != "event", kind=kind,
                                               valves={"compact_after_tokens": 24000} if ident == "blackhole_filter" else {})

        self.functions["thinking_slider_filter"] = a_function(
            "thinking_slider_filter", "Thinking Slider", valves={"debug": False})
        self.models["qwen3.8-27b"] = a_model(
            "qwen3.8-27b", base_model_id=None,
            meta={"description": "served model"},
            params={"model_controls": {"thinking": thinking_control()},
                    "system": "you are helpful"})
        self.models["another-model"] = a_model("another-model", base_model_id=None, meta={}, params={})
        # Something that is not ours and must survive any run.
        self.tools["someone_elses"] = a_tool("someone_elses", "Other Tool")
        return self

    # -- views
    def writes(self):
        return [c for c in self.calls if c[0] != "GET" and not c[1].startswith("/api/v1/auths")]

    def deletes(self):
        return [c for c in self.calls if c[0] == "DELETE" or c[1] == "/api/v1/models/model/delete"]

    def paths(self):
        return [c[1] for c in self.calls]


#: The host's exception class, bound in `fake_instance` to the canonical module's own.
#: Deliberately NOT an attribute of FakeApi: the real `Api` has no `ApiError` attribute,
#: and a fake that offers one hides exactly the bug that shipped once.
HOST_ERROR: type[Exception] = RuntimeError


class FakeApi:
    """The canonical `Api` surface, answered from a State. No sockets."""

    def __init__(self, state, base_url=FAKE_URL, token=None, ssl_context=None):
        self.state = state
        self.base = base_url.rstrip("/")
        self.token = token
        self.ssl_context = ssl_context
        state.base_urls.append(base_url)

    # -- plumbing
    def call(self, method, path, body=None):
        s = self.state
        s.calls.append((method, path, copy.deepcopy(body)))
        if path == "/api/v1/auths/signin":
            if body == {"email": "admin@x", "password": "pw"}:
                return {"token": ADMIN_JWT, "email": "admin@x", "role": "admin"}
            raise HOST_ERROR(400, method, path, "bad credentials")
        if path == "/api/v1/auths/signup":
            return {"token": ADMIN_JWT, "email": body.get("email"), "role": "admin"}
        if path == "/api/v1/auths/":
            if self.token == ADMIN_JWT:
                return {"email": "admin@x", "role": "admin"}
            if self.token == ADMIN_KEY:
                raise HOST_ERROR(403, method, path, "A human session is required.")
            raise HOST_ERROR(401, method, path, "invalid token")
        if self.token not in (ADMIN_JWT, ADMIN_KEY):
            raise HOST_ERROR(401, method, path, "forbidden")
        return self._route(method, path, body)

    def _route(self, method, path, body):
        s = self.state
        E = HOST_ERROR
        if s.on_first_delete and (method == "DELETE" or path == "/api/v1/models/model/delete"):
            hook, s.on_first_delete = s.on_first_delete, None
            hook()
        if path == "/api/v1/users/?page=1":
            return {"users": []}

        # ---- exports (the one-call read path)
        if path in ("/api/v1/tools/export", "/api/v1/functions/export?include_valves=true",
                    "/api/v1/skills/export") or path.startswith("/api/v1/models/export?"):
            if s.no_export:
                raise E(403, method, path, "export permission required")
            if path == "/api/v1/tools/export":
                return [self._tool_view(t) for t in s.tools.values()]
            if path.startswith("/api/v1/functions/export"):
                return [copy.deepcopy(f) for f in s.functions.values()]
            if path == "/api/v1/skills/export":
                return [{k: copy.deepcopy(v) for k, v in sk.items() if k != "_grants"}
                        for sk in s.skills.values()]
            wanted = [part.split("=", 1)[1] for part in path.split("?", 1)[1].split("&")
                      if part.startswith("ids=")]
            return [copy.deepcopy(m) for m in s.models.values() if m["id"] in wanted]

        # ---- workspace records
        if path == "/api/models":
            return {"data": [{"id": ident} for ident in s.served]}
        if path == "/api/v1/models/base":
            # ModelResponse: full params, and no `write_access` (that is a per-id field).
            return [copy.deepcopy(m) for m in s.models.values() if not m.get("base_model_id")]
        if path.startswith("/api/v1/models/model?"):
            ident = path.split("=", 1)[1]
            model = s.models.get(ident)
            if not model:
                raise E(404, method, path, "not found")
            if ident in s.unreadable_models:
                raise E(401, method, path, "ACCESS_PROHIBITED")
            return self._model_view(model)
        if path == "/api/v1/models/model/update":
            model = s.models.get(body["id"])
            if not model:
                raise E(401, method, path, "not found")
            if body["id"] in s.readonly_models | s.unreadable_models:
                raise E(401, method, path, "no write access")
            model["params"] = copy.deepcopy(body.get("params") or {})
            model["meta"] = copy.deepcopy(body.get("meta") or {})
            model["name"] = body.get("name") or model["name"]
            return self._model_view(model)
        if path == "/api/v1/models/model/delete":
            if body["id"] not in s.models:
                raise E(401, method, path, "not found")
            del s.models[body["id"]]
            return True
        if path == "/api/v1/models/create":
            if body["id"] in s.models:
                raise E(401, method, path, "taken")
            s.models[body["id"]] = {**copy.deepcopy(body), "access_grants": [
                grant(g.get("principal_id"), g.get("permission"), body["id"])
                for g in body.get("access_grants") or []]}
            return copy.deepcopy(s.models[body["id"]])

        # ---- tools
        if path == "/api/v1/tools/create":
            s.tools[body["id"]] = {**copy.deepcopy(body), "specs": [], "is_active": True,
                                   "_valves": {}}
            return self._tool_view(s.tools[body["id"]])
        if path.startswith("/api/v1/tools/id/"):
            return self._by_id(s.tools, "tool", method, path, body)
        # ---- functions
        if path == "/api/v1/functions/create":
            # The host loads the module and takes the type from the class it defines.
            s.functions[body["id"]] = {**copy.deepcopy(body),
                                       "type": function_type(body.get("content") or ""),
                                       "is_active": False, "is_global": False, "valves": {}}
            return copy.deepcopy(s.functions[body["id"]])
        if path.startswith("/api/v1/functions/id/"):
            return self._by_id(s.functions, "function", method, path, body)
        # ---- skills
        if path == "/api/v1/skills/create":
            s.skills[body["id"]] = {**copy.deepcopy(body), "files": body.get("files") or [],
                                    "_grants": body.get("access_grants") or []}
            return copy.deepcopy(s.skills[body["id"]])
        if path.startswith("/api/v1/skills/id/"):
            return self._by_id(s.skills, "skill", method, path, body)
        raise E(404, method, path, f"no route {method} {path}")

    # -- object routes
    def _by_id(self, table, kind, method, path, body):
        E = HOST_ERROR
        prefix = f"/api/v1/{kind}s/id/"
        ident, _, action = path[len(prefix):].partition("/")
        if ident not in table:
            raise E(404 if not action else 401, method, path, "not found")
        record = table[ident]
        if not action:
            if kind == "tool":
                return self._tool_view(record)
            if kind == "skill":
                if ident in self.state.unreadable_skills:
                    raise E(401, method, path, "ACCESS_PROHIBITED")
                view = {k: copy.deepcopy(v) for k, v in record.items() if k != "_grants"}
                if self.state.no_files_in_view:
                    view.pop("files", None)
                view["access_grants"] = copy.deepcopy(record.get("_grants") or [])
                view["write_access"] = True
                return view
            return copy.deepcopy(record)
        if action == "delete" and method == "DELETE":
            del table[ident]
            return True
        if action == "valves":
            if kind == "function":
                return copy.deepcopy(record.get("valves") or {})
            return copy.deepcopy(record.get("_valves") or {})
        if action == "valves/update" and method == "POST":
            if kind == "function":
                if not isinstance(record.get("valves"), dict):
                    raise E(400, method, path, "no Valves")
                record["valves"] = copy.deepcopy(body)
            else:
                record["_valves"] = copy.deepcopy(body)
            return copy.deepcopy(body)
        if action == "toggle":
            if kind == "function":
                record["is_active"] = not record.get("is_active")
            else:
                record["is_active"] = not record.get("is_active", True)
            return copy.deepcopy(record)
        if action == "toggle/global":
            record["is_global"] = not record.get("is_global")
            return copy.deepcopy(record)
        if action == "files":
            return {"version_id": "v1",
                    "files": [{"path": f["path"]} for f in record.get("files") or []]}
        if action.startswith("files/content"):
            wanted = action.split("path=", 1)[1].split("&", 1)[0]
            wanted = wanted.replace("%2F", "/")
            for item in record.get("files") or []:
                if item["path"] == wanted:
                    # Mirror the canonical client: strip, then parse if it happens to be JSON.
                    raw = item["content"]
                    if isinstance(raw, str):
                        raw = raw.strip()
                        try:
                            return json.loads(raw)
                        except ValueError:
                            return raw
                    return raw
            raise E(404, method, path, "file not found")
        raise E(404, method, path, f"no route {method} {path}")

    # -- views
    def _tool_view(self, tool):
        return {k: copy.deepcopy(v) for k, v in tool.items() if k != "_valves"}

    def _model_view(self, model):
        view = copy.deepcopy(model)
        writable = model["id"] not in self.state.readonly_models
        if not self.state.no_write_access_field:
            view["write_access"] = writable
        if not writable:
            view["params"] = {}
        return view

    # -- convenience the uninstaller uses
    def get(self, path):
        return self.call("GET", path)

    def get_or_none(self, path, absent=(404,)):
        try:
            return self.call("GET", path)
        except HOST_ERROR as exc:
            if exc.status in absent:
                return None
            raise

    def post(self, path, body):
        return self.call("POST", path, body)

    def delete(self, path):
        return self.call("DELETE", path)


@contextlib.contextmanager
def fake_instance(host="0.13.3", seed=True, no_export=False):
    """Drive uninstall.main in-process with the canonical module's Api swapped out."""
    state = State(host=host)
    if seed:
        state.seed_all()
    state.no_export = no_export

    siblings = inst.load_siblings(ROOT)
    canonical = siblings["subagents"]
    # The exception class must be the one the canonical module catches, so bind it from
    # the very module instance this run will use (a second import makes a second class).
    global HOST_ERROR
    HOST_ERROR = canonical.ApiError
    real_api = canonical.Api
    real_loader = inst.load_siblings
    canonical.Api = lambda base_url, token=None, ssl_context=None: FakeApi(
        state, base_url, token=token, ssl_context=ssl_context)
    inst.load_siblings = lambda root: siblings
    try:
        yield state
    finally:
        canonical.Api = real_api
        inst.load_siblings = real_loader


class Tty(io.StringIO):
    """Stdin that claims to be a terminal, holding the answers to type."""

    def isatty(self) -> bool:
        return True


@contextlib.contextmanager
def stdin(*lines, tty=False):
    """Replace sys.stdin for one run so nothing can block on a real terminal."""
    saved = sys.stdin
    sys.stdin = Tty("\n".join(lines) + "\n") if tty else io.StringIO("")
    try:
        yield
    finally:
        sys.stdin = saved


def run(*args):
    """Run uninstall.main from an empty cwd (no stray .env), with a silent stdin."""
    out = io.StringIO()
    argv = ["--base-url", FAKE_URL, "--token", ADMIN_JWT, *args]
    cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as empty, stdin():
        os.chdir(empty)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                try:
                    code = inst.main(argv)
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else 1
                    out.write(str(exc.code) if not isinstance(exc.code, int) else "")
        finally:
            os.chdir(cwd)
    return code, out.getvalue()


def run_in(directory, *args, answers=(), tty=False):
    out = io.StringIO()
    argv = ["--base-url", FAKE_URL, "--token", ADMIN_JWT, *args]
    cwd = os.getcwd()
    os.chdir(directory)
    try:
        with stdin(*answers, tty=tty), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = inst.main(argv)
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
                out.write(str(exc.code) if not isinstance(exc.code, int) else "")
    finally:
        os.chdir(cwd)
    return code, out.getvalue()


def run_raw(directory, *args):
    """Like run_in, but a SystemExit propagates (so expect_exit sees it)."""
    argv = ["--base-url", FAKE_URL, "--token", ADMIN_JWT, *args]
    cwd = os.getcwd()
    os.chdir(directory)
    try:
        with stdin(), contextlib.redirect_stdout(io.StringIO()):
            return inst.main(argv)
    finally:
        os.chdir(cwd)


def backups_in(directory):
    return sorted(pathlib.Path(directory).glob("owui-uninstall-backup-*.json"))


# --------------------------------------------------------------------------- suites


def test_sibling_imports_are_inert():
    """Importing an installer must not touch the filesystem or the network."""
    import socket

    writes = []
    real_open = open

    def guard_open(file, mode="r", *a, **kw):
        if any(flag in mode for flag in ("w", "a", "+")) and not str(file).endswith(".pyc"):
            writes.append(str(file))
        return real_open(file, mode, *a, **kw)

    real_socket = socket.socket

    def guard_socket(*a, **kw):
        raise AssertionError("a sibling installer opened a socket at import time")

    socket.socket = guard_socket
    import builtins
    builtins.open = guard_open
    try:
        siblings = inst.load_siblings(ROOT)
    finally:
        socket.socket = real_socket
        builtins.open = real_open
    check(set(siblings) == set(inst.EXTENSION_DIRS), "every extension folder imports")
    check(writes == [], "importing the installers writes no files", str(writes[:3]))
    inst.check_registry(siblings)
    check(True, "the registry matches the four installers")


def test_registry_detects_drift():
    siblings = inst.load_siblings(ROOT)
    siblings["blackhole"].FILTER_ID = "blackhole_filter_renamed"
    expect_exit(lambda: inst.check_registry(siblings), "blackhole_filter",
                "a renamed installer resource fails the registry check")
    siblings = inst.load_siblings(ROOT)
    siblings["subagents"].AGENT_NAMES = ("healthcheck", "researcher", "reviewer", "worker", "extra")
    expect_exit(lambda: inst.check_registry(siblings), "the uninstaller's list lacks",
                "an agent added to the installer is caught")
    siblings = inst.load_siblings(ROOT)
    siblings["subagents"].AGENT_NAMES = ("worker",)
    expect_exit(lambda: inst.check_registry(siblings), "no longer declares",
                "an agent the uninstaller still lists is caught")


def test_detection_finds_everything():
    with fake_instance() as state:
        code, out = run("--list")
    check(code == 0, "--list exits 0")
    check("Inline Visualizer" in out and "Subagents" in out and "Blackhole" in out
          and "Thinking Slider" in out, "all four extensions are reported", out[:400])
    check("partial" not in out, "a full install is not called partial", out[:400])
    check("someone_elses" in out, "a foreign plugin is listed as untouched", out[:800])
    check(state.deletes() == [], "--list deletes nothing", str(state.deletes()[:3]))
    check(all(c[0] == "GET" for c in state.writes()), "--list makes no writes", str(state.writes()[:3]))


def test_detection_of_a_single_extension():
    with fake_instance(seed=False) as state:
        state.tools["subagents"] = a_tool("subagents")
        state.functions["subagents_global"] = a_function("subagents_global")
        for name in ("healthcheck", "researcher", "reviewer", "worker"):
            state.models[f"subagent-{name}"] = a_model(f"subagent-{name}")
        code, out = run("--list")
    check(code == 0, "single-extension instance exits 0")
    check("Subagents" in out and "Blackhole" not in out, "only the installed extension is listed", out[:600])


def test_detection_flags_a_partial_install():
    with fake_instance(seed=False) as state:
        state.tools["inline_visualizer"] = a_tool("inline_visualizer")
        code, out = run("--list")
    check("(partial)" in out, "a tool without its filter/skill is partial", out[:600])


def test_detection_sees_a_disabled_tool():
    with fake_instance(seed=False) as state:
        state.tools["subagents"] = a_tool("subagents", active=False)
        code, out = run("--list")
    check("Subagents" in out, "a tool an admin switched off is still detected", out[:600])


def test_detection_falls_back_without_export():
    with fake_instance(no_export=True):
        code, out = run("--list")
    check(code == 0, "per-id fallback still exits 0")
    check("Subagents" in out and "Blackhole" in out, "detection survives a refused export", out[:800])
    check("cannot read the export endpoint" in out, "the fallback is explained", out[:1200])


def test_controls_are_detected_and_foreign_controls_left():
    with fake_instance() as state:
        state.models["another-model"]["params"]["model_controls"] = {
            "thinking": {"label": "Mine", "options": {"x": {"params": {"temperature": 1}}}}}
        code, out = run("--list")
    # Not `"thinking" in out`: that word is already in the extension blurb, so it would
    # pass with no control claimed at all. Assert the line the picker actually prints.
    check("model qwen3.8-27b  \u2192 `thinking` control" in out,
          "the installer's own control is claimed", out[:900])
    check("model another-model  \u2192 `thinking` control" not in out,
          "the admin's own control is left alone", out[:900])
    check(state.writes() == [], "control scanning writes nothing")


def test_selection_parsing():
    exts = list(inst.EXTENSIONS)
    check(inst.parse_selection("1,3", exts) == ["inline-visualizer", "blackhole"], "numbers")
    check(inst.parse_selection("2-3", exts) == ["subagents", "blackhole"], "a range")
    check(inst.parse_selection("3-1", exts) == ["inline-visualizer", "subagents", "blackhole"],
          "a reversed range is normalised")
    check(inst.parse_selection("a", exts) == [e.key for e in exts], "a = all")
    check(inst.parse_selection("n", exts) == [], "n = none")
    check(inst.parse_selection("subagents, blackhole", exts) == ["subagents", "blackhole"], "names")
    check(inst.parse_selection("1,1,2", exts) == ["inline-visualizer", "subagents"], "duplicates collapse")
    expect_raises(inst.SelectionError, lambda: inst.parse_selection("9", exts), "out of range",
                  "a number out of range is refused")
    expect_raises(inst.SelectionError, lambda: inst.parse_selection("xyz", exts), "not a number",
                  "junk is refused")


def test_dry_run_changes_nothing():
    with fake_instance() as state:
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, "--all", "--remove-config", "--dry-run")
            files = backups_in(tmp)
    check(code == 0, "--dry-run exits 0")
    check("would be deleted" in out or "would be removed" in out, "the plan is printed", out[:600])
    check(state.deletes() == [], "--dry-run deletes nothing", str(state.deletes()[:3]))
    check(files == [], "--dry-run writes no backup", str(files))
    check("Dry run" in out, "dry-run says so")


def test_a_dry_run_reports_what_it_could_not_do():
    """A dry run that hides a failure teaches the operator to trust a broken run."""
    with fake_instance() as state:
        state.unreadable_models.add("qwen3.8-27b")
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, "--select", "thinking-slider", "--dry-run")
            files = backups_in(tmp)
    check(code == 1, "a dry run that would fail exits 1", out[-500:])
    check("would finish with 1 failure" in out, "and says how many", out[-500:])
    check("keeps the filter it feeds" in out,
          "and says the filter is kept, because a slider failed", out[-500:])
    check(state.writes() == [] and files == [], "still changing nothing", str(state.writes()[:3]))

    # The models case: a record the credential may not write must be reported as a
    # would-refuse, not as "would be deleted", so the dry run matches the real run.
    with fake_instance() as state:
        state.readonly_models = {"subagent-worker"}
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, "--select", "subagents", "--remove-config", "--dry-run")
            files = backups_in(tmp)
    check(code == 1, "a dry run over an unreadable model exits 1", out[-500:])
    check("would refuse: configuration not readable" in out,
          "and says the model would be refused", out[-500:])
    check(not any("subagent-worker" in ln and "would be deleted" in ln for ln in out.splitlines()),
          "the refused model is not reported as deletable", out[-500:])
    check("keeps the filter it feeds" not in out,
          "and does not claim a filter is kept, because no slider failed", out[-500:])
    check("would finish with 1 failure" in out, "and still says how many", out[-500:])
    check(state.writes() == [] and files == [], "still changing nothing", str(state.writes()[:3]))


def test_restore_refuses_dry_run():
    expect_argparse_error(lambda: inst.parse_args(["--restore", "b.json", "--dry-run"]),
                          "--restore", "--restore with --dry-run is refused")


def test_keep_config_preserves_the_skill_and_agents():
    with fake_instance() as state:
        state.calls.clear()
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, "--select", "1,2", "--yes")
            files = backups_in(tmp)
            backup = json.loads(files[0].read_text()) if files else {}
    check(code == 0, "uninstall exits 0")
    check("visualize" in state.skills, "the skill is kept", str(list(state.skills)))
    check(all(f"subagent-{n}" in state.models for n in ("worker", "reviewer")),
          "the agent models are kept", str(list(state.models)))
    check("inline_visualizer_filter" not in state.functions, "the visualizer filter is deleted")
    check("subagents" not in state.tools, "the subagents tool is deleted")
    check(len(files) == 1, "one backup is written", str(files))
    kinds = backup.get("objects", {})
    kept = [o["id"] for o in kinds.get("skills", []) + kinds.get("models", []) if not o["removed"]]
    check("visualize" in kept and "subagent-worker" in kept, "kept objects are marked in the backup", str(kept))
    entries = {o["id"]: o for o in kinds.get("functions", []) + kinds.get("tools", [])}
    check(entries.get("inline_visualizer_filter", {}).get("content", "").startswith("# inline_visualizer_filter"),
          "the backup holds the plugin source")
    check(entries.get("inline_visualizer_filter", {}).get("valves") == {"enabled": True, "inject_skill": True},
          "the backup holds the filter's valves", str(entries.get("inline_visualizer_filter")))
    check(entries.get("inline_visualizer", {}).get("valves", {}).get("tool_ids") == "inline_visualizer",
          "the backup holds the tool's valves")


def test_remove_config_deletes_everything_selected():
    with fake_instance() as state:
        state.calls.clear()
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, "--select", "inline-visualizer", "--remove-config", "--yes")
            files = backups_in(tmp)
    check(code == 0, "--remove-config exits 0")
    check("visualize" not in state.skills, "the skill is deleted")
    check("inline_visualizer" not in state.tools, "the tool is deleted")
    check("inline_visualizer_filter" not in state.functions, "the filter is deleted")
    check("subagents" in state.tools, "an unselected extension is untouched")
    check(len(files) == 1, "a backup is still written")


def test_a_slider_this_credential_cannot_read_keeps_the_filter():
    """The pair must never split: an unreadable record is a failure, not "already gone"."""
    with fake_instance() as state:
        state.unreadable_models.add("qwen3.8-27b")
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, "--select", "thinking-slider", "--yes")
    check(code == 1, "the run exits 1", out[-500:])
    check("thinking_slider_filter" in state.functions, "the filter is kept", str(list(state.functions)))
    check("model_controls" in state.models["qwen3.8-27b"]["params"],
          "and the slider is left where it is")
    check("gone already" not in out, "an unreadable record is not mistaken for a missing one", out[-600:])


def test_a_slider_on_a_base_derived_record_is_found():
    """A record that acquired a base model after the slider was attached is still a
    candidate: the installer pops its own slider from exactly such a record."""
    with fake_instance() as state:
        state.served.append("subagent-worker")
        state.models["subagent-worker"]["base_model_id"] = "qwen3.8-27b"
        state.models["subagent-worker"]["params"]["model_controls"] = {"thinking": thinking_control()}
        code, out = run("--list")
    check(code == 0, "--list exits 0", out[-300:])
    check("model subagent-worker  \u2192 `thinking` control" in out,
          "the slider on the base-derived record is detected", out[:900])


def test_the_preset_needs_its_own_flag():
    with fake_instance(seed=False) as state:
        state.tools["inline_visualizer"] = a_tool("inline_visualizer")
        state.functions["inline_visualizer_filter"] = a_function("inline_visualizer_filter")
        state.skills["visualize"] = a_skill("visualize")
        state.models["inline-visualizer"] = a_model("inline-visualizer", base_model_id=None)
        run("--select", "inline-visualizer", "--yes")
        kept = "inline-visualizer" in state.models
    check(kept, "the leftover preset survives without --remove-preset")
    with fake_instance(seed=False) as state:
        state.tools["inline_visualizer"] = a_tool("inline_visualizer")
        state.models["inline-visualizer"] = a_model("inline-visualizer", base_model_id=None)
        run("--select", "inline-visualizer", "--yes", "--remove-preset")
        gone = "inline-visualizer" not in state.models
    check(gone, "--remove-preset deletes it")


def test_sliders_go_before_the_filter():
    with fake_instance() as state:
        state.calls.clear()
        run("--select", "thinking-slider", "--yes")
    order = [c[1] for c in state.calls if c[1].endswith(("/model/update", "/delete"))
             or c[1] == "/api/v1/models/model/delete"]
    control_at = next((i for i, p in enumerate(order) if p.endswith("/model/update")), None)
    filter_at = next((i for i, p in enumerate(order) if "thinking_slider_filter/delete" in p), None)
    check(control_at is not None, "the slider is detached", str(order[:6]))
    check(filter_at is not None, "the filter is deleted", str(order[:6]))
    check(control_at < filter_at, "the slider is detached before the filter is deleted", str(order[:6]))
    check("another-model" not in json.dumps([c[2] for c in state.calls if c[1].endswith("/model/update")]),
          "a model without a slider is never rewritten")


def test_a_slider_that_cannot_be_removed_keeps_the_filter():
    with fake_instance() as state:
        state.readonly_models = {"qwen3.8-27b"}
        state.calls.clear()
        code, out = run("--select", "thinking-slider", "--yes")
        filter_kept = "thinking_slider_filter" in state.functions
    check(code == 1, "the run exits 1 on a slider failure", out[-400:])
    check(filter_kept, "the filter is kept when a slider could not be removed", out[-600:])
    check("could not be removed" in out, "the reason is reported", out[-600:])


def test_foreign_objects_survive():
    with fake_instance() as state:
        run("--all", "--remove-config", "--yes")
    check("someone_elses" in state.tools, "a foreign tool is never deleted")
    check(set(state.tools) == {"someone_elses"}, "everything else is deleted", str(list(state.tools)))


def test_the_backup_exists_before_the_first_delete():
    """The file protects the instance as it is *now*: a Ctrl-C or a dead server must never
    leave the objects gone with no record of them."""
    with fake_instance() as state:
        with tempfile.TemporaryDirectory() as tmp:
            seen: dict = {}

            def at_first_delete():
                seen["files"] = backups_in(tmp)

            state.on_first_delete = at_first_delete
            code, out = run_in(tmp, "--all", "--remove-config", "--yes")
            files = backups_in(tmp)
    check(code == 0, "the run exits 0", out[-400:])
    check(len(seen.get("files") or []) == 1,
          "the backup is already on disk when the first delete is sent",
          str(seen.get("files")))
    check(len(files) == 1, "and exactly one backup is written", str(files))


def test_a_backup_that_cannot_be_written_deletes_nothing():
    with fake_instance() as state:
        with tempfile.TemporaryDirectory() as tmp:
            blocker = pathlib.Path(tmp) / "not-a-directory"
            blocker.write_text("in the way")
            code, out = run_in(tmp, "--all", "--remove-config", "--yes",
                               "--backup-dir", str(blocker))
    check(code == 1, "a write failure exits 1", out[-400:])
    check(state.deletes() == [], "nothing is deleted", str(state.deletes()[:3]))
    check("nothing was deleted" in out, "and says so", out[-400:])
    check("blackhole_filter" in state.functions and "subagents" in state.tools,
          "the instance is untouched", str(list(state.functions)))


def test_backup_and_restore_round_trip():
    with fake_instance() as state:
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, "--all", "--remove-config", "--yes")
            files = backups_in(tmp)
            check(len(files) == 1, "a backup file is written")
            before = json.loads(files[0].read_text())
            check(before["format"] == inst.BACKUP_FORMAT, "the backup is tagged with its format")
            check(before["version"] == inst.BACKUP_VERSION, "the backup carries a version")
            check(len(before["objects"]["controls"]) == 1, "the slider definition is in the backup")

            code, out = run_in(tmp, "--restore", str(files[0]))
            check(code == 0, "--restore exits 0", out[-600:])
            check("subagents" in state.tools, "the tool is back")
            check("inline_visualizer_filter" in state.functions, "the filter is back")
            check(state.functions["inline_visualizer_filter"]["is_global"] is True,
                  "the filter is global again")
            # `is not None` cannot fail: the fake's create always installs `valves: {}`.
            check(state.functions["inline_visualizer_filter"].get("valves")
                  == {"enabled": True, "inject_skill": True},
                  "the filter's valves came back, with their values",
                  str(state.functions.get("inline_visualizer_filter", {}).get("valves")))
            check(state.functions["blackhole_action"]["type"] == "action"
                  and state.functions["blackhole_event"]["type"] == "event",
                  "action and event keep their type on a round trip",
                  str({k: v.get("type") for k, v in state.functions.items()}))
            check("visualize" in state.skills, "the skill is back")
            check(len(state.skills["visualize"]["files"]) == 2, "the skill's files came back",
                  str(state.skills.get("visualize")))
            check("subagent-worker" in state.models, "the agent models are back")
            check("model_controls" in state.models["qwen3.8-27b"]["params"],
                  "the slider is back on the served model")


def test_restore_never_overwrites():
    with fake_instance() as state:
        with tempfile.TemporaryDirectory() as tmp:
            run_in(tmp, "--select", "subagents", "--remove-config", "--yes")
            files = backups_in(tmp)
            state.tools["subagents"] = a_tool("subagents", content="# hand written\n")
            code, out = run_in(tmp, "--restore", str(files[0]))
    check(code == 0, "restore over an existing object exits 0", out[-400:])
    check(state.tools["subagents"]["content"] == "# hand written\n",
          "an existing object is not overwritten", state.tools["subagents"]["content"][:60])
    check("present" in out, "the existing object is reported as present", out[-600:])


def test_restore_rejects_a_foreign_file():
    with fake_instance():
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "not-a-backup.json"
            path.write_text('{"hello": "world"}')
            expect_exit(lambda: run_raw(tmp, "--restore", str(path)), "not a backup",
                        "a foreign JSON file is refused")
            path.write_text(json.dumps({"format": inst.BACKUP_FORMAT, "version": 99}))
            expect_exit(lambda: run_raw(tmp, "--restore", str(path)), "newer version",
                        "a newer backup format is refused")


def test_no_backup_flag():
    with fake_instance():
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, "--select", "blackhole", "--yes", "--no-backup")
            files = backups_in(tmp)
    check(code == 0, "--no-backup exits 0")
    check(files == [], "--no-backup writes no file", str(files))


def test_non_tty_needs_an_explicit_selection():
    with fake_instance():
        code, out = run()
    check(code != 0, "no selection on a non-tty fails")
    check("No selection" in out, "and says how to give one", out[-500:])


def test_confirmation_is_required_without_yes():
    with fake_instance() as state:
        code, out = run("--all")
    check(code != 0, "a non-tty run without --yes refuses")
    check("Refusing to delete" in out, "and explains why", out[-400:])
    check(state.deletes() == [], "nothing was deleted", str(state.deletes()[:3]))


def test_prefix_is_honoured():
    with fake_instance(seed=False) as state:
        state.tools["t_subagents"] = a_tool("t_subagents")
        state.functions["t_subagents_global"] = a_function("t_subagents_global")
        for name in ("healthcheck", "researcher", "reviewer", "worker"):
            state.models[f"t_subagent-{name}"] = a_model(f"t_subagent-{name}")
        code, out = run("--list", "--id-prefix", "t_")
    check("Subagents" in out, "a prefixed install is detected", out[:600])

    with fake_instance(seed=False) as state:
        state.tools["t_subagents"] = a_tool("t_subagents")
        state.functions["t_subagents_global"] = a_function("t_subagents_global")
        code, out = run("--select", "subagents", "--yes", "--id-prefix", "t_", "--no-backup")
        gone = "t_subagents" not in state.tools and "t_subagents_global" not in state.functions
    check(gone, "a prefixed install is removed by its prefixed ids", out[-400:])


def test_api_key_authentication():
    with fake_instance():
        out = io.StringIO()
        argv = ["--base-url", FAKE_URL, "--token", ADMIN_KEY, "--list"]
        with contextlib.redirect_stdout(out):
            code = inst.main(argv)
    check(code == 0 and "Subagents" in out.getvalue(), "an API key works", out.getvalue()[:300])


def test_cli_flags_are_consistent():
    ap, args = inst.parse_args(["--base-url", "https://x", "--select", "1"])
    check(args.select == "1" and args.base_url == "https://x", "parse_args returns (parser, args)")
    expect_argparse_error(lambda: inst.parse_args(["--all", "--list"]), "not allowed",
                          "--all and --list are mutually exclusive")
    expect_argparse_error(lambda: inst.parse_args(["--keep-config", "--remove-config"]), "not allowed",
                          "--keep-config and --remove-config are mutually exclusive")


def main() -> int:
    suites = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    for suite in suites:
        print(f"\n=== {suite.__name__}")
        suite()
    failed = [r for r in results if not r[0]]
    print("")
    print(f"{len(results) - len(failed)} passed, {len(failed)} failed")
    for _, name, detail in failed:
        print(f"  FAILED: {name}" + (f"  -> {detail}" if detail else ""))
    return 1 if failed else 0




def test_interactive_selection_and_config_question():
    """A terminal gets numbered choices, then the keep-configuration question."""
    with fake_instance() as state:
        state.calls.clear()
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, answers=("2", "n", "y"), tty=True)
            files = backups_in(tmp)
    check(code == 0, "an interactive run exits 0", out[-500:])
    check("1)" in out and "Numbers (1,3" in out, "the picker lists numbered extensions", out[:900])
    check("Keep this configuration?" in out, "the configuration question is asked", out[:1400])
    check("visualize" in state.skills, "answering n keeps the skill", str(list(state.skills)))
    check("subagents" not in state.tools, "the selected extension is removed")
    check("inline_visualizer" in state.tools, "an unselected extension is untouched")
    check(len(files) == 1, "an interactive run still writes a backup")


def test_interactive_quit_deletes_nothing():
    with fake_instance() as state:
        state.calls.clear()
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, answers=("q",), tty=True)
    check(code == 0, "quitting exits 0")
    check("Nothing to do" in out, "quitting says so", out[-400:])
    check(state.deletes() == [], "quitting deletes nothing", str(state.deletes()[:3]))


def test_interactive_rejects_junk_then_accepts():
    with fake_instance() as state:
        state.calls.clear()
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, answers=("not-a-number", "1", "y", "y"), tty=True)
    check("not a number" in out, "junk is rejected with a reason", out[:1200])
    check("inline_visualizer" not in state.tools, "the retry then works")


def test_interactive_answers_keep_by_default():
    """An empty answer to the configuration question keeps it."""
    with fake_instance() as state:
        with tempfile.TemporaryDirectory() as tmp:
            run_in(tmp, answers=("1", "", "y"), tty=True)
    check("visualize" in state.skills, "the default answer keeps the configuration",
          str(list(state.skills)))


def test_grants_are_sent_in_their_plain_shape():
    """An export carries full grant records; a create form takes three fields."""
    grants = [{"id": "g1", "resource_type": "tool", "resource_id": "x", "principal_type": "user",
               "principal_id": "*", "permission": "read", "created_at": 1}]
    check(inst.plain_grants(grants) == [{"principal_type": "user", "principal_id": "*",
                                         "permission": "read"}],
          "grants are reduced to the three writable fields", str(inst.plain_grants(grants)))
    gaps: list[str] = []
    check(inst.plain_grants(None) == [], "an empty grant list does not raise")
    check(inst.plain_grants([{"junk": 1}], gaps, "tool subagents") == [],
          "a malformed row is dropped, not POSTed as all-None", str(inst.plain_grants([{"junk": 1}])))
    check(len(gaps) == 1 and "malformed" in gaps[0] and "tool subagents" in gaps[0],
          "and the drop is reported with the owning object", str(gaps))
    check(inst.plain_grants(["not-a-dict"], gaps, "tool subagents") == [], "a non-dict row is dropped too")
    check("tool subagents" in gaps[-1], "and the non-dict drop names the object too", str(gaps))


def test_a_gone_object_is_not_a_failure():
    """Deleting something that vanished since detection is a success, not an error."""
    with fake_instance():
        real_delete = FakeApi.delete

        def vanishing(api, path):
            if "blackhole_event" in path:
                api.call("DELETE", path)
                raise HOST_ERROR(404, "DELETE", path, "not found")
            return real_delete(api, path)

        FakeApi.delete = vanishing
        try:
            code, out = run("--select", "blackhole", "--yes", "--no-backup")
        finally:
            FakeApi.delete = real_delete
    check(code == 0, "a 404 on delete does not fail the run", out[-400:])
    check("gone already" in out, "it is reported as already gone", out[-600:])


def test_dry_run_on_an_absent_extension_says_nothing_to_remove():
    with fake_instance(seed=False):
        code, out = run("--list")
        check("No extension" in out, "an empty instance says so", out[:400])
        code, out = run("--all", "--dry-run")
    check(code == 0, "nothing installed exits 0")
    check("No extension" in out or "nothing to remove" in out, "and reports nothing to do", out[:400])


def test_backup_dir_is_honoured():
    with fake_instance():
        with tempfile.TemporaryDirectory() as tmp:
            where = pathlib.Path(tmp) / "backups"
            code, out = run_in(tmp, "--select", "blackhole", "--yes", "--backup-dir", str(where))
            files = backups_in(where)
            stray = backups_in(tmp)
    check(files and not stray, "the backup lands in --backup-dir", f"{files} {stray}")


def test_skill_files_are_read_the_long_way_without_export():
    """A credential that cannot export still gets the skill's files into the backup."""
    with fake_instance(no_export=True):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, "--select", "inline-visualizer", "--yes")
            files = backups_in(tmp)
            backup = json.loads(files[0].read_text()) if files else {}
    skills = backup.get("objects", {}).get("skills", [])
    check(code == 0, "the run exits 0", out[-400:])
    check(len(skills) == 1 and len(skills[0]["files"]) == 2,
          "both skill files are in the backup", str(skills))
    check(skills and skills[0]["files"][0]["content"].startswith("---"),
          "and their contents, not just their paths", str(skills))


def test_the_host_error_class_is_the_canonical_one():
    """`Api` has no `ApiError` attribute — the name must come from the module (a live 0.12.3
    run found this: the fake had offered the attribute and hidden it)."""
    siblings = inst.load_siblings(ROOT)
    check(inst.ApiError is siblings["subagents"].ApiError,
          "uninstall.ApiError is bound to the canonical class", str(inst.ApiError))
    check(not hasattr(siblings["subagents"].Api, "ApiError"),
          "the canonical Api really has no ApiError attribute (so the fake must not either)")
    check(not hasattr(FakeApi, "ApiError"), "the fake offers no ApiError attribute either")


def test_detection_never_exports_models():
    """0.12.3 answers 403 to a models export whose `ids` names a record that is absent, so
    workspace records are read one id at a time."""
    with fake_instance() as state:
        run("--list")
    exports = [p for p in state.paths() if p.startswith("/api/v1/models/export")]
    check(exports == [], "no models export is requested", str(exports[:3]))
    per_id = [p for p in state.paths() if p.startswith("/api/v1/models/model?id=")]
    check(len(per_id) >= 4, "each agent model is read by id", str(per_id[:5]))


def test_an_unreadable_model_record_is_not_deleted():
    """Deleting it would be possible, but the backup would hold an empty prompt."""
    with fake_instance() as state:
        state.readonly_models = {"subagent-worker"}
        code, out = run("--select", "subagents", "--remove-config", "--yes")
        kept = "subagent-worker" in state.models
        others = "subagent-reviewer" in state.models
    check(code == 1, "the run reports the refusal with exit 1", out[-400:])
    check(kept, "the record whose configuration is unreadable stays", out[-600:])
    check(not others, "the readable records are still removed", str(list(state.models)))
    check("configuration not readable" in out, "and says why", out[-600:])


def test_missing_plugin_source_is_reported():
    """A per-id fallback that cannot see the source must not pretend the backup is whole."""
    with fake_instance(no_export=True) as state:
        state.tools["subagents"]["content"] = ""
        code, out = run("--list")
    check("source not readable" in out, "an unreadable tool source is flagged", out[:900])


def test_an_absent_skill_is_not_reported_as_unreadable():
    """A skill answers 401 for both "no such skill" and "you may not see this one", so the
    export decides: when it answered, an absent skill is simply absent."""
    with fake_instance(seed=False) as state:
        state.tools["inline_visualizer"] = a_tool("inline_visualizer")
        code, out = run("--list")
    check(code == 0, "--list exits 0 without the skill", out[-300:])
    check("cannot be checked" not in out, "no unreadable-skill note for a skill that is not there",
          out[:1400])

    # A refused export *and* no per-id answer: the credential genuinely cannot tell, so it
    # says so. (With only the export refused, the per-id probe usually finds the skill and
    # there is nothing to warn about.)
    with fake_instance(seed=False, no_export=True) as state:
        state.tools["inline_visualizer"] = a_tool("inline_visualizer")
        code, out = run("--list")
    check("cannot be checked" in out and "t_visualize" not in out and "visualize" in out,
          "but a refused export does say the skill cannot be checked", out[:1600])


def test_restore_of_an_unreadable_present_model_is_a_failure():
    """Present-but-unreadable is not absent: creating it again would be a duplicate."""
    with fake_instance() as state:
        with tempfile.TemporaryDirectory() as tmp:
            run_in(tmp, "--select", "subagents", "--remove-config", "--yes")
            files = backups_in(tmp)
            # Put one record back by hand, then hide it from the credential.
            state.models["subagent-worker"] = a_model("subagent-worker")
            state.unreadable_models.add("subagent-worker")
            code, out = run_in(tmp, "--restore", str(files[0]))
    check(code == 1, "the restore exits 1", out[-500:])
    check("may not read it" in out, "and says the record exists but is unreadable", out[-600:])


def test_env_files_are_layered_without_overriding_the_cli():
    """CLI > environment > .env, and .env is read from the working directory, the collection
    root and each extension folder — the widest net of any script here, since an uninstall
    may run from anywhere."""
    siblings = inst.load_siblings(ROOT)
    canonical = siblings["subagents"]
    with tempfile.TemporaryDirectory() as tmp:
        # A .env in the working directory wins over the collection's own.
        pathlib.Path(tmp, ".env").write_text("OPENWEBUI_URL=http://from-cwd.invalid\nOPENWEBUI_TOKEN=tok-cwd\n")
        cwd = os.getcwd()
        os.chdir(tmp)
        try:
            merged = inst.resolve_credential_layers(canonical, ROOT)
        finally:
            os.chdir(cwd)
    check(merged.get("OPENWEBUI_URL") == "http://from-cwd.invalid",
          "the working directory's .env is the first layer", str(merged.get("OPENWEBUI_URL")))
    check(merged.get("OPENWEBUI_TOKEN") == "tok-cwd",
          "and its token is not overridden by a later layer", str(merged.get("OPENWEBUI_TOKEN")))


def test_a_newer_backup_is_refused():
    """Restoring a file from a future version could rebuild objects this code cannot read."""
    with fake_instance():
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp, "future.json")
            path.write_text(json.dumps({"format": inst.BACKUP_FORMAT,
                                        "version": inst.BACKUP_VERSION + 1, "objects": {}}))
            code, out = run_in(tmp, "--restore", str(path))
    check(code == 1, "a newer backup is refused with exit 1", out[-400:])
    check("newer version" in out, "and says why", out[-400:])


def test_restore_notes_a_prefix_mismatch():
    with fake_instance(seed=False) as state:
        state.tools["t_subagents"] = a_tool("t_subagents")
        state.functions["t_subagents_global"] = a_function("t_subagents_global")
        with tempfile.TemporaryDirectory() as tmp:
            run_in(tmp, "--select", "subagents", "--id-prefix", "t_", "--yes", "--no-backup")
            state.tools["t_subagents"] = a_tool("t_subagents")
            state.functions["t_subagents_global"] = a_function("t_subagents_global")
        with tempfile.TemporaryDirectory() as tmp:
            run_in(tmp, "--select", "subagents", "--id-prefix", "t_", "--yes")
            files = backups_in(tmp)
            saved = json.loads(files[0].read_text())
            saved["id_prefix"] = "x_"
            path = pathlib.Path(tmp, "mismatched.json")
            path.write_text(json.dumps(saved))
            code, out = run_in(tmp, "--restore", str(path))
    check("id-prefix" in out and "x_" in out, "a prefix mismatch is called out", out[-700:])
    check("recreates exactly the ids stored in the backup" in out,
          "and says the restore recreates the stored ids", out[-700:])
    check("does not rewrite them" in out,
          "and says --id-prefix does not rewrite them", out[-700:])
    check("Pass the same prefix" not in out,
          "the inert advice is gone", out[-700:])

    # The other direction: the backup has no prefix and the operator passed one.
    with fake_instance(seed=False) as state:
        state.tools["subagents"] = a_tool("subagents")
        state.functions["subagents_global"] = a_function("subagents_global")
        with tempfile.TemporaryDirectory() as tmp:
            run_in(tmp, "--select", "subagents", "--yes")
            files = backups_in(tmp)
            saved = json.loads(files[0].read_text())
            assert saved["id_prefix"] == "", str(saved)
            code, out = run_in(tmp, "--restore", str(files[0]), "--id-prefix", "t_")
    check("id-prefix" in out and "t_" in out,
          "a prefix mismatch is called out in the other direction", out[-700:])
    check("recreates exactly the ids stored in the backup" in out,
          "and says the restore recreates the stored ids", out[-700:])


def test_a_missing_write_access_field_is_not_a_refusal():
    """Only an explicit `write_access: false` means "do not delete": a host that omits the
    field entirely must not turn every agent model into a phantom failure."""
    with fake_instance() as state:
        state.no_write_access_field = True
        code, out = run("--select", "subagents", "--remove-config", "--yes", "--no-backup")
        left = [m for m in state.models if m.startswith("subagent-")]
    check(code == 0, "the run exits 0", out[-500:])
    check(left == [], "every agent model was deleted", str(left))


def test_a_shared_skill_stays_shared_after_a_round_trip():
    """`/skills/export` has the files but not the sharing; the per-id read has the grants,
    so a skill shared with someone must not come back private."""
    with fake_instance() as state:
        state.skills["visualize"]["_grants"] = [grant("someone-else", "read"),
                                                grant("*", "read")]
        with tempfile.TemporaryDirectory() as tmp:
            run_in(tmp, "--select", "inline-visualizer", "--remove-config", "--yes")
            files = backups_in(tmp)
            saved = json.loads(files[0].read_text())
            skill_entry = next(e for e in saved["objects"]["skills"] if e["id"] == "visualize")
            captured = [g["principal_id"] for g in skill_entry.get("access_grants") or []]
            run_in(tmp, "--restore", str(files[0]))
        restored = [g.get("principal_id") for g in state.skills["visualize"].get("_grants") or []]
    check(sorted(captured) == ["*", "someone-else"], "the grants are in the backup", str(captured))
    check(sorted(restored) == ["*", "someone-else"],
          "and come back on the recreated skill", str(restored))


def test_unreadable_skill_sharing_is_flagged():
    """With the per-id read refused there is no route that reveals the grants, so say so
    rather than quietly restoring the skill private."""
    with fake_instance() as state:
        state.unreadable_skills.add("visualize")
        code, out = run("--list")
    check(code == 0, "--list exits 0", out[-200:])
    check("sharing unknown" in out, "the blind spot is printed, not silent", out[:1400])

    with fake_instance() as state:
        code, out = run("--list")
    check("sharing unknown" not in out, "and is not printed when the grants were read", out[:1400])


def test_the_thinking_filter_id_is_pinned_in_one_place():
    siblings = inst.load_siblings(ROOT)
    ext = inst.EXTENSIONS_BY_KEY["thinking-slider"]
    check(ext.functions == (siblings["thinking-slider"].FILTER_ID,),
          "the registry names the sibling's own FILTER_ID", str(ext.functions))
    drifted = dict(siblings)
    fake_slider = type("M", (), {"FILTER_ID": "renamed_filter"})()
    drifted["thinking-slider"] = fake_slider
    expect_exit(lambda: inst.check_registry(drifted), "thinking",
                "a renamed filter id fails the registry check")
    check(hasattr(inst, "remove_controls") and not hasattr(inst, "THINKING_FILTER"),
          "no second copy of the id survives in the module")


def test_a_delete_refusal_is_reported_not_raised():
    """A 401 or 500 on a DELETE must be a per-object failure: it must not propagate,
    the loop must finish the remaining objects, and the run must exit non-zero."""
    for status in (401, 500):
        with fake_instance() as state:
            real_delete = FakeApi.delete

            def refusing(api, path, status=status):
                if "blackhole_filter" in path:
                    raise HOST_ERROR(status, "DELETE", path, "refused")
                return real_delete(api, path)

            FakeApi.delete = refusing
            try:
                code, out = run("--select", "blackhole", "--yes", "--no-backup")
            finally:
                FakeApi.delete = real_delete
        check(code == 1, f"a delete answering {status} exits non-zero", out[-400:])
        check(f"HTTP {status}" in out, f"a delete answering {status} is reported per object", out[-600:])
        check("blackhole_action" not in state.functions and "blackhole_event" not in state.functions,
              f"a delete answering {status} does not stop the remaining functions",
              str(list(state.functions)))
        check("blackhole_recall" not in state.tools,
              f"a delete answering {status} does not stop the remaining tools",
              str(list(state.tools)))


def test_a_delete_refusal_keys_off_the_status_not_the_body():
    """A 422 whose body mentions "401" must not get the 401/403 admin-panel advice."""
    with fake_instance():
        real_delete = FakeApi.delete

        def refusing(api, path):
            if "blackhole_filter" in path:
                raise HOST_ERROR(422, "DELETE", path, "body mentions 401 here")
            return real_delete(api, path)

        FakeApi.delete = refusing
        try:
            code, out = run("--select", "blackhole", "--yes", "--no-backup")
        finally:
            FakeApi.delete = real_delete
    check(code == 1, "the run exits 1", out[-400:])
    check("HTTP 422" in out, "the 422 is reported per object", out[-600:])
    check("delete it in the admin panel" not in out,
          "and does not get the 401/403 admin-panel advice", out[-600:])


def test_a_model_delete_refusal_reports_the_http_detail():
    """A model delete refusal must carry the HTTP detail, not just "refused"."""
    with fake_instance():
        real_post = FakeApi.post

        def refusing(api, path, body):
            if path == "/api/v1/models/model/delete":
                raise HOST_ERROR(403, "POST", path, "not an admin")
            return real_post(api, path, body)

        FakeApi.post = refusing
        try:
            code, out = run("--select", "subagents", "--remove-config", "--yes", "--no-backup")
        finally:
            FakeApi.post = real_post
    check(code == 1, "the run exits 1", out[-400:])
    check("HTTP 403" in out and "not an admin" in out,
          "the refusal carries the HTTP detail", out[-600:])


def test_a_control_update_refusal_reports_the_http_detail():
    """A control update refusal must carry the HTTP detail, not just "refused"."""
    with fake_instance():
        real_post = FakeApi.post

        def refusing(api, path, body):
            if path == "/api/v1/models/model/update":
                raise HOST_ERROR(403, "POST", path, "not an admin")
            return real_post(api, path, body)

        FakeApi.post = refusing
        try:
            code, out = run("--select", "thinking-slider", "--yes", "--no-backup")
        finally:
            FakeApi.post = real_post
    check(code == 1, "the run exits 1", out[-400:])
    check("HTTP 403" in out and "not an admin" in out,
          "the refusal carries the HTTP detail", out[-600:])


def test_a_json_skill_file_is_reported_as_a_gap():
    """The shared client parses a body that happens to be JSON, so a `references/*.json`
    arrives as a dict and must not be dropped silently."""
    with fake_instance(no_export=True) as state:
        state.no_files_in_view = True
        state.skills["visualize"]["files"] = [
            {"path": "references/data.json", "content": '{"a": 1}'}]
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, "--select", "inline-visualizer", "--yes")
            files = backups_in(tmp)
            backup = json.loads(files[0].read_text()) if files else {}
    skills = backup.get("objects", {}).get("skills", [])
    check("references/data.json" in out, "the gap names the file", out[:2000])
    check("not backed up" in out, "and says it was not backed up", out[:2000])
    check(skills and skills[0]["files"] == [],
          "the backup holds no entry for the file", str(skills))


def test_a_malformed_grant_row_is_reported_as_a_gap():
    """A malformed grant row is dropped, and the gap names the object that owned it."""
    with fake_instance() as state:
        state.tools["subagents"]["access_grants"] = [{"junk": 1}]
        state.models["subagent-worker"]["access_grants"] = [{"junk": 1}]
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, "--list")
    tool_lines = [ln for ln in out.splitlines() if "note: tool subagents" in ln]
    model_lines = [ln for ln in out.splitlines() if "note: model subagent-worker" in ln]
    check(tool_lines and "junk" in tool_lines[0],
          "the tool gap names the tool and the malformed row", out[:2000])
    check(model_lines and "junk" in model_lines[0],
          "the model gap names the model and the malformed row", out[:2000])


def test_kept_file_content_is_whitespace_stripped_by_the_client():
    """The shared client does `resp.read().decode().strip()` before parsing, so a kept
    file's content is stripped — documented behaviour, not an accident."""
    with fake_instance(no_export=True) as state:
        state.no_files_in_view = True
        state.skills["visualize"]["files"] = [
            {"path": "SKILL.md", "content": "  ---\nname: visualize\n---\nbody  \n"}]
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_in(tmp, "--select", "inline-visualizer", "--yes")
            files = backups_in(tmp)
            backup = json.loads(files[0].read_text()) if files else {}
    skills = backup.get("objects", {}).get("skills", [])
    check(skills and skills[0]["files"][0]["content"] == "---\nname: visualize\n---\nbody",
          "the content is stripped by the client", str(skills))


def test_restore_skips_a_plugin_whose_backup_holds_no_source():
    """An empty plugin is worse than an absent one: the backup holds no source, so the
    restore must skip it rather than recreate it empty."""
    with fake_instance() as state:
        with tempfile.TemporaryDirectory() as tmp:
            run_in(tmp, "--select", "blackhole", "--yes")
            files = backups_in(tmp)
            saved = json.loads(files[0].read_text())
            for entry in saved["objects"]["functions"]:
                if entry["id"] == "blackhole_filter":
                    entry["content"] = ""
            for entry in saved["objects"]["tools"]:
                if entry["id"] == "blackhole_recall":
                    entry["content"] = ""
            path = pathlib.Path(tmp, "blank.json")
            path.write_text(json.dumps(saved))
            code, out = run_in(tmp, "--restore", str(path))
    check(code == 1, "the restore exits 1", out[-500:])
    check("skipped" in out and "blackhole_filter" in out and "blackhole_recall" in out,
          "the empty function and tool are skipped", out[-700:])
    check("blackhole_filter" not in state.functions and "blackhole_recall" not in state.tools,
          "and are not recreated", str(list(state.functions) + list(state.tools)))
    check("blackhole_action" in state.functions, "the readable functions are recreated",
          str(list(state.functions)))


def test_an_unexpected_api_error_ends_as_a_one_line_failure():
    """A 500 from detect() must not traceback: the run ends as a one-line failure."""
    with fake_instance():
        real_get = FakeApi.get

        def boom(api, path):
            if path.startswith("/api/v1/tools/export"):
                raise HOST_ERROR(500, "GET", path, "internal error")
            return real_get(api, path)

        FakeApi.get = boom
        try:
            code, out = run("--list")
        finally:
            FakeApi.get = real_get
    check(code == 1, "the run exits 1", out[-400:])
    check("HTTP 500" in out and "internal error" in out, "and says why, on one line", out[-400:])
    check("Traceback" not in out, "no traceback", out[-400:])


def test_the_recovery_command_says_credentials_are_required_and_quotes_the_path():
    with fake_instance():
        with tempfile.TemporaryDirectory() as tmp:
            where = pathlib.Path(tmp, "dir with spaces")
            code, out = run_in(tmp, "--select", "blackhole", "--yes", "--backup-dir", str(where))
    check("credentials are required" in out, "the recovery line says credentials are needed",
          out[-600:])
    check("--restore '" in out, "and the path is quoted when it contains spaces", out[-600:])
    check(shlex.quote(sys.argv[0]) in out,
          "and the command names the script as given, not just its basename", out[-600:])


if __name__ == "__main__":
    raise SystemExit(main())
