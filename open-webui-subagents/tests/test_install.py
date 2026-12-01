#!/usr/bin/env python
"""Offline tests for install.py, against an in-process fake Open WebUI.

The fake is an in-process adapter at the `api` seam every step function already
takes: `FakeApi` keeps tools, functions, models and the subagent config in memory
and answers like the Open WebUI host it is built for (0.13.3 by default, 0.12.3 on
request) where it matters to the installer (401 for
an unknown function or model, access grants replaced only when sent, toggles that
flip). The step functions and `main()` are driven in-process against it; one thin
subprocess smoke test covers the real CLI's argparse and exit codes. Every request
is recorded, so the tests assert exact payloads.

  python tests/test_install.py
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import os
import pathlib
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("sub_install", ROOT / "install.py")
inst = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inst)

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -> {detail}"))


def expect_exit(fn, needle: str, name: str) -> None:
    try:
        fn()
    except SystemExit as exc:
        check(needle.lower() in str(exc).lower(), name, str(exc)[:200])
    else:
        check(False, name, "no SystemExit raised")


# --------------------------------------------------------------------------- in-process adapter

ADMIN_JWT = "jwt.admin.token"
ADMIN_KEY = "sk-admin"
USER_KEY = "sk-user"
CONFIG = {"ENABLE_SUBAGENTS": True, "SUBAGENTS_BACKGROUND_ENABLED": True, "SUBAGENTS_MAX_CONCURRENT": 7,
          "SUBAGENTS_MAX_ASYNC": 3, "SUBAGENTS_MAX_ITERATIONS": 11, "SUBAGENTS_MAX_OUTPUT": 1234,
          "SUBAGENTS_SYSTEM_PROMPT": "custom built-in prompt"}
FAKE_URL = "http://localhost.fake"


def grant(principal_type, principal_id, permission, resource="x"):
    return {"id": f"g-{principal_type}-{principal_id}-{permission}", "resource_type": "model",
            "resource_id": resource, "principal_type": principal_type, "principal_id": principal_id,
            "permission": permission, "created_at": 1}


class State:
    def __init__(self, host: str = "0.13.3"):
        self.tools: dict[str, dict] = {}
        self.functions: dict[str, dict] = {}
        self.models: dict[str, dict] = {}
        self.config = copy.deepcopy(CONFIG)
        self.served = ["qwen3.8-27b", "other-model"]
        self.calls: list[tuple[str, str, object]] = []
        self.base_urls: list[str] = []
        self.host = host

        self.tool_toggle_refused = False  # the host 403s the tool toggle (plain admin, not the owner)
    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


def stored(content: str) -> str:
    """What Open WebUI keeps: the source after utils/plugin.py:replace_imports."""
    return inst.replace_imports(content)

def make_handler(state: State):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, body):
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(length)) if length else None

        def _handle(self, method):
            body = self._body() if method == "POST" else None
            path = self.path
            state.calls.append((method, path, copy.deepcopy(body)))
            token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
            if path == "/api/v1/auths/signin":
                if body == {"email": "admin@x", "password": "pw"}:
                    return self._send(200, {"token": ADMIN_JWT, "email": "admin@x", "role": "admin"})
                return self._send(400, {"detail": "bad"})
            if path == "/api/v1/auths/signup":
                return self._send(200, {"token": ADMIN_JWT, "email": body["email"], "role": "admin"})
            if path == "/api/v1/auths/":
                if token == ADMIN_JWT:
                    return self._send(200, {"email": "admin@x", "role": "admin"})
                if token in (ADMIN_KEY, USER_KEY):
                    return self._send(403, {"detail": "A human session is required."})
                return self._send(401, {"detail": "invalid"})
            if token not in (ADMIN_JWT, ADMIN_KEY):
                return self._send(403 if token == USER_KEY else 401, {"detail": "forbidden"})
            return self._route(method, path, body)

        def _route(self, method, path, body):
            s = state
            if path == "/api/v1/users/?page=1":
                return self._send(200, {"users": []})
            if path == "/api/models":
                return self._send(200, {"data": [{"id": m} for m in s.served]})
            if path == "/api/v1/configs/subagents":
                if method == "POST":
                    if set(body) != set(CONFIG):
                        return self._send(422, {"detail": "missing fields"})
                    s.config = copy.deepcopy(body)
                return self._send(200, s.config)
            # tools
            if path == "/api/v1/tools/create":
                s.tools[body["id"]] = {**body, "content": stored(body["content"]), "user_id": "u1", "access_grants": [
                    grant(g["principal_type"], g["principal_id"], g["permission"]) for g in body.get("access_grants") or []]}
                return self._send(200, s.tools[body["id"]])
            if path.startswith("/api/v1/tools/id/"):
                tid, _, action = path[len("/api/v1/tools/id/"):].partition("/")
                if tid not in s.tools:
                    return self._send(404 if not action else 401, {"detail": "not found"})
                if action == "":
                    return self._send(200, s.tools[tid])
                if action == "update":
                    tool = s.tools[tid]
                    tool.update({k: body[k] for k in ("name", "meta")}, content=stored(body["content"]))
                    if body.get("access_grants") is not None:
                        tool["access_grants"] = [grant(g["principal_type"], g["principal_id"], g["permission"])
                                                 for g in body["access_grants"]]
                    return self._send(200, tool)
                if action == "delete" and method == "DELETE":
                    del s.tools[tid]
                    return self._send(200, True)
            # functions
            if path == "/api/v1/functions/create":
                s.functions[body["id"]] = {**body, "content": stored(body["content"]), "type": "filter",
                                           "is_active": False, "is_global": False}
                return self._send(200, s.functions[body["id"]])
            if path.startswith("/api/v1/functions/id/"):
                fid, _, action = path[len("/api/v1/functions/id/"):].partition("/")
                if fid not in s.functions:
                    return self._send(401, {"detail": "not found"})
                fn = s.functions[fid]
                if action == "":
                    return self._send(200, fn)
                if action == "update":
                    fn.update({k: body[k] for k in ("name", "meta")}, content=stored(body["content"]))
                    return self._send(200, fn)
                if action == "toggle":
                    fn["is_active"] = not fn.get("is_active", True)
                    return self._send(200, fn)
                if action == "toggle/global":
                    fn["is_global"] = not fn["is_global"]
                    return self._send(200, fn)
                if action == "delete" and method == "DELETE":
                    del s.functions[fid]
                    return self._send(200, True)
            # models
            if path == "/api/v1/models/all":
                return self._send(200, list(s.models.values()))
            if path == "/api/v1/models/create":
                if body["id"] in s.models:
                    return self._send(401, {"detail": "taken"})
                s.models[body["id"]] = {**copy.deepcopy(body), "user_id": "u1", "access_grants": [
                    grant(g["principal_type"], g["principal_id"], g["permission"], body["id"])
                    for g in body.get("access_grants") or []]}
                return self._send(200, s.models[body["id"]])
            if path == "/api/v1/models/model/update":
                model = s.models.get(body["id"])
                if not model:
                    return self._send(401, {"detail": "not found"})
                model.update({k: copy.deepcopy(body[k]) for k in ("name", "meta", "params", "base_model_id")})
                return self._send(200, model)
            if path == "/api/v1/models/model/access/update":
                model = s.models.get(body["id"])
                if not model:
                    return self._send(401, {"detail": "not found"})
                model["access_grants"] = [grant(g["principal_type"], g["principal_id"], g["permission"], body["id"])
                                          for g in body.get("access_grants") or []]
                return self._send(200, model)
            if path == "/api/v1/models/model/delete":
                if body["id"] not in s.models:
                    return self._send(401, {"detail": "not found"})
                del s.models[body["id"]]
                return self._send(200, True)
            return self._send(404, {"detail": f"no route {method} {path}"})

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def do_DELETE(self):
            self._handle("DELETE")

    return Handler


class FakeApi(inst.Api):
    """In-process adapter at the `api` seam: the installer's call surface, no sockets.

    Answers like the Open WebUI host it is built for (State.host, default 0.13.3: the tool and model
    update drop access_grants from their writes, sharing goes to their access/update routes, tools
    carry is_active with a toggle route), and records every call so the tests can assert exact payloads.
    """

    def __init__(self, state, base_url=FAKE_URL, token=None, ssl_context=None):
        super().__init__(base_url, token=token, ssl_context=ssl_context)
        self.state = state
        state.base_urls.append(base_url)

    def call(self, method, path, body=None):
        s = self.state
        s.calls.append((method, path, copy.deepcopy(body)))
        token = self.token
        if path == "/api/v1/auths/signin":
            if body == {"email": "admin@x", "password": "pw"}:
                return {"token": ADMIN_JWT, "email": "admin@x", "role": "admin"}
            raise inst.ApiError(400, method, path, "bad")
        if path == "/api/v1/auths/signup":
            return {"token": ADMIN_JWT, "email": body["email"], "role": "admin"}
        if path == "/api/v1/auths/":
            if token == ADMIN_JWT:
                return {"email": "admin@x", "role": "admin"}
            if token in (ADMIN_KEY, USER_KEY):
                raise inst.ApiError(403, method, path, "A human session is required.")
            raise inst.ApiError(401, method, path, "invalid")
        if token not in (ADMIN_JWT, ADMIN_KEY):
            raise inst.ApiError(403 if token == USER_KEY else 401, method, path, "forbidden")
        return self._route(method, path, body)

    def _route(self, method, path, body):
        s = self.state
        if path == "/api/v1/users/?page=1":
            return {"users": []}
        if path == "/api/models":
            return {"data": [{"id": m} for m in s.served]}
        if path == "/api/v1/configs/subagents":
            if method == "POST":
                if set(body) != set(CONFIG):
                    raise inst.ApiError(422, method, path, "missing fields")
                s.config = copy.deepcopy(body)
            return s.config
        # tools
        if path == "/api/v1/tools/create":
            tool = {**body, "content": stored(body["content"]), "user_id": "u1",
                    "access_grants": [grant(g["principal_type"], g["principal_id"], g["permission"])
                                      for g in body.get("access_grants") or []]}
            if s.host == "0.13.3":
                tool["is_active"] = True
            s.tools[body["id"]] = tool
            return tool
        if path.startswith("/api/v1/tools/id/"):
            tid, _, action = path[len("/api/v1/tools/id/"):].partition("/")
            if tid not in s.tools:
                raise inst.ApiError(404 if not action else 401, method, path, "not found")
            if action == "":
                return s.tools[tid]
            if action == "update":
                tool = s.tools[tid]
                tool.update({k: body[k] for k in ("name", "meta")}, content=stored(body["content"]))
                if s.host == "0.12.3" and body.get("access_grants") is not None:
                    tool["access_grants"] = [grant(g["principal_type"], g["principal_id"], g["permission"])
                                              for g in body.get("access_grants")]
                return tool
            if action == "access/update":
                tool = s.tools[tid]
                tool["access_grants"] = [grant(g["principal_type"], g["principal_id"], g["permission"])
                                         for g in body.get("access_grants") or []]
                return tool
            if action == "toggle":
                if s.host != "0.13.3":
                    raise inst.ApiError(404, method, path, "not found")
                if s.tool_toggle_refused:
                    raise inst.ApiError(403, method, path, "This user does not have access to this tool.")
                tool = s.tools[tid]
                tool["is_active"] = not tool.get("is_active", True)
                return tool
            if action == "delete" and method == "DELETE":
                del s.tools[tid]
                return True
        # functions
        if path == "/api/v1/functions/create":
            s.functions[body["id"]] = {**body, "content": stored(body["content"]), "type": "filter",
                                       "is_active": False, "is_global": False}
            return s.functions[body["id"]]
        if path.startswith("/api/v1/functions/id/"):
            fid, _, action = path[len("/api/v1/functions/id/"):].partition("/")
            if fid not in s.functions:
                raise inst.ApiError(401, method, path, "not found")
            fn = s.functions[fid]
            if action == "":
                return fn
            if action == "update":
                fn.update({k: body[k] for k in ("name", "meta")}, content=stored(body["content"]))
                return fn
            if action == "toggle":
                fn["is_active"] = not fn.get("is_active", True)
                return fn
            if action == "toggle/global":
                fn["is_global"] = not fn["is_global"]
                return fn
            if action == "delete" and method == "DELETE":
                del s.functions[fid]
                return True
        # models
        if path == "/api/v1/models/all":
            return list(s.models.values())
        if path == "/api/v1/models/create":
            if body["id"] in s.models:
                raise inst.ApiError(401, method, path, "taken")
            s.models[body["id"]] = {**copy.deepcopy(body), "user_id": "u1",
                                    "access_grants": [grant(g["principal_type"], g["principal_id"], g["permission"],
                                                            body["id"]) for g in body.get("access_grants") or []]}
            return s.models[body["id"]]
        if path == "/api/v1/models/model/update":
            model = s.models.get(body["id"])
            if not model:
                raise inst.ApiError(401, method, path, "not found")
            model.update({k: copy.deepcopy(body[k]) for k in ("name", "meta", "params", "base_model_id")})
            return model
        if path == "/api/v1/models/model/access/update":
            model = s.models.get(body["id"])
            if not model:
                raise inst.ApiError(401, method, path, "not found")
            model["access_grants"] = [grant(g["principal_type"], g["principal_id"], g["permission"], body["id"])
                                      for g in body.get("access_grants") or []]
            return model
        if path == "/api/v1/models/model/delete":
            if body["id"] not in s.models:
                raise inst.ApiError(401, method, path, "not found")
            del s.models[body["id"]]
            return True
        raise inst.ApiError(404, method, path, f"no route {method} {path}")


@contextlib.contextmanager
def fake_api(host: str = "0.13.3"):
    """Drive the step functions and main() in-process: install.Api becomes a FakeApi."""
    state = State(host=host)
    real = inst.Api
    inst.Api = lambda base_url, token=None, ssl_context=None: FakeApi(state, base_url, token=token, ssl_context=ssl_context)
    try:
        yield state
    finally:
        inst.Api = real


class TableApi(inst.Api):
    """A canned-response fake for identify(): one status per path, calls recorded."""

    def __init__(self, table, token="x"):
        super().__init__(FAKE_URL, token=token)
        self.table, self.calls = table, []

    def get(self, path):
        self.calls.append(path)
        status, body = self.table.get(path, (404, None))
        if status >= 400:
            raise inst.ApiError(status, "GET", path, str(body))
        return body


@contextlib.contextmanager
def clean_env():
    """No credential variables leak in from the developer's shell."""
    names = {n for names in inst.ENV_KEYS.values() for n in names}
    saved = {n: os.environ.pop(n) for n in list(os.environ) if n in names}
    try:
        yield
    finally:
        for n in names:
            os.environ.pop(n, None)
        os.environ.update(saved)


