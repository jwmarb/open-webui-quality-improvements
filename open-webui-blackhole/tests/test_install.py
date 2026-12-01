"""Offline tests for install.py, against an in-process fake Open WebUI.

The fake is an in-process adapter at the `api` seam every step function already
takes: `FakeApi` keeps tools and functions in memory and answers like Open WebUI
0.12.3 / 0.13.3 does where it matters to the installer (401 for an unknown function,
tool sharing replaced only via `/access/update`, toggles that flip). The step functions
and `main()` are driven in-process against it; one thin subprocess smoke test
covers the real CLI's argparse and exit codes. Every request is recorded, so
the tests assert exact payloads.

  python -m pytest tests/test_install.py
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import os
import pytest
import pathlib
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("bh_install", ROOT / "install.py")
assert spec is not None and spec.loader is not None
inst = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inst)

ADMIN_JWT = "jwt.admin.token"
ADMIN_KEY = "sk-admin"
USER_KEY = "sk-user"
FAKE_URL = "http://localhost.fake"


def grant(principal_type, principal_id, permission, resource="x"):
    return {"id": f"g-{principal_type}-{principal_id}-{permission}", "resource_type": "function",
            "resource_id": resource, "principal_type": principal_type, "principal_id": principal_id,
            "permission": permission, "created_at": 1}


class State:
    def __init__(self, host: str = "0.13.3"):
        self.host = host
        self.tools: dict[str, dict] = {}
        self.functions: dict[str, dict] = {}
        self.calls: list[tuple[str, str, object]] = []
        self.base_urls: list[str] = []
        # A host on which a plain admin is refused on the tool toggle route
        # (owner / write grant / admin bypass only, routers/tools.py:377).
        self.tool_toggle_refused = False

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
            body = self._body() if method in ("POST", "DELETE") else None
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
            # tools
            if path == "/api/v1/tools/create":
                s.tools[body["id"]] = {**body, "content": stored(body["content"]), "user_id": "u1",
                                       "access_grants": [grant(g["principal_type"], g["principal_id"],
                                                                g["permission"], body["id"])
                                                          for g in body.get("access_grants") or []]}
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
                        tool["access_grants"] = [grant(g["principal_type"], g["principal_id"], g["permission"],
                                                       tid) for g in body["access_grants"]]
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
                    fn["is_active"] = not fn["is_active"]
                    return self._send(200, fn)
                if action == "toggle/global":
                    fn["is_global"] = not fn["is_global"]
                    return self._send(200, fn)
                if action == "delete" and method == "DELETE":
                    del s.functions[fid]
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

    Answers like Open WebUI 0.12.3 / 0.13.3 where the installer cares: 0.12.3
    applies `access_grants` on `/update` and has no tool toggle route; 0.13.3
    ignores them there, replaces grants only via `/access/update`, and flips
    `is_active` on toggle. Every call is recorded, so the tests assert exact
    payloads.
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
        # tools
        if path == "/api/v1/tools/create":
            s.tools[body["id"]] = {**body, "content": stored(body["content"]), "user_id": "u1",
                                   "access_grants": [grant(g["principal_type"], g["principal_id"],
                                                           g["permission"], body["id"])
                                                     for g in body.get("access_grants") or []],
                                   **({"is_active": True} if s.host == "0.13.3" else {})}
            return s.tools[body["id"]]
        if path.startswith("/api/v1/tools/id/"):
            tid, _, action = path[len("/api/v1/tools/id/"):].partition("/")
            if tid not in s.tools:
                raise inst.ApiError(404 if not action else 401, method, path, "not found")
            if action == "":
                return s.tools[tid]
            if action == "update":
                tool = s.tools[tid]
                tool.update({k: body[k] for k in ("name", "meta")}, content=stored(body["content"]))
                # 0.13.3's /update drops access_grants (routers/tools.py:634).
                if s.host == "0.12.3" and body.get("access_grants") is not None:
                    tool["access_grants"] = [grant(g["principal_type"], g["principal_id"], g["permission"],
                                                   tid) for g in body.get("access_grants")]
                return tool
            if action == "access/update":
                # /access/update replaces every grant; 0.12.3 has the route too.
                s.tools[tid]["access_grants"] = [grant(g["principal_type"], g["principal_id"], g["permission"],
                                                       tid) for g in body.get("access_grants") or []]
                return s.tools[tid]
            if action == "toggle":
                if s.host == "0.12.3":
                    raise inst.ApiError(404, method, path, "no route")
                if s.tool_toggle_refused:
                    raise inst.ApiError(403, method, path, "forbidden")
                s.tools[tid]["is_active"] = not s.tools[tid]["is_active"]
                return s.tools[tid]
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
                fn["is_active"] = not fn["is_active"]
                return fn
            if action == "toggle/global":
                fn["is_global"] = not fn["is_global"]
                return fn
            if action == "delete" and method == "DELETE":
                del s.functions[fid]
                return True
        raise inst.ApiError(404, method, path, f"no route {method} {path}")


@contextlib.contextmanager
def fake_api(host: str = "0.13.3"):
    """Drive the step functions and main() in-process: install.Api becomes a FakeApi."""
    state = State(host)
    real = inst.Api
    inst.Api = lambda base_url, token=None, ssl_context=None: FakeApi(state, base_url, token=token, ssl_context=ssl_context)
    try:
        yield state
    finally:
        inst.Api = real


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


def sources() -> dict[str, str]:
    """What the installer uploads by default: each plugin with the core bundle embedded."""
    bundle = inst.build_bundle()
    return {name: inst.bundle_plugin((ROOT / name).read_text(encoding="utf-8"), bundle)
            for name in ("filter.py", "tool.py", "action.py", "event.py")}


def expect_exit(fn, needle: str):
    try:
        fn()
    except SystemExit as exc:
        assert needle.lower() in str(exc).lower(), str(exc)[:300]
    else:
        raise AssertionError("no SystemExit raised")


def flat(out: str) -> list[str]:
    return [" ".join(l.split()) for l in out.splitlines()]


# --------------------------------------------------------------------------- install

def test_fresh_install() -> None:
    src = sources()
    with fake_api() as state:
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        assert code == 0, out
        posts = {p: b for m, p, b in state.writes()}
        assert posts.get("/api/v1/tools/create") == {
            "id": "blackhole_recall", "name": inst.TOOL_NAME, "content": src["tool.py"],
            "meta": {"description": inst.TOOL_DESCRIPTION},
            "access_grants": [dict(inst.PUBLIC_GRANT)]}, "exact tool create payload"
        created = {b["id"]: b for m, p, b in state.writes() if p == "/api/v1/functions/create"}
        assert set(created) == {"blackhole_filter", "blackhole_action", "blackhole_event"}
        for fid, name, description, file in (
                ("blackhole_filter", inst.FILTER_NAME, inst.FILTER_DESCRIPTION, "filter.py"),
                ("blackhole_action", inst.ACTION_NAME, inst.ACTION_DESCRIPTION, "action.py"),
                ("blackhole_event", inst.EVENT_NAME, inst.EVENT_DESCRIPTION, "event.py")):
            assert created[fid] == {"id": fid, "name": name, "content": src[file],
                                    "meta": {"description": description}}, f"exact create payload {fid}"
        # toggles: filter and action active+global, event active only
        assert state.functions["blackhole_filter"]["is_active"] and state.functions["blackhole_filter"]["is_global"]
        assert state.functions["blackhole_action"]["is_active"] and state.functions["blackhole_action"]["is_global"]
        assert state.functions["blackhole_event"]["is_active"] and not state.functions["blackhole_event"]["is_global"]
        toggles = [p for _, p, _ in state.writes() if "/toggle" in p]
        assert sorted(toggles) == [
            "/api/v1/functions/id/blackhole_action/toggle",
            "/api/v1/functions/id/blackhole_action/toggle/global",
            "/api/v1/functions/id/blackhole_event/toggle",
            "/api/v1/functions/id/blackhole_filter/toggle",
            "/api/v1/functions/id/blackhole_filter/toggle/global"], str(toggles)
        lines = flat(out)
        assert sum(1 for l in lines if "created" in l) == 4, out

        # second run: nothing written, all unchanged
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        assert code == 0 and state.writes()[before:] == [], "reinstall: no writes at all"
        unchanged = [l for l in flat(out) if "unchanged" in l]
        assert len(unchanged) == 4, out
        assert not any("created" in l or "updated" in l for l in flat(out))


def test_preserves_admin_edits() -> None:
    with fake_api() as state:
        run(FAKE_URL, "--token", ADMIN_JWT)
        fn = state.functions["blackhole_filter"]
        fn["meta"]["manifest"] = {"x": 1}
        state.tools["blackhole_recall"]["access_grants"].append(grant("group", "g2", "write", "blackhole_recall"))
        state.tools["blackhole_recall"]["meta"]["manifest"] = {"y": 2}

        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        writes = state.writes()[before:]
        assert code == 0 and writes == [], f"no writes needed: {writes}"
        assert "access_grants" not in json.dumps(writes)
        assert len(state.tools["blackhole_recall"]["access_grants"]) == 2

        # an admin de-globalized the filter: the installer re-globals it (installer-owned)
        state.functions["blackhole_filter"]["is_global"] = False
        state.functions["blackhole_action"]["is_active"] = False
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        toggles = [p for _, p, _ in state.writes()[before:]]
        assert code == 0
        assert sorted(toggles) == ["/api/v1/functions/id/blackhole_action/toggle",
                                   "/api/v1/functions/id/blackhole_filter/toggle/global"], str(toggles)
        assert not any("blackhole_event" in p for p in toggles)

        # an admin GLOBALIZED the event: the installer leaves it alone
        state.functions["blackhole_event"]["is_global"] = True
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        assert code == 0 and state.writes()[before:] == [], "event: admin global toggle is never reverted"


def test_partial_and_toggles() -> None:
    # stale function content, inactive filter, event active but not global
    with fake_api() as state:
        state.functions["blackhole_filter"] = {"id": "blackhole_filter", "name": "Old", "content": "old",
                                               "type": "filter", "meta": {"description": "old"},
                                               "is_active": False, "is_global": True}
        state.functions["blackhole_event"] = {"id": "blackhole_event", "name": inst.EVENT_NAME,
                                              "content": stored(sources()["event.py"]),
                                              "type": "filter", "meta": {"description": inst.EVENT_DESCRIPTION},
                                              "is_active": True, "is_global": False}
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        writes = state.writes()
        assert code == 0
        updates = {p: b for _, p, b in writes if p.endswith("/update")}
        assert set(updates) == {"/api/v1/functions/id/blackhole_filter/update"}, str(set(updates))
        created_paths = {p for _, p, _ in writes if p.endswith("/create")}
        assert created_paths == {"/api/v1/functions/create", "/api/v1/tools/create"}, str(created_paths)
        stale = updates["/api/v1/functions/id/blackhole_filter/update"]
        assert "access_grants" not in stale, "functions carry no grants in 0.12.3"
        assert stale["meta"] == {"description": inst.FILTER_DESCRIPTION}
        # the event was already active: no toggle at all for it
        assert not any("blackhole_event" in p for _, p, _ in writes if "/toggle" in p)
        # the filter's global state was already True: only the active toggle flips
        toggles = [p for _, p, _ in writes if "/toggle" in p]
        assert "/api/v1/functions/id/blackhole_filter/toggle" in toggles
        assert "/api/v1/functions/id/blackhole_filter/toggle/global" not in toggles
        # action created from scratch
        assert state.functions["blackhole_action"]["is_active"] and state.functions["blackhole_action"]["is_global"]
        assert "blackhole_recall" in state.tools


def test_scopes_and_prefix() -> None:
    with fake_api() as state:
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, "--functions-only")
        assert code == 0 and not state.tools and len(state.functions) == 3, out
    with fake_api() as state:
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, "--tool-only")
        assert code == 0 and not state.functions and set(state.tools) == {"blackhole_recall"}, out
    with fake_api() as state:
        run(FAKE_URL, "--token", ADMIN_JWT, "--id-prefix", "t_")
        assert set(state.functions) == {"t_blackhole_filter", "t_blackhole_action", "t_blackhole_event"}
        assert set(state.tools) == {"t_blackhole_recall"}
    expect_exit(lambda: inst.Ids("Bad-"), "id-prefix")


def test_private() -> None:
    with fake_api() as state:
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, "--private")
        assert code == 0, out
        tool = state.tools["blackhole_recall"]
        assert tool["access_grants"] == [], "--private creates the tool without a public grant"
        # update never sends access_grants for a private tool
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, "--private")
        writes = state.writes()[before:]
        assert code == 0 and writes == [], f"private reinstall: no writes: {writes}"
        # a public run then adds the grant on top of the existing ones
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        writes = state.writes()[before:]
        assert code == 0 and [p for _, p, _ in writes] == ["/api/v1/tools/id/blackhole_recall/access/update"], str(writes)
        assert {p: b for _, p, b in writes}["/api/v1/tools/id/blackhole_recall/access/update"] == \
            {"access_grants": [dict(inst.PUBLIC_GRANT)]}, str(writes)


def test_update_sends_grants_via_access_update() -> None:
    src = sources()
    with fake_api() as state:
        # a stale tool with no grants: content and sharing each need their own write
        state.tools["blackhole_recall"] = {"id": "blackhole_recall", "name": inst.TOOL_NAME,
                                           "content": stored("stale"), "meta": {"description": inst.TOOL_DESCRIPTION},
                                           "is_active": True, "access_grants": []}
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        assert code == 0, out
        writes = {p: b for _, p, b in state.writes()}
        update = writes["/api/v1/tools/id/blackhole_recall/update"]
        assert "access_grants" not in update, "0.13.3 /update no longer carries the field"
        assert update["content"] == src["tool.py"]
        assert writes["/api/v1/tools/id/blackhole_recall/access/update"] == {"access_grants": [dict(inst.PUBLIC_GRANT)]}
        stored_grants = state.tools["blackhole_recall"]["access_grants"]
        assert inst._grant_key(inst.PUBLIC_GRANT) in {inst._grant_key(g) for g in stored_grants}, str(stored_grants)


def test_update_merges_existing_nonpublic_grants() -> None:
    # /access/update replaces every grant for the resource, so this merge (the
    # admin's existing non-public grant + the public one) is the only thing that
    # keeps hand-added sharing from being wiped by a re-install. Every other test
    # seeds grants as [] or already-public, so that branch never ran there.
    state_row = grant("group", "g2", "read", "blackhole_recall")
    with fake_api() as state:
        state.tools["blackhole_recall"] = {"id": "blackhole_recall", "name": inst.TOOL_NAME,
                                           "content": stored(sources()["tool.py"]),
                                           "meta": {"description": inst.TOOL_DESCRIPTION},
                                           "is_active": True, "access_grants": [state_row]}
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        assert code == 0, out
        tool_writes = [(m, p, b) for m, p, b in state.writes() if "/tools/id/" in p]
        expected = {"access_grants": [{"principal_type": "group", "principal_id": "g2", "permission": "read"},
                                       dict(inst.PUBLIC_GRANT)]}
        assert tool_writes == [("POST", "/api/v1/tools/id/blackhole_recall/access/update", expected)], str(tool_writes)
        stored_grants = state.tools["blackhole_recall"]["access_grants"]
        assert stored_grants == [state_row, grant("user", "*", "read", "blackhole_recall")], \
            f"both grants survive the replace: {stored_grants}"


def test_inactive_tool_is_reenabled() -> None:
    with fake_api() as state:
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        assert code == 0, out
        state.tools["blackhole_recall"]["is_active"] = False
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        assert code == 0, out
        assert state.writes()[before:] == [("POST", "/api/v1/tools/id/blackhole_recall/toggle", {})], \
            f"exactly one toggle: {state.writes()[before:]}"
        assert state.tools["blackhole_recall"]["is_active"] is True
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        assert code == 0 and state.writes()[before:] == [], "third run: the tool is already active"


def test_refused_toggle_is_reported_not_fatal() -> None:
    # A host with BYPASS_ADMIN_ACCESS_CONTROL=false and a tool owned by another
    # account: /update and /access/update answer for a plain admin, but the
    # toggle route is refused with 403 (routers/tools.py:377). The install must
    # not abort: both earlier writes have landed and the refusal is reported.
    src = sources()
    with fake_api() as state:
        state.tool_toggle_refused = True
        state.tools["blackhole_recall"] = {"id": "blackhole_recall", "name": inst.TOOL_NAME,
                                           "content": stored("stale"),
                                           "meta": {"description": inst.TOOL_DESCRIPTION},
                                           "is_active": False, "access_grants": []}
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        assert code == 0, "a refused toggle must not abort an otherwise-successful install"
        tool_writes = [(m, p, b) for m, p, b in state.writes() if "/tools/id/" in p]
        assert [p for _, p, _ in tool_writes] == [
            "/api/v1/tools/id/blackhole_recall/update",
            "/api/v1/tools/id/blackhole_recall/access/update",
            "/api/v1/tools/id/blackhole_recall/toggle"], str(tool_writes)
        assert tool_writes[0][2] == {"id": "blackhole_recall", "name": inst.TOOL_NAME,
                                     "content": src["tool.py"],
                                     "meta": {"description": inst.TOOL_DESCRIPTION}}, \
            "the content update was posted before the refused toggle"
        assert tool_writes[1][2] == {"access_grants": [dict(inst.PUBLIC_GRANT)]}, \
            "the grant write was posted before the refused toggle"
        assert state.tools["blackhole_recall"]["access_grants"] == \
            [grant("user", "*", "read", "blackhole_recall")], "the grant write landed"
        assert state.tools["blackhole_recall"]["is_active"] is False, "the refused toggle did not flip"
        lines = flat(out)
        assert [l for l in lines if "updated" in l and l.startswith("tool")] == [
            f"tool updated blackhole_recall ({len(src['tool.py'])} bytes, shared, not re-enabled (toggle refused))"], out


def test_0123_host_shape() -> None:
    with fake_api(host="0.12.3") as state:
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        assert code == 0, out
        assert "is_active" not in state.tools["blackhole_recall"], "0.12.3 tools have no is_active key"
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        assert code == 0 and state.writes()[before:] == [], f"0.12.3 reinstall: no writes: {state.writes()[before:]}"
        assert not any(p.endswith("/tools/id/blackhole_recall/toggle") for _, p, _ in state.writes()), \
            "0.12.3 has no tool toggle route: the installer never calls it"


def test_function_missing_is_active_makes_no_toggle() -> None:
    # A function read-back whose JSON omits is_active (0.12.3 functions carry no
    # is_active key) must not be read as inactive: the toggle would flip a working
    # function off. Mirrors the tool pin in test_0123_host_shape.
    with fake_api() as state:
        src = sources()
        state.functions["blackhole_filter"] = {
            "id": "blackhole_filter", "name": inst.FILTER_NAME,
            "content": stored(src["filter.py"]), "type": "filter",
            "meta": {"description": inst.FILTER_DESCRIPTION},
            "is_global": True}
        code, out = run(FAKE_URL, "--token", ADMIN_JWT)
        assert code == 0, out
        toggles = [p for _, p, _ in state.writes() if "/toggle" in p]
        assert not any("blackhole_filter" in p for p in toggles), \
            f"keyless filter: no toggle: {toggles}"
        assert any(l.startswith("function unchanged blackhole_filter") for l in flat(out)), out


def test_missing_sources() -> None:
    with fake_api() as state, tempfile.TemporaryDirectory() as empty:
        expect_exit(lambda: run(FAKE_URL, "--token", ADMIN_JWT, source_dir=pathlib.Path(empty)),
                   "does not exist")
        assert state.calls == [], "fails before touching the server"
    # --tool-only only needs tool.py
    with fake_api() as state, tempfile.TemporaryDirectory() as tmp:
        (pathlib.Path(tmp) / "tool.py").write_text((ROOT / "tool.py").read_text(encoding="utf-8"))
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, "--tool-only", source_dir=pathlib.Path(tmp))
        assert code == 0 and not state.functions, out


def test_uninstall() -> None:
    with fake_api() as state:
        run(FAKE_URL, "--token", ADMIN_JWT)
        state.tools["other_tool"] = {"id": "other_tool", "name": "x", "content": "", "meta": {},
                                     "access_grants": []}
        state.functions["other_fn"] = {"id": "other_fn", "name": "y", "content": "", "meta": {},
                                       "is_active": True, "is_global": True, "access_grants": []}
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, "--uninstall")
        writes = state.writes()[before:]
        assert code == 0 and set(state.tools) == {"other_tool"} and set(state.functions) == {"other_fn"}
        assert sorted(p for _, p, _ in writes if p.endswith("/delete")) == sorted([
            "/api/v1/functions/id/blackhole_filter/delete",
            "/api/v1/functions/id/blackhole_action/delete",
            "/api/v1/functions/id/blackhole_event/delete",
            "/api/v1/tools/id/blackhole_recall/delete"])
        assert "blackhole_* database tables are not touched" in out, "uninstall says the tables stay"
        # idempotent, missing resources reported absent
        before = len(state.writes())
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, "--uninstall")
        assert code == 0 and state.writes()[before:] == [] and out.count("absent") == 4, out
    # uninstall needs no source files
    with fake_api() as state, tempfile.TemporaryDirectory() as tmp:
        run(FAKE_URL, "--token", ADMIN_JWT)
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, "--uninstall", source_dir=pathlib.Path(tmp))
        assert code == 0, out
    # scoped uninstall
    with fake_api() as state:
        run(FAKE_URL, "--token", ADMIN_JWT)
        run(FAKE_URL, "--token", ADMIN_JWT, "--uninstall", "--functions-only")
        assert not state.functions and state.tools, "scoped uninstall keeps the tool"


def test_auth_flows() -> None:
    with fake_api() as state:
        code, out = run(FAKE_URL, "--email", "admin@x", "--password", "pw")
        assert code == 0 and "Signed in as admin@x" in out, out[:200]
    with fake_api() as state:
        code, out = run(FAKE_URL, "--token", ADMIN_KEY, "--functions-only")
        assert code == 0 and "an API key" in out, out[:200]
    with fake_api() as state:
        expect_exit(lambda: run(FAKE_URL, "--token", USER_KEY), "not an admin")
        assert state.calls and all(m == "GET" for m, _, _ in state.calls), "admin check precedes any write"
    with fake_api() as state:
        expect_exit(lambda: run(FAKE_URL, "--token", "garbage"), "rejected")


def test_credentials() -> None:
    # .env parsing
    with tempfile.TemporaryDirectory() as tmp:
        env_file = pathlib.Path(tmp) / ".env"
        env_file.write_text("# c\nexport JWT='a.b.c'\nOPENWEBUI_URL=\"https://chat.example.com/\"\n"
                            "PASSWORD=pa=ss#x\n  SPACED = v w  \nnot a pair\n", encoding="utf-8")
        dotenv = inst.load_dotenv(env_file)
        assert dotenv.get("JWT") == "a.b.c" and dotenv.get("PASSWORD") == "pa=ss#x"
        assert dotenv.get("SPACED") == "v w" and "not a pair" not in dotenv.values()
        with clean_env():
            assert inst.setting(dotenv, "token") == "a.b.c"
            os.environ["OPENWEBUI_TOKEN"] = "from-env"
            assert inst.setting(dotenv, "token") == "from-env"
        assert inst.load_dotenv(pathlib.Path(tmp) / "missing") == {}

    # credential precedence: CLI flags > environment > .env, a token beats email+password
    cli = {"token": "cli-token"}
    env = {"token": "env-token"}
    file = {"token": "file-token", "email": "f@x", "password": "pw"}
    assert inst.choose_credential(cli, env, file)[:2] == ("token", "cli-token")
    assert inst.choose_credential({}, env, file)[:2] == ("token", "env-token")
    mode, _, email, password = inst.choose_credential({"email": "a@x"}, env, file)
    assert (mode, email, password) == ("password", "a@x", "pw")
    mode, _, email, password = inst.choose_credential({"password": "cli-pw"}, {}, file)
    assert (mode, email, password) == ("password", "f@x", "cli-pw")
    mode, _, email, password = inst.choose_credential({"password": "cli-pw"}, {}, {"email": "f@x"})
    assert (mode, email, password) == ("password", "f@x", "cli-pw"), \
        "--password with only an email in .env still resolves the email"
    assert inst.choose_credential({}, {}, {})[0] is None

    # end to end: a .env in the cwd supplies URL *and* token; the environment beats the token
    with fake_api() as state, tempfile.TemporaryDirectory() as tmp, clean_env():
        (pathlib.Path(tmp) / ".env").write_text("OPENWEBUI_URL=http://dotenv-url.example\nJWT=garbage\n", encoding="utf-8")
        cwd = os.getcwd()
        os.chdir(tmp)
        try:
            os.environ["OPENWEBUI_TOKEN"] = ADMIN_JWT
            with contextlib.redirect_stdout(io.StringIO()):
                code = inst.main([])
            assert code == 0 and len(state.functions) == 3
            assert "http://dotenv-url.example" in state.base_urls, \
                "the base URL came from the cwd .env, not from the http://localhost:8080 default"
        finally:
            os.chdir(cwd)


def test_tls() -> None:
    insecure = inst.build_ssl_context(insecure=True)
    assert insecure.verify_mode == ssl.CERT_NONE and not insecure.check_hostname
    default = inst.build_ssl_context()
    assert default.verify_mode == ssl.CERT_REQUIRED and default.check_hostname
    expect_exit(lambda: inst.build_ssl_context(ca_bundle="/nonexistent/ca.pem"), "does not exist")
    if not shutil.which("openssl"):
        pytest.skip("TLS integration: openssl not installed")
    with tempfile.TemporaryDirectory() as tmp:
        cert, key, conf = (pathlib.Path(tmp) / n for n in ("cert.pem", "key.pem", "openssl.cnf"))
        # A config file, not -subj/-addext: a relocated conda openssl looks for its own openssl.cnf.
        conf.write_text("[req]\ndistinguished_name = dn\nx509_extensions = v3\nprompt = no\n[dn]\nCN = localhost\n"
                        "[v3]\nsubjectAltName = DNS:localhost,IP:127.0.0.1\n", encoding="utf-8")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-keyout", str(key), "-out", str(cert), "-config", str(conf)],
                       check=True, capture_output=True)
        state = State()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert), str(key))
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        url = f"https://localhost:{httpd.server_port}"
        try:
            expect_exit(lambda: inst.Api(url).get("/api/v1/auths/"), "--ca-bundle")
            code, out = run(url, "--token", ADMIN_JWT, "--ca-bundle", str(cert))
            assert code == 0 and len(state.functions) == 3, out[-600:]
            code, out = run(url, "--token", ADMIN_JWT, "--insecure")
            assert code == 0 and "TLS verification is OFF" in out, out[-600:]
        finally:
            httpd.shutdown()
            httpd.server_close()


def test_smoke_subprocess() -> None:
    """The real CLI, run as a subprocess: argparse and exit codes (no server)."""
    clean = {k: v for k, v in os.environ.items()
             if k not in {n for names in inst.ENV_KEYS.values() for n in names}}
    exe = [sys.executable, str(ROOT / "install.py")]
    help_res = subprocess.run(exe + ["--help"], env=clean, capture_output=True, text=True)
    assert help_res.returncode == 0 and "usage" in help_res.stdout.lower(), help_res.stdout[:100]
    no_cred = subprocess.run(exe + ["--base-url", "http://127.0.0.1:9"], env=clean,
                             capture_output=True, text=True, cwd=str(ROOT))
    assert no_cred.returncode == 2 and "usage" in no_cred.stderr, (
        f"smoke: no credential -> argparse exit 2 (hermetic: a .env credential would change the exit), "
        f"rc={no_cred.returncode} {no_cred.stderr[:100]}")
    missing = subprocess.run(exe + ["--token", "x", "--base-url", "http://127.0.0.1:9",
                                    "--source-dir", "/nonexistent"],
                             env=clean, capture_output=True, text=True, cwd=str(ROOT))
    assert missing.returncode != 0, f"missing source dir -> non-zero exit (rc={missing.returncode})"


def test_installer_is_stdlib_only() -> None:
    import ast
    tree = ast.parse((ROOT / "install.py").read_text(encoding="utf-8"))
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    assert modules <= set(sys.stdlib_module_names), f"non-stdlib imports: {modules - set(sys.stdlib_module_names)}"


def test_plugins_directory_is_gone() -> None:
    assert not (ROOT / "plugins").exists(), "the source plugins/ directory should be flattened"


# --------------------------------------------------------------------------- core bundle

def test_export_dir_writes_bundled_files_offline(tmp_path) -> None:
    code, out = run("http://127.0.0.1:9", "--export-dir", str(tmp_path))  # nothing listens: must not connect
    assert code == 0, out
    src = sources()
    for name in ("filter.py", "tool.py", "action.py", "event.py"):
        assert (tmp_path / name).read_text(encoding="utf-8") == src[name]


def test_no_bundle_uploads_plain_files() -> None:
    with fake_api() as state:
        code, out = run(FAKE_URL, "--token", ADMIN_JWT, "--no-bundle")
        assert code == 0, out
        assert state.tools["blackhole_recall"]["content"] == stored((ROOT / "tool.py").read_text(encoding="utf-8"))
        assert "pip-installed" in out


def test_bundle_is_deterministic_and_covers_the_package() -> None:
    a, b = inst.build_bundle(), inst.build_bundle()
    assert a == b, "same checkout -> same bundle (keeps re-installs `unchanged`)"
    names = set(inst.core_sources())
    assert {"open_webui_blackhole.__init__", "open_webui_blackhole.host", "open_webui_blackhole.om.runtime",
            "open_webui_blackhole.om.agents.__init__", "open_webui_blackhole.compile.__init__"} <= names
    assert inst.replace_imports(a) == a, "Open WebUI's import rewrite must not alter the bundle"


def test_bundle_carries_current_core_version() -> None:
    # A newer core must replace the live one: bootstrap compares this tuple.
    assert "_BLACKHOLE_BUNDLE_VERSION = (0, 1, 1)" in inst.build_bundle()
    assert inst.core_version(inst.core_sources()) == (0, 1, 1)


BUNDLE_PROBE = r"""
import asyncio, base64, hashlib, importlib.util, json, sys, types, zlib
sys.modules['open_webui'] = None          # no host: the plain-import fallback paths
class _NoInstalledCore:                   # hide any pip/editable install, like a stock image
    def find_spec(self, name, path=None, target=None):
        if name.split('.')[0] == 'open_webui_blackhole' and not any(hasattr(f, 'blackhole_bundle') for f in sys.meta_path):
            raise ImportError('not installed')
