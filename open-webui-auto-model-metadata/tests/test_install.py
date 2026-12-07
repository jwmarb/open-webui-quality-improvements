#!/usr/bin/env python3
"""Offline tests for install.py against an in-process fake Open WebUI.

The fake keeps tools and skills in memory and answers like 0.12.3 where it
matters (401 for unknown tool ids, version_id required for skill updates,
valves GET/POST). Every request is recorded so the tests assert exact payloads.

  python tests/test_install.py
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
import re
import copy
import importlib.util
import pathlib
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("amd_install", ROOT / "install.py")
inst = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inst)

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))
    status = 'PASS' if ok else 'FAIL'
    suffix = '' if ok else f"  -> {detail}"
    print(f"[{status}] {name}{suffix}")


ADMIN_TOKEN = "sk-admin-test-token"
FAKE_URL = "http://localhost.fake"


class FakeApi:
    """In-process adapter at the api seam. Records every call."""

    def __init__(self):
        self.tools: dict[str, dict] = {}
        self.skills: dict[str, dict] = {}
        self.valves: dict[str, dict] = {}
        self.calls: list[tuple[str, str, object]] = []
        self.base = FAKE_URL
        self.token = ADMIN_TOKEN
        self.ssl_context = None
        self._version_counter = 0

    def call(self, method: str, path: str, body=None):
        self.calls.append((method, path, body))
        if method == "GET":
            return self._get(path)
        if method == "POST":
            return self._post(path, body)
        if method == "DELETE":
            return self._delete(path)
        return None

    def _get(self, path: str):
        if path.startswith("/api/v1/tools/id/"):
            tool_id = path.split("/api/v1/tools/id/")[1].split("/")[0]
            if path.endswith("/valves"):
                return self.valves.get(tool_id, {})
            return self.tools.get(tool_id)
        if path.startswith("/api/v1/skills/id/"):
            skill_id = path.split("/api/v1/skills/id/")[1].split("/")[0]
            if path.endswith("/files"):
                skill = self.skills.get(skill_id)
                if not skill:
                    return None
                # The real API wraps the listing (measured on 0.13.5):
                # {"version_id": ..., "files": [{path, size, encoding}, ...]}
                return {"version_id": skill.get("version_id"),
                        "files": [{"path": f["path"],
                                   "size": len(f.get("content", "").encode()),
                                   "encoding": f.get("encoding")}
                                  for f in skill.get("files", [])]}
            return self.skills.get(skill_id)
        if path == "/api/v1/auths/":
            return {"email": "admin@test.com", "role": "admin"}
        return None

    def _post(self, path: str, body):
        if path == "/api/v1/tools/create":
            tool_id = body["id"]
            self._version_counter += 1
            self.tools[tool_id] = {
                "id": tool_id,
                "name": body["name"],
                "content": body["content"],
                "meta": body.get("meta", {}),
                "access_grants": body.get("access_grants", []),
                "version_id": f"v{self._version_counter}",
                "is_active": True,
            }
            return self.tools[tool_id]
        if path.startswith("/api/v1/tools/id/") and path.endswith("/valves/update"):
            tool_id = path.split("/api/v1/tools/id/")[1].split("/")[0]
            # Real contract (0.12.3 == 0.13.5): the server builds
            # Valves(**form_data) from TOP-LEVEL body keys, drops None values,
            # and REPLACES the stored dict wholesale.
            self.valves[tool_id] = {k: v for k, v in body.items() if v is not None}
            return self.valves[tool_id]
        if path.startswith("/api/v1/tools/id/") and path.endswith("/update"):
            tool_id = body["id"]
            self._version_counter += 1
            self.tools[tool_id]["name"] = body["name"]
            self.tools[tool_id]["content"] = body["content"]
            self.tools[tool_id]["meta"] = body.get("meta", {})
            self.tools[tool_id]["version_id"] = f"v{self._version_counter}"
            return self.tools[tool_id]
        if path == "/api/v1/skills/create":
            skill_id = body["id"]
            self._version_counter += 1
            files = (body.get("data") or {}).get("files", [])
            self.skills[skill_id] = {
                "id": skill_id,
                "name": body["name"],
                "description": body.get("description", ""),
                "files": files,
                "access_grants": body.get("access_grants", []),
                "version_id": f"v{self._version_counter}",
                "is_active": True,
            }
            return self.skills[skill_id]
        if path.startswith("/api/v1/skills/id/") and path.endswith("/update"):
            skill_id = body["id"]
            if skill_id not in self.skills:
                return None
            self._version_counter += 1
            files = (body.get("data") or {}).get("files", [])
            self.skills[skill_id]["name"] = body["name"]
            self.skills[skill_id]["description"] = body.get("description", "")
            self.skills[skill_id]["files"] = files
            self.skills[skill_id]["version_id"] = f"v{self._version_counter}"
            return self.skills[skill_id]
        return None

    def _delete(self, path: str):
        if path.startswith("/api/v1/tools/id/") and path.endswith("/delete"):
            tool_id = path.split("/api/v1/tools/id/")[1].split("/")[0]
            self.tools.pop(tool_id, None)
            self.valves.pop(tool_id, None)
            return True
        if path.startswith("/api/v1/skills/id/") and path.endswith("/delete"):
            skill_id = path.split("/api/v1/skills/id/")[1].split("/")[0]
            self.skills.pop(skill_id, None)
            return True
        return False

    def get(self, path):
        return self.call("GET", path)

    def get_or_none(self, path, absent=(404,)):
        return self.call("GET", path)

    def post(self, path, body):
        return self.call("POST", path, body)

    def delete(self, path):
        return self.call("DELETE", path)


# --------------------------------------------------------------------------- tests


def test_collect_avatar_keys():
    """Test avatar key collection from skill/models/."""
    keys = inst.collect_avatar_keys()
    check(isinstance(keys, list), "collect_avatar_keys returns list", f"got {type(keys)}")
    check(len(keys) > 0, "collect_avatar_keys finds avatars", "should find at least one")

    # Check that keys are normalized (lowercase, no leading ./)
    for key in keys:
        check(not key.startswith("./"), f"avatar key {key} has no ./ prefix", "should not start with ./")
        check(key == key.lower(), f"avatar key {key} is lowercase", "should be lowercase")
        check(key.startswith("models/"), f"avatar key {key} starts with models/", "should start with models/")
        check(key.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")),
              f"avatar key {key} is an image path", "should end with an image suffix")
        check("," not in key, f"avatar key {key} carries no payload", "keys are paths, not base64")


def test_metadata_library():
    """Test the shipped metadata library's schema and house style."""
    files = sorted((ROOT / "skill" / "models").glob("*/metadata.json"))
    check(len(files) == 55, "metadata library has 55 family files", f"found {len(files)}")

    # 55/166 are curation tripwires: a new family or entry must update these
    # numbers deliberately, with the problems list read first.
    total = 0
    names: list[str] = []
    descriptions: list[str] = []
    problems: list[str] = []
    for path in files:
        for model_id, entry in json.loads(path.read_text()).items():
            total += 1
            where = f"{path.parent.name}/{model_id}"
            if set(entry) != {"name", "description", "avatar"}:
                problems.append(f"{where}: unexpected keys")
                continue
            name = entry["name"]
            names.append(name)
            if not name.strip() or ": " not in name:
                problems.append(f"{where}: name is not 'Brand: Model Name'")
            description = entry["description"]
            descriptions.append(description)
            if not description.strip() or "Update metadata.json" in description:
                problems.append(f"{where}: placeholder description")
            sentences = [s for s in re.split(r"(?<=[.!?])\s+", description.strip()) if s]
            if len(sentences) != 2:
                problems.append(f"{where}: {len(sentences)} sentences")
            if not description.rstrip().endswith((".", "!", "?")):
                problems.append(f"{where}: no terminal punctuation")
            if not 20 <= len(description.split()) <= 60:
                problems.append(f"{where}: {len(description.split())} words")
            avatar = entry["avatar"]
            if not avatar.startswith("./models/"):
                problems.append(f"{where}: avatar is not ./models/")
            elif not (ROOT / "skill" / avatar.removeprefix("./")).is_file():
                problems.append(f"{where}: avatar file missing")

    check(total == 166, "metadata library has 166 entries", f"found {total}")
    check(not problems, "metadata entries are schema-valid", f"{len(problems)} problem(s): " + "; ".join(problems[:5]))
    check(len(set(descriptions)) == len(descriptions), "descriptions are unique",
          f"{len(descriptions) - len(set(descriptions))} duplicate(s)")
    check(len(set(names)) == len(names), "model names are unique",
          f"{len(names) - len(set(names))} duplicate(s)")