def run(url: str, *args, source_dir=None) -> tuple[int, str]:
    """Run install.main in-process, from an empty cwd so no stray .env is read.

    `url` is the --base-url the real CLI gets. The in-process tests pass
    FAKE_URL (the FakeApi never opens a socket); the TLS block passes a real
    https:// URL so the full handshake happens over a real connection.
    """
    argv = ["--base-url", url, *args]
    if source_dir is not None:
        argv += ["--source-dir", str(source_dir)]
    out = io.StringIO()
    cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as empty:
        os.chdir(empty)
        try:
            with contextlib.redirect_stdout(out):
                code = inst.main(argv)
        finally:
            os.chdir(cwd)
    return code, out.getvalue()


def make_sources(tmp: pathlib.Path) -> pathlib.Path:
    (tmp / "tool.py").write_text('"""\ntitle: Subagents\n"""\nfrom utils.x import y\nclass Tools:\n    pass\n')
    (tmp / "filter.py").write_text('"""\ntitle: Subagents filter\n"""\nclass Filter:\n    pass\n')
    return tmp


# --------------------------------------------------------------------------- tests

AGENTS = inst.load_agents()
PROMPTS = {a["name"]: a for a in AGENTS}


def test_agent_files() -> None:
    check([a["name"] for a in AGENTS] == ["healthcheck", "researcher", "reviewer", "worker"],
          "agents: the four starter prompts load in order")
    graph = {a["name"]: a["callable_by"] for a in AGENTS}
    check(graph == {"healthcheck": [], "researcher": [], "reviewer": ["worker"], "worker": []},
          "agents: callable_by graph matches the contract", str(graph))
    for a in AGENTS:
        body = a["system"]
        check("<result>" in body and "</result>" in body
              and "Only what is inside `<result>` reaches the orchestrator" in body,
              f"agents: {a['name']} ends with the <result> contract")
        check(not body.startswith("---") and "callable_by:" not in body,
              f"agents: {a['name']} prompt body excludes the frontmatter")
        check(bool(a["description"]), f"agents: {a['name']} has a description")
    hc = PROMPTS["healthcheck"]["system"]
    check("Never call `subagent`" in hc and all(s in hc for s in (
        "## Target status", "## What happened", "## Findings/work so far", "## Recommendation")),
          "agents: healthcheck spawns nothing and reports the four sections")
    check("wait" in hc and "interrupt" in hc and "cancel" in hc and "respawn" in hc,
          "agents: healthcheck recommendation names wait / interrupt / cancel / respawn")
    check('subagent(agent="reviewer"' in PROMPTS["worker"]["system"],
          "agents: worker is told to delegate review to reviewer")

    front, body = inst.parse_frontmatter("---\nname: x\ncallable_by: [a, 'b']\nfallback_models: m1, m2\n---\nhi\n")
    check(inst._as_list(front["callable_by"]) == ["a", "b"] and inst._as_list(front["fallback_models"]) == ["m1", "m2"]
          and body == "hi", "frontmatter: bracketed and bare lists parse")
    check(inst._as_list("[]") == [], "frontmatter: [] is an empty list")
    check("notes" not in PROMPTS["researcher"]["builtin_tools"] and "memory" not in PROMPTS["researcher"]["builtin_tools"],
          "agents: the read-only researcher cannot write notes or memories")
    check(PROMPTS["healthcheck"]["builtin_tools"] == [], "agents: healthcheck has no builtin tools")
    check(all("subagents" not in a["builtin_tools"] for a in PROMPTS.values()), "agents: the built-in delegate_task is off for every agent")
    check(inst.builtin_tools_map(["subagents", "time"]) == {c: c == "time" for c in inst.BUILTIN_CATEGORIES},
          "builtinTools: every category explicit; subagents forced off")
    check(inst.builtin_tools_map([])["tools"] is False,
          "builtinTools: the 0.13.3 create_tool category is off for child agents")


