#!/usr/bin/env python
"""Unit tests for install.py's credential handling.

Deployment usually has a JWT or an API key rather than an admin password, and
the two answer differently: `/auths/` is a human-session endpoint (an API key is
refused there by design), so the admin check falls back to an admin-only route.
These tests pin that logic without a server.

  python tests/install_test.py
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import pathlib
import ssl
import subprocess
import sys
import tempfile
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("iv_install", ROOT / "install.py")
iv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iv)

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -> {detail}"))


class FakeApi(iv.Api):
    """Answers per path from a table; anything else raises 404."""

    def __init__(self, table: dict[str | tuple[str, str], tuple[int, object]]):
        super().__init__("http://fake", token="x")
        self.table = table
        self.calls: list[str] = []
        self.posts: list[tuple[str, str, object | None]] = []

    def call(self, method: str, path: str, body=None):
        if method == "GET":
            self.calls.append(path)
            status, body = self.table.get(path, (404, None))
            if status >= 400:
                raise iv.ApiError(status, "GET", path, str(body))
            return body
        self.posts.append((method, path, body))
        status, result = self.table.get((method, path), (200, {}))
        if status >= 400:
            raise iv.ApiError(status, method, path, str(result))
        return result


def expect_exit(fn, needle: str, name: str) -> None:
    try:
        fn()
    except SystemExit as exc:
        check(needle.lower() in str(exc).lower(), name, str(exc)[:160])
    else:
        check(False, name, "no SystemExit raised")


def main() -> int:
    # 1. a JWT: /auths/ answers directly
    jwt = FakeApi({"/api/v1/auths/": (200, {"email": "a@b.c", "role": "admin"})})
    who = iv.identify(jwt)
    check(who.get("role") == "admin", "JWT: identity comes from /auths/", str(who))
    check(jwt.calls == ["/api/v1/auths/"], "JWT: no fallback probe needed", str(jwt.calls))

    # 2. an API key: /auths/ refuses a non-human session, the admin route proves it
    key = FakeApi({
        "/api/v1/auths/": (403, {"detail": "A human session is required."}),
        "/api/v1/users/?page=1": (200, {"data": []}),
    })
    who = iv.identify(key)
    check(who.get("role") == "admin", "API key: admin proven via an admin-only route", str(who))
    check(key.calls[0] == "/api/v1/auths/", "API key: tries the session route first", str(key.calls))

    # 3. an API key that is not an admin
    nonadmin = FakeApi({
        "/api/v1/auths/": (403, {"detail": "A human session is required."}),
        "/api/v1/users/?page=1": (403, {"detail": "forbidden"}),
    })
    expect_exit(lambda: iv.identify(nonadmin), "not an admin", "non-admin key: refused with a clear message")

    # 4. a bad/expired credential
    bad = FakeApi({"/api/v1/auths/": (401, {"detail": "invalid"})})
    expect_exit(lambda: iv.identify(bad), "rejected", "bad token: refused with a clear message")

    # 5. an unrelated server error is not swallowed
    broken = FakeApi({"/api/v1/auths/": (500, {"detail": "boom"})})
    try:
        iv.identify(broken)
    except iv.ApiError as exc:
        check(exc.status == 500, "server error: raised, not mistaken for a credential problem", str(exc)[:80])
    else:
        check(False, "server error: raised, not mistaken for a credential problem", "no ApiError")

    # 6. an API-key token is recognised by its prefix, for the user-facing note
    check(iv.Api("http://x", token="sk-abc").token.startswith("sk-"), "token: sk- prefix identifies an API key")

    # 7. .env parsing: aliases, `export`, quotes, comments, no interpolation
    with tempfile.TemporaryDirectory() as tmp:
        env_file = pathlib.Path(tmp) / ".env"
        env_file.write_text(
            "# a comment\n"
            "export JWT='a.b.c'\n"
            'OPENWEBUI_URL="https://chat.example.com/"\n'
            "PASSWORD=pa=ss#not-a-comment\n"
            "  SPACED = value with spaces  \n"
            "not a pair\n"
        )
        dotenv = iv.load_dotenv(env_file)
        check(dotenv.get("JWT") == "a.b.c", ".env: quotes and `export` handled", dotenv.get("JWT"))
        check(dotenv.get("OPENWEBUI_URL") == "https://chat.example.com/", ".env: quoted URL")
        check(dotenv.get("PASSWORD") == "pa=ss#not-a-comment", ".env: `=` and `#` inside a value survive")
        check(dotenv.get("SPACED") == "value with spaces", ".env: whitespace trimmed both sides")
        check("not a pair" not in dotenv.values(), ".env: lines without `=` ignored")
        check(iv.setting(dotenv, "token") == "a.b.c", "setting(): the JWT alias is understood")
        check(iv.setting(dotenv, "base_url") == "https://chat.example.com/", "setting(): URL alias")

        # the real environment wins over .env
        os.environ["OPENWEBUI_TOKEN"] = "from-env"
        try:
            check(iv.setting(dotenv, "token") == "from-env", "setting(): environment beats .env")
        finally:
            del os.environ["OPENWEBUI_TOKEN"]

        check(iv.load_dotenv(pathlib.Path(tmp) / "missing") == {}, ".env: a missing file is not an error")

    # 7b. credential precedence: CLI > environment > .env, token beats password per layer
    cli = {"token": "cli-token", "email": None, "password": None}
    env = {"token": "env-token", "email": None, "password": None}
    file = {"token": "file-token", "email": "f@x", "password": "pw"}
    check(iv.choose_credential(cli, env, file)[:2] == ("token", "cli-token"),
          "priority: an explicit --token wins over env and .env")
    # A flag on the command line is an explicit choice, so it wins over the
    # environment; the password may still come from a lower layer.
    mode, token, email, password = iv.choose_credential(
        {"token": None, "email": "a@x", "password": None}, env, file)
    check(mode == "password" and email == "a@x" and password == "pw",
          "priority: an explicit --email selects the password flow", f"{mode} {email} {password}")
    check(iv.choose_credential({"token": None, "email": None, "password": "pw"}, {"token": None, "email": None, "password": None}, file)[:2]
          == ("password", None), "priority: --password beats a token in .env (the stale .env trap)")
    mode, token, email, password = iv.choose_credential(
        {"token": None, "email": None, "password": None}, {"token": None, "email": None, "password": None}, file)
    check(mode == "token" and token == "file-token", "priority: .env alone works and prefers its token", f"{mode} {token}")
    only_creds = {"email": "f@x", "password": "pw"}
    mode, token, email, password = iv.choose_credential({}, {}, only_creds)
    check(mode == "password" and email == "f@x" and password == "pw",
          "priority: email/password in .env works", f"{mode} {email}")
    mode, token, email, password = iv.choose_credential(
        {"token": None, "email": None, "password": "cli-pw"}, {}, {"email": "f@x"})
    check(mode == "password" and email == "f@x" and password == "cli-pw",
          "priority: --password with only an email in .env still resolves the email", f"{mode} {email} {password}")
    check(iv.choose_credential({}, {}, {})[0] is None, "priority: nothing anywhere resolves to no credential")

    # Regression: .env keys are aliases (JWT=), and the layer must be normalised first.
    raw = {"JWT": "from-dotenv"}
    normalised = {name: iv._first(iv.ENV_KEYS[name], raw) for name in ("token", "email", "password")}
    check(iv.choose_credential({}, {}, normalised)[:2] == ("token", "from-dotenv"),
          "priority: a JWT= line in .env resolves without flags", str(normalised.get("token") is not None))

    # 8. SSL contexts
    insecure = iv.build_ssl_context(insecure=True)
    check(insecure.verify_mode == ssl.CERT_NONE and insecure.check_hostname is False,
          "ssl: --insecure disables verification")
    default = iv.build_ssl_context()
    check(default.verify_mode == ssl.CERT_REQUIRED and default.check_hostname is True,
          "ssl: the default context still verifies")
    expect_exit(lambda: iv.build_ssl_context(ca_bundle="/nonexistent/ca.pem"),
                "does not exist", "ssl: a missing --ca-bundle is reported, not ignored")

    # 10. the 0.13.3 API shape: /update drops access_grants from the write, so
    # sharing merges via /access/update (present on 0.12.3 too, one code path);
    # the tool lookup is a direct id fetch because 0.13.3's tool list hides
    # inactive tools.
    def post_paths(api):
        return [path for _, path, _ in api.posts]

    def post_bodies(api):
        return {path: body for _, path, body in api.posts}

    # 10a. an admin-disabled tool (invisible in 0.13.3's list): update, merge the
    # public grant, then re-enable it
    api = FakeApi({f"/api/v1/tools/id/{iv.TOOL_ID}":
                   (200, {"id": iv.TOOL_ID, "is_active": False, "access_grants": []})})
    iv.install_tool(api, True)
    check(post_paths(api) == [f"/api/v1/tools/id/{iv.TOOL_ID}/update",
                              f"/api/v1/tools/id/{iv.TOOL_ID}/access/update",
                              f"/api/v1/tools/id/{iv.TOOL_ID}/toggle"],
          "tool: a disabled tool is updated, granted, and re-enabled", str(post_paths(api)))
    check("access_grants" not in post_bodies(api)[f"/api/v1/tools/id/{iv.TOOL_ID}/update"],
          "tool: the 0.13.3 /update body carries no access_grants")

    # 10b. a 0.12.3-shape tool: no is_active key, already public -> update only
    api = FakeApi({f"/api/v1/tools/id/{iv.TOOL_ID}":
                   (200, {"id": iv.TOOL_ID, "access_grants": iv.PUBLIC_GRANT})})
    iv.install_tool(api, True)
    check(post_paths(api) == [f"/api/v1/tools/id/{iv.TOOL_ID}/update"],
          "tool: a 0.12.3-shape tool (no is_active, already public) -> update only",
          str(post_paths(api)))

    # 10c. a fresh instance: exactly one POST to /tools/create, per-principal rows
    api = FakeApi({})
    iv.install_tool(api, True)
    check(len(api.posts) == 1 and api.posts[0][:2] == ("POST", "/api/v1/tools/create"),
          "tool: a fresh instance -> exactly one POST to /tools/create", str(post_paths(api)))
    tool_create = api.posts[0][2]
    check(tool_create.get("access_grants") == iv.PUBLIC_GRANT,
          "tool: the create body carries the public grant", str(tool_create.get("access_grants")))
    check(all(set(g) == {"principal_type", "principal_id", "permission"}
              for g in tool_create.get("access_grants") or []),
          "tool: the create grants are per-principal rows, not a flat allow-all")

    # 10d. a private skill: update without grants, then the access merge
    api = FakeApi({f"/api/v1/skills/id/{iv.SKILL_ID}":
                   (200, {"version_id": "v1", "access_grants": []})})
    iv.install_skill(api, True)
    check(post_paths(api) == [f"/api/v1/skills/id/{iv.SKILL_ID}/update",
                              f"/api/v1/skills/id/{iv.SKILL_ID}/access/update"],
          "skill: a private skill is updated, then granted", str(post_paths(api)))
    body = post_bodies(api)[f"/api/v1/skills/id/{iv.SKILL_ID}/update"]
    check("access_grants" not in body and body.get("expected_version_id") == "v1",
          "skill: the /update body pins version_id and carries no access_grants", str(body))

    # 10e. a skill that is already public: the update only
    api = FakeApi({f"/api/v1/skills/id/{iv.SKILL_ID}":
                   (200, {"version_id": "v1", "access_grants": iv.PUBLIC_GRANT})})
    iv.install_skill(api, True)
    check(post_paths(api) == [f"/api/v1/skills/id/{iv.SKILL_ID}/update"],
          "skill: already public -> update only", str(post_paths(api)))

    # 10f. the create contract 0.13.3 enforces (models/access_grants.py): the
    # flat whole allow-all `access_control` ({"read": ["*"]}) is rejected with a
    # 403 by validate_access_grants, while per-principal rows are accepted on
    # 0.12.3 and 0.13.3 alike. A live server isn't reachable in-process, so the
    # documented rule is mirrored and pinned against the bodies we send.
    def accepted_by_0133(body):
        return (not isinstance(body.get("access_control"), dict)
                and all(set(g) <= {"principal_type", "principal_id", "permission"}
                        for g in body.get("access_grants") or []))

    api = FakeApi({})
    iv.install_skill(api, True)
    check(len(api.posts) == 1 and api.posts[0][:2] == ("POST", "/api/v1/skills/create"),
          "skill: a fresh instance -> exactly one POST to /skills/create", str(post_paths(api)))
    skill_create = api.posts[0][2]
    check(skill_create.get("access_grants") == iv.PUBLIC_GRANT and "access_control" not in skill_create,
          "skill: the create body sends per-principal rows, never a flat access_control",
          str(skill_create.get("access_grants")))
    check(accepted_by_0133({"id": iv.SKILL_ID, "access_grants": iv.PUBLIC_GRANT}),
          "contract: per-principal rows are what 0.12.3 and 0.13.3 both accept")
    check(not accepted_by_0133({"id": iv.SKILL_ID, "access_control": {"read": ["*"]}}),
          "contract: a flat allow-all access_control is what 0.13.3's create rejects")

    # 10g. a skill an admin switched off: /update alone leaves it disabled forever,
    # so re-enable it, mirroring install_tool (is_active + a toggle route exist on
    # 0.12.3 and 0.13.3 alike; the create path needs nothing, a new skill is active)
    api = FakeApi({f"/api/v1/skills/id/{iv.SKILL_ID}":
                   (200, {"version_id": "v1", "is_active": False, "access_grants": []}),
                   (f"POST", f"/api/v1/skills/id/{iv.SKILL_ID}/toggle"): (200, {})})
    iv.install_skill(api, True)
    check(post_paths(api) == [f"/api/v1/skills/id/{iv.SKILL_ID}/update",
                              f"/api/v1/skills/id/{iv.SKILL_ID}/access/update",
                              f"/api/v1/skills/id/{iv.SKILL_ID}/toggle"],
          "skill: a disabled skill is updated, granted, and re-enabled", str(post_paths(api)))
    check(api.posts[2] == ("POST", f"/api/v1/skills/id/{iv.SKILL_ID}/toggle", {}),
          "skill: the re-enable is a POST of {} to the skill toggle route", str(api.posts[2]))

    # 10h. /access/update REPLACES every grant: a re-install must send the existing
    # hand-added grants plus the public one, or it wipes sharing an admin set up.
    # Each row is rebuilt as the three grant keys (_plain_grants), so server-only
    # keys a host adds to a stored row (id, resource_type, created_at) are not
    # echoed back into the payload.
    existing_grant = {"principal_type": "group", "principal_id": "g2", "permission": "read"}
    expected_merge = {"access_grants": [existing_grant, *iv.PUBLIC_GRANT]}

    api = FakeApi({f"/api/v1/skills/id/{iv.SKILL_ID}":
                   (200, {"version_id": "v1", "access_grants": [existing_grant]})})
    iv.install_skill(api, True)
    check(post_paths(api) == [f"/api/v1/skills/id/{iv.SKILL_ID}/update",
                              f"/api/v1/skills/id/{iv.SKILL_ID}/access/update"],
          "skill: no is_active key in the payload -> no toggle POST", str(post_paths(api)))
    check(post_bodies(api)[f"/api/v1/skills/id/{iv.SKILL_ID}/access/update"] == expected_merge,
          "skill: the merge resends the existing grant plus the public one, exactly",
          str(post_bodies(api).get(f"/api/v1/skills/id/{iv.SKILL_ID}/access/update")))

    api = FakeApi({f"/api/v1/tools/id/{iv.TOOL_ID}":
                   (200, {"id": iv.TOOL_ID, "access_grants": [existing_grant]})})
    iv.install_tool(api, True)
    check(post_paths(api) == [f"/api/v1/tools/id/{iv.TOOL_ID}/update",
                              f"/api/v1/tools/id/{iv.TOOL_ID}/access/update"],
          "tool: hand-added grants survive the merge (an active tool is not toggled)",
          str(post_paths(api)))
    check(post_bodies(api)[f"/api/v1/tools/id/{iv.TOOL_ID}/access/update"] == expected_merge,
          "tool: the merge resends the existing grant plus the public one, exactly",
          str(post_bodies(api).get(f"/api/v1/tools/id/{iv.TOOL_ID}/access/update")))

    # 10j. a filter read-back with no is_active key: no toggle POST
    api = FakeApi({f"/api/v1/functions/id/{iv.FILTER_ID}":
                   (200, {"id": iv.FILTER_ID, "name": iv.FILTER_NAME,
                          "content": (ROOT / "filter.py").read_text(encoding="utf-8"),
                          "meta": {"description": iv.FILTER_DESCRIPTION},
                          "is_global": True})})
    iv.install_filter(api)
    check(not any(p.endswith("/toggle") for _, p, _ in api.posts),
          "filter: a read-back with no is_active key posts no toggle", str(post_paths(api)))



    # a seeded row carrying server-only keys is stripped to the three keys
    # before being posted back
    decorated = {**existing_grant, "id": "g-1", "resource_type": "skill", "resource_id": iv.SKILL_ID,
                  "created_at": 1}
    api = FakeApi({f"/api/v1/skills/id/{iv.SKILL_ID}":
                   (200, {"version_id": "v1", "access_grants": [decorated]})})
    iv.install_skill(api, True)
    check(post_bodies(api)[f"/api/v1/skills/id/{iv.SKILL_ID}/access/update"] == expected_merge,
          "skill: a seeded row with server-only keys is stripped to the three grant keys",
          str(post_bodies(api).get(f"/api/v1/skills/id/{iv.SKILL_ID}/access/update")))

    # 10i. a host where a plain admin is refused on the toggle route (the resource
    # belongs to another account: no write grant, BYPASS_ADMIN_ACCESS_CONTROL off —
    # routers/tools.py:377, routers/skills.py:456): the update and access/update
    # writes have already been posted, and the refusal is reported, not raised.
    api = FakeApi({f"/api/v1/tools/id/{iv.TOOL_ID}":
                   (200, {"id": iv.TOOL_ID, "is_active": False, "access_grants": []}),
                   (f"POST", f"/api/v1/tools/id/{iv.TOOL_ID}/toggle"): (403, {"detail": "forbidden"})})
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            iv.install_tool(api, True)
    except iv.ApiError:
        check(False, "tool: a refused toggle is reported, not raised", "install_tool raised")
    else:
        check("not re-enabled (toggle refused)" in buf.getvalue(),
              "tool: a refused toggle is reported, not raised", buf.getvalue())
        check(post_paths(api) == [f"/api/v1/tools/id/{iv.TOOL_ID}/update",
                                  f"/api/v1/tools/id/{iv.TOOL_ID}/access/update",
                                  f"/api/v1/tools/id/{iv.TOOL_ID}/toggle"],
              "tool: update and access/update were posted before the refused toggle",
              str(post_paths(api)))
        check("access_grants" not in post_bodies(api)[f"/api/v1/tools/id/{iv.TOOL_ID}/update"],
              "tool: the 0.13.3 /update body carries no access_grants")

    api = FakeApi({f"/api/v1/skills/id/{iv.SKILL_ID}":
                   (200, {"version_id": "v1", "is_active": False, "access_grants": []}),
                   (f"POST", f"/api/v1/skills/id/{iv.SKILL_ID}/toggle"): (403, {"detail": "forbidden"})})
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            iv.install_skill(api, True)
    except iv.ApiError:
        check(False, "skill: a refused toggle is reported, not raised", "install_skill raised")
    else:
        check("not re-enabled (toggle refused)" in buf.getvalue(),
              "skill: a refused toggle is reported, not raised", buf.getvalue())
        check(post_paths(api) == [f"/api/v1/skills/id/{iv.SKILL_ID}/update",
                                  f"/api/v1/skills/id/{iv.SKILL_ID}/access/update",
                                  f"/api/v1/skills/id/{iv.SKILL_ID}/toggle"],
              "skill: update and access/update were posted before the refused toggle",
              str(post_paths(api)))
        check("access_grants" not in post_bodies(api)[f"/api/v1/skills/id/{iv.SKILL_ID}/update"]
              and post_bodies(api)[f"/api/v1/skills/id/{iv.SKILL_ID}/update"].get("expected_version_id") == "v1",
              "skill: the /update body pins version_id and carries no access_grants")


    # 9. a self-signed HTTPS server: default fails with advice, both escapes work
    if not shutil.which("openssl"):
        print("[SKIP] TLS integration: openssl not installed")
    else:
        with tempfile.TemporaryDirectory() as tmp:
            cert = pathlib.Path(tmp) / "cert.pem"
            key = pathlib.Path(tmp) / "key.pem"
            # A config file, not -subj/-addext: a relocated conda openssl looks for
            # its own openssl.cnf and fails before doing anything.
            conf = pathlib.Path(tmp) / "openssl.cnf"
            conf.write_text(
                "[req]\n"
                "distinguished_name = dn\n"
                "x509_extensions = v3\n"
                "prompt = no\n"
                "[dn]\n"
                "CN = localhost\n"
                "[v3]\n"
                "subjectAltName = DNS:localhost,IP:127.0.0.1\n"
            )
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                 "-keyout", str(key), "-out", str(cert), "-config", str(conf)],
                check=True, capture_output=True,
            )

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    body = json.dumps({"ok": True}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *args):
                    pass

            httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert), str(key))
            httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            url = f"https://localhost:{httpd.server_port}"
            try:
                expect_exit(lambda: iv.Api(url).get("/api/version"), "--ca-bundle",
                            "tls: an untrusted certificate explains how to trust it")
                trusted = iv.Api(url, ssl_context=iv.build_ssl_context(ca_bundle=str(cert)))
                check(trusted.get("/api/version") == {"ok": True},
                      "tls: --ca-bundle makes the self-signed instance reachable")
                skipping = iv.Api(url, ssl_context=iv.build_ssl_context(insecure=True))
                check(skipping.get("/api/version") == {"ok": True},
                      "tls: --insecure makes the self-signed instance reachable")
            finally:
                httpd.shutdown()

    failed = [r for r in results if not r[0]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