def test_skill_files():
    """Test skill bundle file collection (text-only)."""
    files = inst.skill_files()
    check(isinstance(files, list), "skill_files returns list", f"got {type(files)}")
    check(len(files) > 0, "skill_files finds files", "should find at least one")

    # Check SKILL.md is present
    paths = [f["path"] for f in files]
    check("SKILL.md" in paths, "skill_files includes SKILL.md", "SKILL.md should be in bundle")

    # The bundle is text-only: images stay in the git repo, served by URL
    for f in files:
        check(not f["path"].endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")),
              f"bundle excludes image {f['path']}", "images are not uploaded")
        check("encoding" not in f, f"file {f['path']} has no encoding", "text-only bundle carries no encoding")

    # SKILL.md + 55 family metadata.json + models/AVATAR_SOURCES.md
    check(len(files) == 57, "skill bundle has 57 text files", f"found {len(files)}")


def test_build_tool_content():
    """Test tool content building with the keys-only avatar table."""
    content = inst.build_tool_content()
    check(isinstance(content, str), "build_tool_content returns str", f"got {type(content)}")
    check(len(content) > 0, "build_tool_content is non-empty", "should have content")

    # Check markers are preserved
    check(inst.AVATAR_START in content, "build_tool_content preserves start marker", "marker missing")
    check(inst.AVATAR_END in content, "build_tool_content preserves end marker", "marker missing")

    # Check the AVATAR_PATHS table is populated (not the empty list)
    check("AVATAR_PATHS: list = []" not in content, "build_tool_content populates AVATAR_PATHS",
          "table should not be empty")

    # Keys-only table: real published paths, no image bytes
    check('"models/qwen/default.png"' in content, "build_tool_content embeds real avatar paths",
          "qwen path missing")

    # The table stays small: ~56 short paths, never base64 payloads
    table = content.split(inst.AVATAR_START, 1)[1].split(inst.AVATAR_END, 1)[0]
    check(len(table.encode("utf-8")) < 8192, "avatar table is keys-only sized",
          f"table is {len(table.encode('utf-8'))} bytes")

    # Check the tool class is present
    check("class Tools:" in content, "build_tool_content includes Tools class", "class missing")

    # Check imports are present
    check("import urllib.request" in content, "build_tool_content includes urllib", "imports missing")

    # The built tool must be valid Python: the injected table is code, not data.
    compile_error = ""
    try:
        compile(content, "tool.py", "exec")
    except SyntaxError as exc:
        compile_error = str(exc)
    check(not compile_error, "built tool content compiles", compile_error)

    # Round-trip: the table between the markers literal_evals back to exactly
    # the keys collect_avatar_keys() found.
    table = content.split(inst.AVATAR_START, 1)[1].split(inst.AVATAR_END, 1)[0]
    round_trip = None
    round_trip_error = ""
    try:
        round_trip = ast.literal_eval(table.strip().split("=", 1)[1].strip())
    except (SyntaxError, ValueError) as exc:
        round_trip_error = str(exc)
    check(round_trip == inst.collect_avatar_keys(),
          "avatar table round-trips through literal_eval",
          round_trip_error or f"got {round_trip!r}, expected {inst.collect_avatar_keys()!r}")