def expected_model(name: str, base="qwen3.8-27b", fallbacks=(), public=True) -> dict:
    a = PROMPTS[name]
    return {
        "id": f"subagent-{name}", "base_model_id": base, "name": f"Subagent: {name}",
        "meta": {"description": a["description"], "toolIds": ["subagents"], "skillIds": [], "filterIds": [],
                 "subagent": {"enabled": True, "callable_by": a["callable_by"], "fallback_models": list(fallbacks)},
                 "builtinTools": {c: c in a["builtin_tools"] for c in inst.BUILTIN_CATEGORIES},
                 "tags": [{"name": "subagent"}]},
        "params": {"system": a["system"], "function_calling": "native"},
        "access_grants": [{"principal_type": "user", "principal_id": "*", "permission": "read"}] if public else [],
        "is_active": True,
    }


def test_fresh_install(src) -> None:
    with fake_api() as state:
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        check(code == 0, "install: exits 0", out)
        posts = {p: b for m, p, b in state.writes()}
        tool_src = (src / "tool.py").read_text()
        check(posts.get("/api/v1/tools/create") == {
            "id": "subagents", "name": "Subagents", "content": tool_src,
            "meta": {"description": inst.TOOL_DESCRIPTION},
            "access_grants": [{"principal_type": "user", "principal_id": "*", "permission": "read"}]},
            "install: exact tool create payload (public read)", json.dumps(posts.get("/api/v1/tools/create"))[:300])
        check(posts.get("/api/v1/functions/create") == {
            "id": "subagents_global", "name": "Subagents (every model)",
            "content": (src / "filter.py").read_text(), "meta": {"description": inst.FILTER_DESCRIPTION}},
            "install: exact filter create payload")
        fn = state.functions["subagents_global"]
        check(fn["is_active"] and fn["is_global"], "install: filter is active and global")
        created = [b for m, p, b in state.writes() if p == "/api/v1/models/create"]
        check([b["id"] for b in created] == [f"subagent-{n}" for n in inst.AGENT_NAMES],
              "install: all four agent models created", str([b["id"] for b in created]))
        for body in created:
            name = body["id"].removeprefix("subagent-")
            want = expected_model(name)
            check(body == want, f"install: exact model payload for {body['id']}",
                  json.dumps({k: (body.get(k), want.get(k)) for k in want if body.get(k) != want.get(k)})[:400])
        check(all("capabilities" not in b["meta"] for b in created),
              "install: no model takes ownership of terminal capability (Open WebUI defaults it to true)")
        check(state.config == {**CONFIG, "ENABLE_SUBAGENTS": False},
              "builtin: only ENABLE_SUBAGENTS changed, every other field preserved", str(state.config))
        cfg_posts = [b for m, p, b in state.writes() if p == "/api/v1/configs/subagents"]
        check(len(cfg_posts) == 1 and cfg_posts[0] == {**CONFIG, "ENABLE_SUBAGENTS": False},
              "builtin: full object posted back")
        check("builtin updated" in " ".join(out.split()), "builtin: reported as changed", out)
        check(" ".join(out.split()).count("created") >= 6, "install: prints created per resource", out)

        # second run: nothing written, all unchanged
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        writes = state.writes()[before:]
        check(code == 0 and writes == [], "reinstall: no writes at all", str(writes)[:300])
        flat = [" ".join(l.split()) for l in out.splitlines()]
        unchanged = [l for l in flat if " unchanged " in f" {l} "]
        check(len(unchanged) == 7, "reinstall: tool, filter, four models and builtin print unchanged", out)
        check(not any(" created " in f" {l} " or " updated " in f" {l} " for l in flat),
              "reinstall: nothing printed as created/updated", out)