sys.meta_path.insert(0, _NoInstalledCore())
root = sys.argv[2]
spec = importlib.util.spec_from_file_location('inst', sys.argv[1]); inst = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inst)
bundle = inst.build_bundle()
try:
    import open_webui_blackhole  # noqa: F401
    raise SystemExit('core importable before the bundle: the probe is not isolated')
except ImportError:
    pass

def load(name, bundle_text, kind='function'):
    src = inst.replace_imports(inst.bundle_plugin(open(root + '/' + name).read(), bundle_text, name))
    m = types.ModuleType(kind + '_' + name)     # what Open WebUI's loader does: exec into a fresh module
    exec(compile(src, name, 'exec'), m.__dict__)
    return m

def alt_bundle(digest, version, mutate=None):
    sources = inst.core_sources()
    if mutate:
        mutate(sources)
    blob = base64.b85encode(zlib.compress(json.dumps(sources, sort_keys=True).encode())).decode()
    return (f"_BLACKHOLE_BUNDLE_DIGEST = {digest!r}\n_BLACKHOLE_BUNDLE_VERSION = {version!r}\n"
            f'_BLACKHOLE_BUNDLE = "{blob}"\n' + open(root + '/bootstrap.py').read())

out = {}
mods = {n: load(n, bundle, 'tool' if n == 'tool.py' else 'function') for n in ('filter.py', 'tool.py', 'action.py', 'event.py')}
pkg = sys.modules['open_webui_blackhole']; host = sys.modules['open_webui_blackhole.host']
runtime = sys.modules['open_webui_blackhole.om.runtime']
out['core'] = all(m._CORE for m in mods.values())
out['one_task_set'] = mods['filter.py']._TASKS is host.BACKGROUND_TASKS
out['origin'] = pkg.__spec__.origin.startswith('<blackhole-bundle>')
out['version'] = pkg.__version__
out['no_inherited_future'] = 'annotations' not in vars(pkg)  # __init__ has no __future__ import of its own
src = inst.bundle_plugin(open(root + '/filter.py').read(), bundle)
out['frontmatter_title'] = src.startswith('\"\"\"\ntitle: Blackhole\n')
live = pkg.__blackhole_bundle__
v = tuple(pkg.__blackhole_bundle_version__)