def test_avatar_library_is_web_safe():
    """Every image in the library is a web-safe raster (PNG/JPEG/GIF/WEBP)."""
    images = sorted(p for p in (ROOT / "skill" / "models").rglob("*")
                    if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".webp"))
    check(len(images) > 0, "avatar library has images", "should find at least one")

    problems = []
    for path in images:
        raw = path.read_bytes()[:16]
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            continue
        if raw.startswith(b"\xff\xd8\xff"):
            continue
        if raw[:6] in (b"GIF87a", b"GIF89a"):
            continue
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            continue
        problems.append(path.name)

    check(not problems, "all avatars are PNG/JPEG/GIF/WEBP", f"non-web-safe: {problems[:5]}")


def test_avatar_base_url_defaults_match():
    """tool.py's avatar_base_url Valve default must equal install.py's constant."""
    source = (ROOT / "tool.py").read_text(encoding="utf-8")
    match = re.search(r'avatar_base_url: str = Field\(\s*default="([^"]+)"', source)
    check(match is not None, "tool.py declares the avatar_base_url Valve", "Valve not found")
    if match:
        check(match.group(1) == inst.AVATAR_BASE_URL_DEFAULT, "avatar_base_url defaults match",
              f"tool.py has {match.group(1)!r}, install.py has {inst.AVATAR_BASE_URL_DEFAULT!r}")