def test_preserves_admin_edits(src) -> None:
    with fake_api() as state:
        run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        m = state.models["subagent-worker"]
        m["meta"]["toolIds"] = ["web_search", "subagents"]
        m["meta"]["skillIds"] = ["my_skill"]
        m["meta"]["profile_image_url"] = "/img/worker.png"
        m["meta"]["capabilities"] = {"vision": False}
        m["meta"]["tags"] = [{"name": "team"}]
        m["meta"]["subagent"]["fallback_models"] = ["admin-fallback"]
        m["meta"]["subagent"]["note"] = "kept"
        m["params"]["temperature"] = 0.2
        m["params"]["system"] = "admin overwrote the prompt"
        m["base_model_id"] = "other-model"
        m["access_grants"].append(grant("group", "g1", "write", "subagent-worker"))
        state.tools["subagents"]["access_grants"].append(grant("group", "g2", "write"))

        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        updates = [b for _, p, b in state.writes()[before:] if p == "/api/v1/models/model/update"]
        check(code == 0 and [b["id"] for b in updates] == ["subagent-worker"],
              "update: only the edited model is updated", str([b["id"] for b in updates]))
        body = updates[0] if updates else {}
        meta = body.get("meta", {})
        check(meta.get("toolIds") == ["web_search", "subagents"], "update: extra toolIds kept (merged)",
              str(meta.get("toolIds")))
        check(meta.get("skillIds") == ["my_skill"], "update: admin skillIds kept")
        check(meta.get("profile_image_url") == "/img/worker.png" and meta.get("capabilities") == {"vision": False},
              "update: profile image and other meta keys kept")
        check(meta.get("tags") == [{"name": "team"}, {"name": "subagent"}], "update: tags merged", str(meta.get("tags")))
        check(meta.get("subagent") == {"enabled": True, "callable_by": [], "fallback_models": ["admin-fallback"],
                                       "note": "kept"},
              "update: marker owned keys reset, admin fallbacks and extra keys kept", str(meta.get("subagent")))
        check(body.get("params") == {"system": PROMPTS["worker"]["system"], "function_calling": "native",
                                     "temperature": 0.2},
              "update: prompt restored from agents/worker.md, other params kept", str(body.get("params"))[:200])
        check(body.get("base_model_id") == "other-model", "update: admin's base model kept without --base-model")
        check("access_grants" not in body, "update: grants untouched when the public grant is present")
        check(len(state.models["subagent-worker"]["access_grants"]) == 2, "update: admin's group grant survives")
        check(len(state.tools["subagents"]["access_grants"]) == 2 and
              "subagents" in " ".join(l for l in out.splitlines() if "unchanged" in l),
              "update: tool with extra grant is unchanged and keeps the grant", out)

        # an explicit --base-model and --fallback-model re-point every agent
        before = len(state.writes())
        run(FAKE_URL, "--token", ADMIN_JWT, "--base-model", "other-model", "--fallback-model", "fb1",
            "--fallback-model", "fb2", source_dir=src)
        updates = {b["id"]: b for _, p, b in state.writes()[before:] if p == "/api/v1/models/model/update"}
        check(set(updates) == {f"subagent-{n}" for n in inst.AGENT_NAMES},
              "base-model: explicit flag updates every agent", str(sorted(updates)))
        check(all(b["base_model_id"] == "other-model" and b["meta"]["subagent"]["fallback_models"] == ["fb1", "fb2"]
                  for b in updates.values()), "base-model: base model and fallback chain applied")

        # unchanged after that, with the same flags
        before = len(state.writes())
        run(FAKE_URL, "--token", ADMIN_JWT, "--base-model", "other-model", "--fallback-model", "fb1",
            "--fallback-model", "fb2", source_dir=src)
        check(state.writes()[before:] == [], "base-model: rerun with the same flags is a no-op")