# 1. a broken newer bundle: old package and finder restored, and the plugin still loads (no-op).
def boom(srcs): srcs['open_webui_blackhole.om.runtime'] += '\nraise RuntimeError("bad core")\n'
broken = load('filter.py', alt_bundle('broken', v + (1,), boom))
out['broken_restored'] = sys.modules['open_webui_blackhole'] is pkg and sys.modules['open_webui_blackhole.host'] is host \
    and pkg.__blackhole_bundle__ == live and sum(hasattr(f, 'blackhole_bundle') for f in sys.meta_path) == 1
out['broken_plugin_loads_as_noop'] = broken._CORE is True  # it imports the restored, working core

# 2. an older bundle loading later never replaces the newer one.
load('tool.py', alt_bundle('older', (0, 0, 1)), 'tool')
out['downgrade_refused'] = sys.modules['open_webui_blackhole'] is pkg

# 3. upgrade: replaced in place, live tasks and the in-flight guard carried over.
async def upgrade():
    t = asyncio.create_task(asyncio.sleep(0.2)); host.BACKGROUND_TASKS.add(t)
    runtime._DEFAULT_GUARD.begin('chat-1')
    load('filter.py', alt_bundle('newer', v + (1,)))
    new_host = sys.modules['open_webui_blackhole.host']; new_rt = sys.modules['open_webui_blackhole.om.runtime']
    out['replaced'] = new_host is not host and sys.modules['open_webui_blackhole'].__blackhole_bundle__ == 'newer'
    out['task_carried'] = t in new_host.BACKGROUND_TASKS
    out['guard_shared'] = new_rt._DEFAULT_GUARD.begin('chat-1') is False  # still claimed by the old generation
    runtime._DEFAULT_GUARD.end('chat-1')
    out['guard_release_seen'] = new_rt._DEFAULT_GUARD.begin('chat-1') is True
    await t