def test_upsert_tool_create():
    """Test tool creation."""
    api = FakeApi()
    content = inst.build_tool_content()

    state = inst.upsert_tool(api, content, public=True, dry=False, valve_jwt=ADMIN_TOKEN)
    check(state == "created", "upsert_tool creates new tool", f"expected created, got {state}")
    check(inst.TOOL_ID in api.tools, "tool exists in fake api", "tool not stored")
    check(api.tools[inst.TOOL_ID]["name"] == inst.TOOL_NAME, "tool name is correct", "wrong name")
    check(api.valves.get(inst.TOOL_ID, {}).get("base_url") == FAKE_URL, "base_url valve set", "valve not set")
    check(api.valves.get(inst.TOOL_ID, {}).get("jwt") == ADMIN_TOKEN, "jwt valve set", "valve not set")
    check(api.valves.get(inst.TOOL_ID, {}).get("dry_run") is True, "dry_run valve set", "valve not set")


def test_upsert_tool_unchanged():
    """Test tool idempotency."""
    api = FakeApi()
    content = inst.build_tool_content()

    # First install
    inst.upsert_tool(api, content, public=True, dry=False, valve_jwt=ADMIN_TOKEN)

    # Second install should be unchanged
    state = inst.upsert_tool(api, content, public=True, dry=False, valve_jwt=ADMIN_TOKEN)
    check(state == "unchanged", "upsert_tool is idempotent", f"expected unchanged, got {state}")


def test_upsert_tool_dry_run():
    """Test dry run mode."""
    api = FakeApi()
    content = inst.build_tool_content()

    state = inst.upsert_tool(api, content, public=True, dry=True, valve_jwt=ADMIN_TOKEN)
    check(state == "created", "dry run reports would-create", f"expected created, got {state}")
    check(inst.TOOL_ID not in api.tools, "dry run does not create tool", "tool should not exist")


def test_upsert_skill_create():
    """Test skill creation."""
    api = FakeApi()
    files = inst.skill_files()

    state = inst.upsert_skill(api, files, public=True, dry=False)
    check(state == "created", "upsert_skill creates new skill", f"expected created, got {state}")
    check(inst.SKILL_ID in api.skills, "skill exists in fake api", "skill not stored")
    check(api.skills[inst.SKILL_ID]["name"] == inst.SKILL_NAME, "skill name is correct", "wrong name")