def test_model_sharing_merge(src) -> None:
    # An admin shared the model with a group by hand; a public install must add the public read
    # grant through access/update without wiping that grant, and the re-run must converge.
    with fake_api() as state:
        state.models["subagent-worker"] = expected_model("worker", public=False)
        state.models["subagent-worker"]["access_grants"] = [grant("group", "g2", "read", "subagent-worker")]
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        updates = [b for m, p, b in state.writes()[before:] if p == "/api/v1/models/model/update"]
        access = [b for m, p, b in state.writes()[before:] if p == "/api/v1/models/model/access/update"]
        check(code == 0 and updates == [], "merge: only sharing changed -> no model/update", str(updates)[:200])
        check(access == [{"id": "subagent-worker", "access_grants": [
            {"principal_type": "group", "principal_id": "g2", "permission": "read"},
            {"principal_type": "user", "principal_id": "*", "permission": "read"}]}],
              "merge: access/update sends exactly the existing group grant plus the public read",
              json.dumps(access)[:300])
        stored = [(g["principal_type"], g["principal_id"], g["permission"])
                  for g in state.models["subagent-worker"]["access_grants"]]
        check(stored == [("group", "g2", "read"), ("user", "*", "read")],
              "merge: the stored grants keep the group grant and gain the public read", str(stored))
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        check(code == 0 and state.writes()[before:] == [],
              "merge: the converged model makes no writes on the re-run", str(state.writes()[before:])[:300])
        flat = [" ".join(l.split()) for l in out.splitlines()]
        check(any("subagent-worker" in l and "unchanged" in l for l in flat),
              "merge: the converged model reports unchanged", out)


def test_model_sharing_converges(src) -> None:
    # A model that lost the public read grant: the installer puts it back through access/update
    # (the 0.13.3 model/update ignores access_grants), and the next run converges to unchanged.
    with fake_api() as state:
        state.models["subagent-worker"] = expected_model("worker", public=False)
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        access = [b for m, p, b in state.writes() if p == "/api/v1/models/model/access/update"]
        check(code == 0 and access == [{"id": "subagent-worker", "access_grants": [
                                         {"principal_type": "user", "principal_id": "*", "permission": "read"}]}],
              "converge: the missing public grant goes to access/update", json.dumps(access)[:300])
        check(not any(p == "/api/v1/models/model/update" for m, p, _ in state.writes()),
              "converge: a grant-only fix makes no model/update", out[:200])
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        check(code == 0 and state.writes()[before:] == [],
              "converge: the re-run reports unchanged and writes nothing", str(state.writes()[before:])[:300])


def test_partial_and_toggles(src) -> None:
    with fake_api() as state:
        # tool exists with stale content and no public grant; filter exists inactive but global
        state.tools["subagents"] = {"id": "subagents", "name": "Old", "content": "old", "user_id": "u1",
                                    "meta": {"description": "old", "manifest": {"x": 1}}, "access_grants": []}
        state.functions["subagents_global"] = {"id": "subagents_global", "name": inst.FILTER_NAME,
                                               "content": (src / "filter.py").read_text(), "type": "filter",
                                               "meta": {"description": inst.FILTER_DESCRIPTION},
                                               "is_active": False, "is_global": True}
        state.models["subagent-reviewer"] = expected_model("reviewer")
        state.models["subagent-reviewer"]["access_grants"] = [grant("user", "*", "read", "subagent-reviewer")]
        state.config["ENABLE_SUBAGENTS"] = False
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        writes = state.writes()
        tool_update = next((b for _, p, b in writes if p == "/api/v1/tools/id/subagents/update"), None)
        check(tool_update is not None and "access_grants" not in tool_update
              and tool_update["meta"] == {"description": inst.TOOL_DESCRIPTION, "manifest": {"x": 1}},
              "partial: stale tool updated without access_grants in the update body, keeps server meta",
              str(tool_update)[:300])
        tool_access = next((b for _, p, b in writes if p == "/api/v1/tools/id/subagents/access/update"), None)
        check(tool_access == {"access_grants": [{"principal_type": "user", "principal_id": "*", "permission": "read"}]},
              "partial: the public grant goes to access/update", str(tool_access)[:300])
        toggles = [p for _, p, _ in writes if "/toggle" in p]
        check(toggles == ["/api/v1/functions/id/subagents_global/toggle"],
              "partial: only the inactive toggle flips (global left alone)", str(toggles))
        check(not any(p.endswith("subagents_global/update") for _, p, _ in writes),
              "partial: identical filter source is not re-uploaded")
        created = [b["id"] for _, p, b in writes if p == "/api/v1/models/create"]
        check(created == ["subagent-healthcheck", "subagent-researcher", "subagent-worker"],
              "partial: only missing models are created", str(created))
        check(not any(p == "/api/v1/configs/subagents" for m, p, _ in writes),
              "builtin: already off -> nothing posted")
        check("builtin unchanged" in " ".join(out.split()),
              "builtin: reported unchanged", out)