asyncio.run(upgrade())
print(json.dumps(out))
"""


def test_bundled_plugins_load_without_the_package_installed(tmp_path) -> None:
    """Fresh interpreter, no core on the path: bundled plugins work, and swaps are safe."""
    result = subprocess.run([sys.executable, "-I", "-c", BUNDLE_PROBE, str(ROOT / "install.py"), str(ROOT)],
                            cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-3000:]
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out == {"core": True, "one_task_set": True, "origin": True, "version": "0.1.1", "no_inherited_future": True,
                   "frontmatter_title": True, "broken_restored": True, "broken_plugin_loads_as_noop": True,
                   "downgrade_refused": True, "replaced": True, "task_carried": True, "guard_shared": True,
                   "guard_release_seen": True}, out


def test_hook_change_changes_the_digest(tmp_path) -> None:
    hook = tmp_path / "bootstrap.py"
    hook.write_text(inst.BOOTSTRAP.read_text(encoding="utf-8") + "\n# tweak\n", encoding="utf-8")
    digest = lambda b: b.split("\n", 1)[0]
    assert digest(inst.build_bundle(bootstrap=hook)) != digest(inst.build_bundle())


def test_unchanged_check_ignores_blob_recompression() -> None:
    desired = sources()["tool.py"]
    recompressed = re.sub(r'^_BLACKHOLE_BUNDLE = "[^"]*"$', '_BLACKHOLE_BUNDLE = "OTHERZLIB"', desired, flags=re.M)
    assert inst.same_content(inst.replace_imports(recompressed), desired)
    tampered = recompressed.replace("_BLACKHOLE_BUNDLE_DIGEST = '", "_BLACKHOLE_BUNDLE_DIGEST = 'x", 1)
    assert not inst.same_content(inst.replace_imports(tampered), desired), "a digest change is a real change"


def test_export_dir_rejects_uninstall(tmp_path) -> None:
    with pytest.raises(SystemExit):
        run("http://127.0.0.1:9", "--export-dir", str(tmp_path), "--uninstall")