def test_upsert_skill_unchanged():
    """A re-run with the identical bundle reports unchanged — the path→size
    decision for the text-only bundle (FakeApi reports sizes in bytes, the
    way install.py compares them)."""
    api = FakeApi()
    files = inst.skill_files()
    inst.upsert_skill(api, files, public=True, dry=False)
    state = inst.upsert_skill(api, files, public=True, dry=False)
    check(state == "unchanged", "upsert_skill is idempotent",
          f"expected unchanged, got {state}")

def test_upsert_skill_update():
    """Test skill update with changed files."""
    api = FakeApi()
    files = inst.skill_files()

    # First install
    inst.upsert_skill(api, files, public=True, dry=False)

    # Modify a file and re-install
    modified_files = copy.deepcopy(files)
    for f in modified_files:
        if f["path"] == "SKILL.md":
            f["content"] = f["content"] + "\n\n<!-- modified -->"
            break

    state = inst.upsert_skill(api, modified_files, public=True, dry=False)
    check(state == "updated", "upsert_skill updates changed files", f"expected updated, got {state}")


def test_upsert_skill_dry_run():
    """Test dry run mode."""
    api = FakeApi()
    files = inst.skill_files()

    state = inst.upsert_skill(api, files, public=True, dry=True)
    check(state == "created", "dry run reports would-create", f"expected created, got {state}")
    check(inst.SKILL_ID not in api.skills, "dry run does not create skill", "skill should not exist")


def test_uninstall():
    """Test uninstallation."""
    api = FakeApi()
    content = inst.build_tool_content()
    files = inst.skill_files()

    # Install first
    inst.upsert_tool(api, content, public=True, dry=False, valve_jwt=ADMIN_TOKEN)
    inst.upsert_skill(api, files, public=True, dry=False)

    # Then uninstall
    states = inst.uninstall(api, dry=False)
    check(states.get("tool") == "deleted", "uninstall deletes tool", f"got {states.get('tool')}")
    check(states.get("skill") == "deleted", "uninstall deletes skill", f"got {states.get('skill')}")
    check(inst.TOOL_ID not in api.tools, "tool removed from api", "tool still exists")
    check(inst.SKILL_ID not in api.skills, "skill removed from api", "skill still exists")


def test_uninstall_dry_run():
    """Test uninstall dry run."""
    api = FakeApi()
    content = inst.build_tool_content()
    files = inst.skill_files()

    # Install first
    inst.upsert_tool(api, content, public=True, dry=False, valve_jwt=ADMIN_TOKEN)
    inst.upsert_skill(api, files, public=True, dry=False)

    # Dry run uninstall
    states = inst.uninstall(api, dry=True)
    check(states.get("tool") == "deleted", "dry run reports would-delete tool", f"got {states.get('tool')}")
    check(states.get("skill") == "deleted", "dry run reports would-delete skill", f"got {states.get('skill')}")
    check(inst.TOOL_ID in api.tools, "dry run does not delete tool", "tool should still exist")
    check(inst.SKILL_ID in api.skills, "dry run does not delete skill", "skill should still exist")


def test_valves_not_overwritten():
    """Test that re-install does not overwrite operator's valve values."""
    api = FakeApi()
    content = inst.build_tool_content()

    # First install
    inst.upsert_tool(api, content, public=True, dry=False, valve_jwt=ADMIN_TOKEN)

    # Operator changes dry_run to false
    api.valves[inst.TOOL_ID]["dry_run"] = False

    # Re-install
    inst.upsert_tool(api, content, public=True, dry=False, valve_jwt=ADMIN_TOKEN)

    # Check dry_run is still false
    check(api.valves[inst.TOOL_ID]["dry_run"] is False,
          "valves not overwritten on re-install", "dry_run should remain false")