def test_filter_missing_is_active_makes_no_toggle(src) -> None:
    # A read-back whose JSON has NO is_active key must not be read as inactive:
    # the toggle would flip a working filter off.
    with fake_api() as state:
        state.functions["subagents_global"] = {
            "id": "subagents_global", "name": inst.FILTER_NAME,
            "content": stored((src / "filter.py").read_text()), "type": "filter",
            "meta": {"description": inst.FILTER_DESCRIPTION},
            "is_global": True}
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        toggles = [p for _, p, _ in state.writes() if "/toggle" in p]
        check(code == 0 and toggles == [],
              "filter: a read-back with no is_active key posts no toggle", str(toggles))



def test_tool_inactive_and_0123(src) -> None:
    # 0.13.3: a settled install whose tool is found inactive gets exactly one toggle
    with fake_api(host="0.13.3") as state:
        run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        state.tools["subagents"]["is_active"] = False
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        tool_writes = [(m, p) for m, p, _ in state.writes()[before:] if p.startswith("/api/v1/tools/")]
        check(code == 0 and tool_writes == [("POST", "/api/v1/tools/id/subagents/toggle")],
              "0.13.3: the inactive tool is re-enabled with exactly one toggle", str(tool_writes))
        check(state.tools["subagents"]["is_active"] is True, "0.13.3: the toggle flipped is_active on")
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        check(code == 0 and state.writes()[before:] == [],
              "0.13.3: the rerun after re-enabling makes no writes", str(state.writes()[before:])[:300])

    # 0.12.3: tools have no is_active, so neither a fresh install nor a rerun touches the toggle
    with fake_api(host="0.12.3") as state:
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        check(code == 0 and not any("/toggle" in p and p.startswith("/api/v1/tools/")
                                    for _, p, _ in state.writes()),
              "0.12.3: a fresh install makes no tool toggle", out[:200])
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        check(code == 0 and state.writes()[before:] == [], "0.12.3: the rerun makes no writes",
              str(state.writes()[before:])[:300])


def test_tool_toggle_refused(src) -> None:
    # A plain admin writes the content and the grants, but the host refuses the toggle
    # (BYPASS_ADMIN_ACCESS_CONTROL off, tool owned by another account): the installer
    # must not die, it reports the writes it made and notes that the re-enable was refused.
    with fake_api() as state:
        run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        tool = state.tools["subagents"]
        tool["content"] = "stale"              # forces /update
        tool["access_grants"] = []              # forces /access/update
        tool["is_active"] = False               # forces /toggle
        state.tool_toggle_refused = True
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        writes = state.writes()[before:]
        check(code == 0, "toggle-refused: a refused toggle does not kill the install", out[:300])
        check([p for _, p, _ in writes] ==
              ["/api/v1/tools/id/subagents/update",
               "/api/v1/tools/id/subagents/access/update",
               "/api/v1/tools/id/subagents/toggle"],
              "toggle-refused: update and access/update were posted, then the toggle attempted",
              str(writes)[:300])
        check(next(b for _, p, b in writes if p == "/api/v1/tools/id/subagents/update") ==
              {"id": "subagents", "name": inst.TOOL_NAME, "content": (src / "tool.py").read_text(),
               "meta": {"description": inst.TOOL_DESCRIPTION}},
              "toggle-refused: the update body is what the installer normally posts", json.dumps(writes)[:300])
        check(next(b for _, p, b in writes if p == "/api/v1/tools/id/subagents/access/update") ==
              {"access_grants": [{"principal_type": "user", "principal_id": "*", "permission": "read"}]},
              "toggle-refused: the public grant still went to access/update", json.dumps(writes)[:300])
        check(any("updated" in l and "not re-enabled (toggle refused, HTTP 403)" in l
                  for l in out.splitlines()),
              "toggle-refused: the note says the re-enable was refused", out)
        check(tool["content"] == stored((src / "tool.py").read_text())
              and tool["access_grants"] == [grant("user", "*", "read")]
              and tool["is_active"] is False,
              "toggle-refused: content and grant written, the tool is still inactive", str(tool)[:200])

        # Convergence: a rerun re-attempts only the toggle (still refused, still noted)
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        writes = state.writes()[before:]
        check(code == 0 and [p for _, p, _ in writes] == ["/api/v1/tools/id/subagents/toggle"],
              "toggle-refused: the rerun re-attempts only the toggle (everything else converged)",
              str(writes)[:300])
        check(any("not re-enabled (toggle refused, HTTP 403)" in l for l in out.splitlines()),
              "toggle-refused: the rerun reports the refusal again", out)


def test_keep_builtin_private_scopes(src) -> None:
    with fake_api() as state:
        run(FAKE_URL, "--token", ADMIN_JWT, "--keep-builtin", "--private", source_dir=src)
        check(state.config == CONFIG and not any(p == "/api/v1/configs/subagents" for _, p, _ in state.calls),
              "--keep-builtin: config never read or written")
        creates = [b for _, p, b in state.writes() if p.endswith("/create")]
        check(all(b.get("access_grants", []) == [] for b in creates), "--private: no public grants")
        # --private never strips an existing public grant either
        before = len(state.writes())
        run(FAKE_URL, "--token", ADMIN_JWT, "--keep-builtin", "--private", source_dir=src)
        check(state.writes()[before:] == [], "--private: rerun is a no-op")

    with fake_api() as state:
        run(FAKE_URL, "--token", ADMIN_JWT, "--agents-only", source_dir=pathlib.Path("/nonexistent"))
        check(not state.tools and not state.functions and len(state.models) == 4,
              "--agents-only: models only, tool.py not needed")
    with fake_api() as state:
        run(FAKE_URL, "--token", ADMIN_JWT, "--no-agents", source_dir=src)
        check(state.tools and state.functions and not state.models, "--no-agents: tool and filter only")
        check(not any(p == "/api/models" for _, p, _ in state.calls), "--no-agents: base model not checked")

    with fake_api() as state:
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, "--base-model", "missing-model", source_dir=src)
        check(code == 0 and "missing-model" in out and "warning" in out and len(state.models) == 4,
              "base-model: absent model warns but installs", out)

    with fake_api() as state:
        run(FAKE_URL, "--token", ADMIN_JWT, "--id-prefix", "t_", source_dir=src)
        check(set(state.tools) == {"t_subagents"} and set(state.functions) == {"t_subagents_global"}
              and set(state.models) == {f"t_subagent-{n}" for n in inst.AGENT_NAMES}
              and all(m["meta"]["toolIds"] == ["t_subagents"] for m in state.models.values()),
              "--id-prefix: every id prefixed, agents point at the prefixed tool")
    expect_exit(lambda: inst.Ids("Bad-"), "id-prefix", "--id-prefix: invalid prefix refused")


