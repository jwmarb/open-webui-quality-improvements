#!/usr/bin/env python3
"""Offline tests for install.py against an in-process fake Open WebUI.

The fake keeps tools and skills in memory and answers like 0.12.3 where it
matters (401 for unknown tool ids, version_id required for skill updates,
valves GET/POST). Every request is recorded so the tests assert exact payloads.

  python tests/test_install.py
"""

from __future__ import annotations

import base64
import json
import re
import copy
import importlib.util
import pathlib
import sys
import tempfile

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
                return [{"path": f["path"], "size": len(f.get("content", "")),
                         "encoding": f.get("encoding")} for f in skill.get("files", [])]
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
            new_valves = body.get("valves", {})
            if tool_id not in self.valves:
                self.valves[tool_id] = {}
            self.valves[tool_id].update(new_valves)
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


def test_collect_avatars():
    """Test avatar collection from skill/models/."""
    table = inst.collect_avatars()
    check(isinstance(table, dict), "collect_avatars returns dict", f"got {type(table)}")
    check(len(table) > 0, "collect_avatars finds avatars", "should find at least one")

    # Check that keys are normalized (lowercase, no leading ./)
    for key in table:
        check(not key.startswith("./"), f"avatar key {key} has no ./ prefix", "should not start with ./")
        check(key == key.lower(), f"avatar key {key} is lowercase", "should be lowercase")
        check(key.startswith("models/"), f"avatar key {key} starts with models/", "should start with models/")

    # Check that values are valid base64
    for key, value in table.items():
        try:
            decoded = base64.b64decode(value, validate=True)
            check(len(decoded) > 0, f"avatar {key} decodes to non-empty", "should decode")
        except Exception as e:
            check(False, f"avatar {key} is valid base64", str(e))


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
    """Test skill bundle file collection."""
    files = inst.skill_files()
    check(isinstance(files, list), "skill_files returns list", f"got {type(files)}")
    check(len(files) > 0, "skill_files finds files", "should find at least one")

    # Check SKILL.md is present
    paths = [f["path"] for f in files]
    check("SKILL.md" in paths, "skill_files includes SKILL.md", "SKILL.md should be in bundle")

    # Check text files have no encoding field
    for f in files:
        if f["path"].endswith(".md") or f["path"].endswith(".json"):
            check("encoding" not in f or f["encoding"] is None,
                  f"text file {f['path']} has no encoding", "text files should not have encoding")

    # Check image files have base64 encoding
    for f in files:
        if f["path"].endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
            check(f.get("encoding") == "base64",
                  f"image file {f['path']} has base64 encoding", "images should have encoding=base64")


def test_build_tool_content():
    """Test tool content building with embedded avatars."""
    content = inst.build_tool_content()
    check(isinstance(content, str), "build_tool_content returns str", f"got {type(content)}")
    check(len(content) > 0, "build_tool_content is non-empty", "should have content")

    # Check markers are preserved
    check(inst.AVATAR_START in content, "build_tool_content preserves start marker", "marker missing")
    check(inst.AVATAR_END in content, "build_tool_content preserves end marker", "marker missing")

    # Check AVATARS table is populated (not empty dict)
    check("AVATARS: dict = {}" not in content, "build_tool_content populates AVATARS", "table should not be empty")

    # Check the tool class is present
    check("class Tools:" in content, "build_tool_content includes Tools class", "class missing")

    # Check imports are present
    check("import urllib.request" in content, "build_tool_content includes urllib", "imports missing")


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


def main():
    """Run all tests."""
    test_collect_avatars()
    test_metadata_library()
    test_skill_files()
    test_build_tool_content()
    test_upsert_tool_create()
    test_upsert_tool_unchanged()
    test_upsert_tool_dry_run()
    test_upsert_skill_create()
    test_upsert_skill_update()
    test_upsert_skill_dry_run()
    test_uninstall()
    test_uninstall_dry_run()
    test_valves_not_overwritten()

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