def test_valves_get_avatar_base_url():
    """avatar_base_url is filled in on install and never overwritten."""
    api = FakeApi()
    content = inst.build_tool_content()

    inst.upsert_tool(api, content, public=True, dry=False, valve_jwt=ADMIN_TOKEN)
    check(api.valves.get(inst.TOOL_ID, {}).get("avatar_base_url") == inst.AVATAR_BASE_URL_DEFAULT,
          "avatar_base_url valve set on install", "valve not set")

    # An operator's value survives a re-install (mirror of test_valves_not_overwritten)
    api.valves[inst.TOOL_ID]["avatar_base_url"] = "https://mirror.example.com/skill"
    inst.upsert_tool(api, content, public=True, dry=False, valve_jwt=ADMIN_TOKEN)
    check(api.valves[inst.TOOL_ID]["avatar_base_url"] == "https://mirror.example.com/skill",
          "avatar_base_url not overwritten on re-install", "operator value should survive")



def test_valves_post_is_flat_and_preserves_operator_keys():
    """The real /valves/update endpoint builds Valves(**body) from top-level
    keys and REPLACES the stored dict (verified in routers/tools.py, identical
    on 0.12.3 and 0.13.5): install.py must POST the merged current+new set
    flat — a {"valves": ...} wrapper is silently ignored, and a partial body
    would wipe the operator's other valves."""
    api = FakeApi()
    content = inst.build_tool_content()
    inst.upsert_tool(api, content, public=True, dry=False, valve_jwt=ADMIN_TOKEN)

    # The operator adds a custom key and clears base_url
    api.valves[inst.TOOL_ID]["custom_operator_key"] = "keep-me"
    api.valves[inst.TOOL_ID]["base_url"] = ""

    inst.upsert_tool(api, content, public=True, dry=False, valve_jwt=ADMIN_TOKEN)
    stored = api.valves.get(inst.TOOL_ID, {})
    check(stored.get("custom_operator_key") == "keep-me",
          "operator keys survive the replace-semantics POST", f"got {stored}")
    check(stored.get("base_url") == FAKE_URL,
          "the cleared base_url is refilled", f"got {stored}")
    check("valves" not in stored,
          "the POST body is flat, not wrapped in {\"valves\": ...}", f"got {stored}")
# ---------------------------------------------------------------------------
# verify_avatar_urls (--verify-avatars): the HTTP layer is patched — no
# network, no credentials.
# ---------------------------------------------------------------------------

VERIFY_BASE = "https://base.example/skill"