def test_missing_tool(src) -> None:
    with fake_api() as state, tempfile.TemporaryDirectory() as empty:
        expect_exit(lambda: run(FAKE_URL, "--token", ADMIN_JWT, source_dir=pathlib.Path(empty)),
                    "tool.py does not exist", "missing tool.py: clear message")
        check(state.calls == [], "missing tool.py: fails before touching the server")


def test_uninstall(src) -> None:
    with fake_api() as state:
        run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        state.tools["other_tool"] = {"id": "other_tool", "name": "x", "content": "", "meta": {}, "access_grants": []}
        state.models["my-model"] = {"id": "my-model", "meta": {}, "params": {}}
        state.functions["other_fn"] = {"id": "other_fn", "is_active": True, "is_global": True}
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, "--uninstall", source_dir=pathlib.Path("/nonexistent"))
        writes = state.writes()[before:]
        check(code == 0 and set(state.models) == {"my-model"} and set(state.tools) == {"other_tool"}
              and set(state.functions) == {"other_fn"}, "uninstall: removes only installer-owned resources")
        check(sorted(b["id"] for _, p, b in writes if p == "/api/v1/models/model/delete")
              == sorted(f"subagent-{n}" for n in inst.AGENT_NAMES), "uninstall: deletes the four models by id")
        check(("DELETE", "/api/v1/functions/id/subagents_global/delete", None) in writes
              and ("DELETE", "/api/v1/tools/id/subagents/delete", None) in writes,
              "uninstall: deletes filter and tool")
        check(state.config["ENABLE_SUBAGENTS"] is False and not any(p == "/api/v1/configs/subagents"
                                                                    for _, p, _ in writes),
              "uninstall: does not re-enable the built-in")
        check("ENABLE_SUBAGENTS" in out and "true" in out, "uninstall: prints how to re-enable the built-in", out)

        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, "--uninstall")
        check(code == 0 and state.writes()[before:] == [] and out.count("absent") == 6,
              "uninstall: idempotent, missing resources reported absent", out)

    with fake_api() as state:
        run(FAKE_URL, "--token", ADMIN_JWT, source_dir=src)
        run(FAKE_URL, "--token", ADMIN_JWT, "--uninstall", "--agents-only")
        check(not state.models and state.tools and state.functions, "uninstall --agents-only keeps tool+filter")


def test_auth_flows(src) -> None:
    with fake_api() as state:
        code, out = run(FAKE_URL, "--email", "admin@x", "--password", "pw", source_dir=src)
        check(code == 0 and "Signed in as admin@x" in out, "auth: email+password signs in", out[:200])
        code, out = run(FAKE_URL, "--token", ADMIN_KEY, "--keep-builtin", source_dir=src)
        check(code == 0 and "an API key" in out, "auth: admin API key proven via the admin-only route", out[:200])
        expect_exit(lambda: run(FAKE_URL, "--token", USER_KEY, source_dir=src), "not an admin",
                    "auth: non-admin API key refused")
        expect_exit(lambda: run(FAKE_URL, "--token", "garbage", source_dir=src), "rejected", "auth: bad token refused")


def test_credentials() -> None:
    # identify() against a canned table, as in the sibling suite
    jwt = TableApi({"/api/v1/auths/": (200, {"email": "a@b.c", "role": "admin"})})
    check(inst.identify(jwt).get("role") == "admin" and jwt.calls == ["/api/v1/auths/"],
          "identify: a JWT answers from /auths/ with no fallback probe")
    key = TableApi({"/api/v1/auths/": (403, {}), "/api/v1/users/?page=1": (200, {})}, token=ADMIN_KEY)
    check(inst.identify(key).get("role") == "admin", "identify: API key admin via admin-only route")
    broken = TableApi({"/api/v1/auths/": (500, {})})
    try:
        inst.identify(broken)
        check(False, "identify: a 500 is raised, not mistaken for a credential problem", "no error")
    except inst.ApiError as exc:
        check(exc.status == 500, "identify: a 500 is raised, not mistaken for a credential problem")

    with tempfile.TemporaryDirectory() as tmp:
        env_file = pathlib.Path(tmp) / ".env"
        env_file.write_text("# c\nexport JWT='a.b.c'\nOPENWEBUI_URL=\"https://chat.example.com/\"\n"
                            "PASSWORD=pa=ss#x\n  SPACED = v w  \nnot a pair\n")
        dotenv = inst.load_dotenv(env_file)
        check(dotenv.get("JWT") == "a.b.c" and dotenv.get("PASSWORD") == "pa=ss#x"
              and dotenv.get("SPACED") == "v w" and "not a pair" not in dotenv.values(),
              ".env: export, quotes, `=`/`#` in values, whitespace, junk lines")
        with clean_env():
            check(inst.setting(dotenv, "token") == "a.b.c", ".env: JWT alias understood")
            os.environ["OPENWEBUI_TOKEN"] = "from-env"
            check(inst.setting(dotenv, "token") == "from-env", ".env: environment beats .env")
        check(inst.load_dotenv(pathlib.Path(tmp) / "missing") == {}, ".env: missing file is fine")

    # credential precedence: CLI flags > environment > .env, a token beats email+password
    cli = {"token": "cli-token"}
    env = {"token": "env-token"}
    file = {"token": "file-token", "email": "f@x", "password": "pw"}
    check(inst.choose_credential(cli, env, file)[:2] == ("token", "cli-token"), "priority: --token wins")
    check(inst.choose_credential({}, env, file)[:2] == ("token", "env-token"), "priority: env beats .env")
    mode, _, email, password = inst.choose_credential({"email": "a@x"}, env, file)
    check((mode, email, password) == ("password", "a@x", "pw"), "priority: --email selects password flow")
    mode, _, email, password = inst.choose_credential({"password": "cli-pw"}, {}, file)
    check((mode, email, password) == ("password", "f@x", "cli-pw"),
          "priority: --password beats a .env token, email filled from .env", f"{mode} {email} {password}")
    mode, _, email, password = inst.choose_credential({"password": "cli-pw"}, {}, {"email": "f@x"})
    check((mode, email, password) == ("password", "f@x", "cli-pw"),
          "priority: --password with only an email in .env still resolves the email", f"{mode} {email} {password}")
    check(inst.choose_credential({}, {}, {})[0] is None, "priority: nothing resolves to no credential")

    # end to end: a .env in the cwd supplies URL *and* token; the environment beats the token
    with fake_api() as state, tempfile.TemporaryDirectory() as tmp, clean_env():
        src = make_sources(pathlib.Path(tmp))
        (pathlib.Path(tmp) / ".env").write_text("OPENWEBUI_URL=http://dotenv-url.example\nJWT=garbage\n", encoding="utf-8")
        cwd = os.getcwd()
        os.chdir(tmp)
        try:
            os.environ["OPENWEBUI_TOKEN"] = ADMIN_JWT
            with contextlib.redirect_stdout(io.StringIO()):
                code = inst.main(["--source-dir", str(src), "--keep-builtin"])
            check(code == 0 and len(state.models) == 4,
                  ".env end to end: install succeeds with a .env in the cwd")
            check("http://dotenv-url.example" in state.base_urls,
                  ".env end to end: the base URL came from the cwd .env, not from the http://localhost:8080 default")
        finally:
            os.chdir(cwd)


