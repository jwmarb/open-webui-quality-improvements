#!/usr/bin/env python3
"""Offline tests for tool.py pure functions and helper logic."""

import base64
import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("tool", ROOT / "tool.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -> {detail}"))


def test_normalize_route_id():
    """Test route ID normalization: strip ~, strip :free/:batch/:extended, lowercase."""
    cases = [
        ("~openai/gpt-oss:free", "openai/gpt-oss"),
        ("qwen/qwen3.8-flash-next:batch", "qwen/qwen3.8-flash-next"),
        ("~meta/llama-4-maverick-17b:extended", "meta/llama-4-maverick-17b"),
        ("Google/Gemini-3.1-Pro", "google/gemini-3.1-pro"),
        ("  ~deepseek/deepseek-r1:free:batch  ", "deepseek/deepseek-r1"),
    ]
    for input_id, expected in cases:
        actual = tool.normalize_route_id(input_id)
        check(actual == expected, f"normalize_route_id({input_id!r})", f"expected {expected!r}, got {actual!r}")


def test_split_provider():
    """Test provider/family splitting."""
    cases = [
        ("qwen/qwen4-35b-a3b", ("qwen", "qwen4-35b-a3b")),
        ("google/gemini-3.1-pro", ("google", "gemini-3.1-pro")),
        ("~openai/gpt-oss:free", ("openai", "gpt-oss")),
        ("no-slash-id", (None, None)),
        ("", (None, None)),
    ]
    for input_id, expected in cases:
        actual = tool.split_provider(input_id)
        check(actual == expected, f"split_provider({input_id!r})", f"expected {expected!r}, got {actual!r}")


def test_family_folder():
    """Test provider segment to folder key normalization."""
    cases = [
        ("qwen", "qwen"),
        ("Google", "google"),
        ("z.ai", "z-ai"),
        ("LG AI", "lg-ai"),
        ("xiaomi_mimo", "xiaomi-mimo"),
    ]
    for provider, expected in cases:
        actual = tool.family_folder(provider)
        check(actual == expected, f"family_folder({provider!r})", f"expected {expected!r}, got {actual!r}")


def test_normalize_avatar_key():
    """Test avatar path normalization."""
    cases = [
        ("./models/qwen/default.png", "models/qwen/default.png"),
        ("/skill/models/google/gemini.png", "models/google/gemini.png"),
        ("skill/models/meta/default.png", "models/meta/default.png"),
        ("Models/Anthropic/Default.PNG", "models/anthropic/default.png"),
        ("models/qwen/default.png", "models/qwen/default.png"),
    ]
    for path, expected in cases:
        actual = tool.normalize_avatar_key(path)
        check(actual == expected, f"normalize_avatar_key({path!r})", f"expected {expected!r}, got {actual!r}")


def test_sniff_image_mime():
    """Test image MIME type sniffing from magic bytes."""
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 10
    jpeg_bytes = b"\xff\xd8\xff" + b"\x00" * 10
    gif87_bytes = b"GIF87a" + b"\x00" * 10
    gif89_bytes = b"GIF89a" + b"\x00" * 10
    webp_bytes = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 10
    svg_bytes = b"<svg>test</svg>"

    cases = [
        (png_bytes, "image/png"),
        (jpeg_bytes, "image/jpeg"),
        (gif87_bytes, "image/gif"),
        (gif89_bytes, "image/gif"),
        (webp_bytes, "image/webp"),
        (svg_bytes, None),
        (b"", None),
    ]
    for raw, expected in cases:
        actual = tool.sniff_image_mime(raw)
        check(actual == expected, f"sniff_image_mime({raw[:8]!r}...)", f"expected {expected!r}, got {actual!r}")


def test_avatar_data_uri():
    """Test avatar resolution to data URI."""
    # Create a tiny valid PNG (1x1 pixel)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
        b"\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    b64_png = base64.b64encode(png_bytes).decode("ascii")

    # Temporarily patch AVATARS
    original_avatars = tool.AVATARS.copy()
    tool.AVATARS["models/test/default.png"] = b64_png

    try:
        # Test successful resolution
        uri = tool.avatar_data_uri("models/test/default.png")
        check(uri is not None, "avatar_data_uri with valid path", "should return data URI")
        check(uri.startswith("data:image/png;base64,") if uri else False,
              "avatar_data_uri MIME type", f"expected PNG MIME, got {uri[:30] if uri else 'None'}")

        # Test missing path
        uri = tool.avatar_data_uri("models/nonexistent/default.png")
        check(uri is None, "avatar_data_uri with missing path", "should return None")

        # Test invalid path format
        uri = tool.avatar_data_uri("")
        check(uri is None, "avatar_data_uri with empty path", "should return None")
    finally:
        tool.AVATARS.clear()
        tool.AVATARS.update(original_avatars)


def test_build_update_form():
    """Test update form construction."""
    record = {
        "id": "test/model",
        "name": "Old Name",
        "meta": {"description": "Old description", "other_field": "keep this"},
        "params": {"temperature": 0.7},
        "is_active": True,
    }
    form = tool.build_update_form(record, "New Name", "New description", "data:image/png;base64,abc")

    check(form["id"] == "test/model", "build_update_form id", f"expected test/model, got {form['id']}")
    check(form["name"] == "New Name", "build_update_form name", f"expected New Name, got {form['name']}")
    check(form["meta"]["description"] == "New description", "build_update_form description",
          f"expected New description, got {form['meta']['description']}")
    check(form["meta"]["other_field"] == "keep this", "build_update_form preserves other meta",
          f"expected keep this, got {form['meta']['other_field']}")
    check(form["meta"]["profile_image_url"] == "data:image/png;base64,abc",
          "build_update_form avatar", f"expected data URI, got {form['meta']['profile_image_url']}")
    check(form["params"] == {"temperature": 0.7}, "build_update_form params",
          f"expected {{'temperature': 0.7}}, got {form['params']}")
    check(form["is_active"] is True, "build_update_form is_active",
          f"expected True, got {form['is_active']}")
    check("base_model_id" not in form, "build_update_form omits base_model_id", "should not be present")
    check("access_grants" not in form, "build_update_form omits access_grants", "should not be present")


def test_states_match():
    """Test idempotent state matching."""
    record = {
        "name": "Test Model",
        "meta": {"description": "Test description", "profile_image_url": "data:image/png;base64,abc"},
    }

    # Exact match
    check(tool.states_match(record, "Test Model", "Test description", "data:image/png;base64,abc"),
          "states_match exact match", "should be True")

    # Name mismatch
    check(not tool.states_match(record, "Different Name", "Test description", None),
          "states_match name mismatch", "should be False")

    # Description mismatch
    check(not tool.states_match(record, "Test Model", "Different description", None),
          "states_match description mismatch", "should be False")

    # Avatar mismatch (when avatar provided)
    check(not tool.states_match(record, "Test Model", "Test description", "data:image/png;base64,xyz"),
          "states_match avatar mismatch", "should be False")

    # Avatar None (leave alone) - should match if name/description match
    check(tool.states_match(record, "Test Model", "Test description", None),
          "states_match avatar None", "should be True")


def main():
    """Run all tests."""
    test_normalize_route_id()
    test_split_provider()
    test_family_folder()
    test_normalize_avatar_key()
    test_sniff_image_mime()
    test_avatar_data_uri()
    test_build_update_form()
    test_states_match()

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