class _HeadResponse:
    """Stand-in for a 2xx/3xx urlopen response (a context manager)."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@contextlib.contextmanager
def _patched_urlopen(responder):
    """Patch the urlopen install.py calls with a Request recorder; yields the
    list of Request objects. `responder(req)` returns a response or raises."""
    requests = []

    def fake_urlopen(req, timeout=None, **kwargs):
        requests.append(req)
        return responder(req)

    saved = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    try:
        yield requests
    finally:
        urllib.request.urlopen = saved


def _probe_problems(requests):
    """--verify-avatars sends no credentials either."""
    problems = []
    for req in requests:
        if req.get_method() != "HEAD":
            problems.append("%s: method %s" % (req.full_url, req.get_method()))
        if req.has_header("Authorization"):
            problems.append("%s: carries an Authorization header" % req.full_url)
    return problems


def _run_verify(responder, base_url=VERIFY_BASE):
    """Run verify_avatar_urls under a patched urlopen; returns
    (keys, requests, stdout, exit_message)."""
    keys = inst.collect_avatar_keys()
    stdout = io.StringIO()
    exit_message = None
    with _patched_urlopen(responder) as requests:
        try:
            with contextlib.redirect_stdout(stdout):
                inst.verify_avatar_urls(base_url)
        except SystemExit as exc:
            exit_message = str(exc)
    return keys, requests, stdout.getvalue(), exit_message


def test_verify_avatar_urls_all_published():
    """A fully published library verifies clean: a summary line, no exit."""
    keys, requests, output, exit_message = _run_verify(lambda req: _HeadResponse())
    check(exit_message is None, "all-published exits clean", f"SystemExit: {exit_message}")
    check(f"verified {len(keys)} of {len(keys)} avatar URLs (0 unverifiable: transport)" in output,
          "the summary reports every URL verified", output.strip())
    problems = _probe_problems(requests)
    check(not problems, "verify probes are credential-less HEADs", "; ".join(problems))
    check(all(req.full_url.startswith(VERIFY_BASE + "/") for req in requests),
          "the URLs checked are under the given base",
          f"{len(requests)} requests under {VERIFY_BASE}")


def test_verify_avatar_urls_lists_misses():
    """Some 404 -> SystemExit listing the misses with the commit-and-push fix."""
    keys = inst.collect_avatar_keys()
    missing_keys = [k for k in keys if k.startswith("models/qwen/")]
    check(len(missing_keys) > 0, "the test library has qwen avatars to miss", "none found")

    def responder(req):
        if "models/qwen/" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b""))
        return _HeadResponse()

    keys, requests, output, exit_message = _run_verify(responder)
    check(exit_message is not None, "missing URLs raise SystemExit", "no exit")
    check(exit_message is not None and "commit and push" in exit_message,
          "the exit names the commit-and-push fix", str(exit_message))
    for key in missing_keys:
        url = VERIFY_BASE + "/" + urllib.parse.quote(key, safe="/")
        check(url in (exit_message or ""), f"the miss is listed: {key}", "not listed")
    verified = len(keys) - len(missing_keys)
    check(f"verified {verified} of {len(keys)} avatar URLs" in output,
          "the summary counts the misses", output.strip())


def test_verify_avatar_urls_refuses_green_when_unreachable():
    """Zero verified -> refuse to report green (transport failure AND 429)."""
    total = len(inst.collect_avatar_keys())

    def transport(req):
        raise urllib.error.URLError("no route to host")

    def rate_limited(req):
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests",
                                     {}, io.BytesIO(b""))

    for label, responder in (("transport", transport), ("429 rate limit", rate_limited)):
        keys, requests, output, exit_message = _run_verify(responder)
        check(exit_message is not None, f"all-{label} raises SystemExit", "no exit")
        check(exit_message is not None and "refusing to report green" in exit_message,
              f"the all-{label} refusal is loud", str(exit_message))
        check(f"verified 0 of {total} avatar URLs ({total} unverifiable: transport)" in output,
              f"the all-{label} summary shows zero verified", output.strip())


def test_avatar_base_url_flag_default():
    """--avatar-base-url defaults to the published repo's URL."""
    _, args = inst.parse_args(["--token", "sk-test"])
    check(args.avatar_base_url == inst.AVATAR_BASE_URL_DEFAULT,
          "--avatar-base-url defaults to AVATAR_BASE_URL_DEFAULT",
          f"got {args.avatar_base_url!r}")


def main():
    """Run all tests."""
    test_collect_avatar_keys()
    test_metadata_library()
    test_skill_files()
    test_build_tool_content()
    test_avatar_library_is_web_safe()
    test_avatar_base_url_defaults_match()
    test_upsert_tool_create()
    test_upsert_tool_unchanged()
    test_upsert_tool_dry_run()
    test_upsert_skill_create()
    test_upsert_skill_unchanged()
    test_upsert_skill_update()
    test_upsert_skill_dry_run()
    test_uninstall()
    test_uninstall_dry_run()
    test_valves_not_overwritten()
    test_valves_get_avatar_base_url()
    test_valves_post_is_flat_and_preserves_operator_keys()
    test_verify_avatar_urls_all_published()
    test_verify_avatar_urls_lists_misses()
    test_verify_avatar_urls_refuses_green_when_unreachable()
    test_avatar_base_url_flag_default()

    passed = sum(1 for ok, _, _ in results if ok)
    failed = sum(1 for ok, _, _ in results if not ok)

    print(f"\n{'='*60}")
    print(f"Total: {passed + failed}  Passed: {passed}  Failed: {failed}")

    if failed > 0:
        print("\nFailed tests:")
        for ok, name, detail in results:
            if not ok:
                print(f"  - {name}: {detail}")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