def test_tls(src) -> None:
    insecure = inst.build_ssl_context(insecure=True)
    check(insecure.verify_mode == ssl.CERT_NONE and insecure.check_hostname is False, "ssl: --insecure disables")
    default = inst.build_ssl_context()
    check(default.verify_mode == ssl.CERT_REQUIRED and default.check_hostname, "ssl: default verifies")
    expect_exit(lambda: inst.build_ssl_context(ca_bundle="/nonexistent/ca.pem"), "does not exist",
                "ssl: missing --ca-bundle reported")
    # A self-signed HTTPS server: the default context refuses with advice, and both
    # escapes (--ca-bundle, --insecure) install end to end over a real handshake.
    if not shutil.which("openssl"):
        print("[SKIP] TLS integration: openssl not installed")
        return
    with tempfile.TemporaryDirectory() as tmp:
        cert, key, conf = (pathlib.Path(tmp) / n for n in ("cert.pem", "key.pem", "openssl.cnf"))
        # A config file, not -subj/-addext: a relocated conda openssl looks for its own openssl.cnf.
        conf.write_text("[req]\ndistinguished_name = dn\nx509_extensions = v3\nprompt = no\n[dn]\nCN = localhost\n"
                        "[v3]\nsubjectAltName = DNS:localhost,IP:127.0.0.1\n")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-keyout", str(key), "-out", str(cert), "-config", str(conf)], check=True, capture_output=True)
        state = State()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert), str(key))
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        url = f"https://localhost:{httpd.server_port}"
        try:
            expect_exit(lambda: inst.Api(url).get("/api/v1/auths/"), "--ca-bundle",
                        "tls: untrusted certificate explains how to trust it")
            code, out = run(url, "--token", ADMIN_JWT, "--ca-bundle", str(cert), source_dir=src)
            check(code == 0 and len(state.models) == 4, "tls: --ca-bundle install works end to end", out[-600:])
            code, out = run(url, "--token", ADMIN_JWT, "--insecure", source_dir=src)
            check(code == 0 and "TLS verification is OFF" in out, "tls: --insecure install works and warns", out[-600:])
        finally:
            httpd.shutdown()
            httpd.server_close()


def test_smoke_subprocess() -> None:
    """The real CLI, run as a subprocess: argparse and exit codes (no server)."""
    clean = {k: v for k, v in os.environ.items()
             if k not in {n for names in inst.ENV_KEYS.values() for n in names}}
    exe = [sys.executable, str(ROOT / "install.py")]
    help_res = subprocess.run(exe + ["--help"], env=clean, capture_output=True, text=True)
    check(help_res.returncode == 0 and "usage" in help_res.stdout.lower(),
          "smoke: --help exits 0 and prints usage", help_res.stdout[:100])
    no_cred = subprocess.run(exe + ["--base-url", "http://127.0.0.1:9"], env=clean,
                             capture_output=True, text=True, cwd=str(ROOT))
    check(no_cred.returncode == 2 and "usage" in no_cred.stderr,
          "smoke: no credential -> argparse exit 2 (hermetic: a .env credential would change the exit)",
          f"rc={no_cred.returncode} {no_cred.stderr[:100]}")
    missing = subprocess.run(exe + ["--token", "x", "--base-url", "http://127.0.0.1:9",
                                    "--source-dir", "/nonexistent"],
                             env=clean, capture_output=True, text=True, cwd=str(ROOT))
    check(missing.returncode != 0, "smoke: missing source dir -> non-zero exit", f"rc={missing.returncode}")


def main() -> int:
    with clean_env(), tempfile.TemporaryDirectory() as tmp:
        src = make_sources(pathlib.Path(tmp))
        test_agent_files()
        test_fresh_install(src)
        test_preserves_admin_edits(src)
        test_model_sharing_merge(src)
        test_model_sharing_converges(src)
        test_partial_and_toggles(src)
        test_filter_missing_is_active_makes_no_toggle(src)
        test_tool_inactive_and_0123(src)
        test_tool_toggle_refused(src)
        test_keep_builtin_private_scopes(src)
        test_missing_tool(src)
        test_uninstall(src)
        test_auth_flows(src)
        test_credentials()
        test_tls(src)
        test_smoke_subprocess()
    failed = [r for r in results if not r[0]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
