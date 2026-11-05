#!/usr/bin/env python
"""Unit tests for install.py's credential handling.

Deployment usually has a JWT or an API key rather than an admin password, and
the two answer differently: `/auths/` is a human-session endpoint (an API key is
refused there by design), so the admin check falls back to an admin-only route.
These tests pin that logic without a server.

  python tests/install_test.py
"""

from __future__ import annotations

import importlib.util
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

    def __init__(self, table: dict[str, tuple[int, object]]):
        super().__init__("http://fake", token="x")
        self.table = table
        self.calls: list[str] = []

    def get(self, path):
        self.calls.append(path)
        status, body = self.table.get(path, (404, None))
        if status >= 400:
            raise iv.ApiError(status, "GET", path, str(body))
        return body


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
