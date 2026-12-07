#!/usr/bin/env python3
"""Offline tests for tool.py: pure functions, helper logic, and the avatar
probe/gate (the urlopen the tool calls is patched — no network, no
credentials; Tools._call is spied per instance)."""

import contextlib
import importlib.util
import io
import pathlib
import sys
import urllib.error
import urllib.request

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


def test_avatar_url():
    """Test avatar resolution to a public URL."""
    base = "https://raw.githubusercontent.com/o/r/main/skill"
    expected = base + "/models/test/default.png"

    # Temporarily patch AVATAR_PATHS (the table is a plain list; rebind it)
    original_paths = tool.AVATAR_PATHS
    tool.AVATAR_PATHS = ["models/test/default.png", "models/test/a b.png"]

    try:
        check(tool.avatar_url("models/test/default.png", base) == expected,
              "avatar_url builds the URL", f"expected {expected}")

        # Normalized variants resolve to the same URL
        for variant in ("./models/Test/Default.PNG", "skill/models/test/default.png"):
            check(tool.avatar_url(variant, base) == expected,
                  f"avatar_url normalizes {variant!r}", f"expected {expected}")

        # A trailing slash on the base is stripped
        check(tool.avatar_url("models/test/default.png", base + "/") == expected,
              "avatar_url strips a trailing slash on the base", f"expected {expected}")

        # Spaces are percent-encoded; slashes stay literal
        check(tool.avatar_url("models/test/a b.png", base) == base + "/models/test/a%20b.png",
              "avatar_url percent-encodes spaces", "expected %20 in the path")

        # Unknown paths, empty paths, and an empty base all fail closed
        check(tool.avatar_url("models/nonexistent/default.png", base) is None,
              "avatar_url with unknown path", "should return None")
        check(tool.avatar_url("", base) is None,
              "avatar_url with empty path", "should return None")
        check(tool.avatar_url("models/test/default.png", "") is None,
              "avatar_url with empty base_url", "should return None")
    finally:
        tool.AVATAR_PATHS = original_paths


def test_build_update_form():
    """Test update form construction."""
    record = {
        "id": "test/model",
        "name": "Old Name",
        "meta": {"description": "Old description", "other_field": "keep this"},
        "params": {"temperature": 0.7},
        "is_active": True,
    }
    avatar = "https://raw.githubusercontent.com/o/r/main/skill/models/qwen/default.png"
    form = tool.build_update_form(record, "New Name", "New description", avatar)

    check(form["id"] == "test/model", "build_update_form id", f"expected test/model, got {form['id']}")
    check(form["name"] == "New Name", "build_update_form name", f"expected New Name, got {form['name']}")
    check(form["meta"]["description"] == "New description", "build_update_form description",
          f"expected New description, got {form['meta']['description']}")
    check(form["meta"]["other_field"] == "keep this", "build_update_form preserves other meta",
          f"expected keep this, got {form['meta']['other_field']}")
    check(form["meta"]["profile_image_url"] == avatar,
          "build_update_form avatar", f"expected the URL, got {form['meta']['profile_image_url']}")
    check(form["params"] == {"temperature": 0.7}, "build_update_form params",
          f"expected {{'temperature': 0.7}}, got {form['params']}")
    check(form["is_active"] is True, "build_update_form is_active",
          f"expected True, got {form['is_active']}")
    check("base_model_id" not in form, "build_update_form omits base_model_id", "should not be present")
    check("access_grants" not in form, "build_update_form omits access_grants", "should not be present")


def test_states_match():
    """Test idempotent state matching."""
    AVATAR_URL = "https://raw.githubusercontent.com/o/r/main/skill/models/qwen/default.png"
    OTHER_AVATAR_URL = "https://raw.githubusercontent.com/o/r/main/skill/models/qwen/other.png"
    record = {
        "name": "Test Model",
        "meta": {"description": "Test description", "profile_image_url": AVATAR_URL},
    }

    # Exact match
    check(tool.states_match(record, "Test Model", "Test description", AVATAR_URL),
          "states_match exact match", "should be True")

    # Name mismatch
    check(not tool.states_match(record, "Different Name", "Test description", None),
          "states_match name mismatch", "should be False")

    # Description mismatch
    check(not tool.states_match(record, "Test Model", "Different description", None),
          "states_match description mismatch", "should be False")

    # Avatar mismatch (when avatar provided)
    check(not tool.states_match(record, "Test Model", "Test description", OTHER_AVATAR_URL),
          "states_match avatar mismatch", "should be False")

    # Avatar None (leave alone) - should match if name/description match
    check(tool.states_match(record, "Test Model", "Test description", None),
          "states_match avatar None", "should be True")

# ---------------------------------------------------------------------------
# Probe / gate logic: the avatar URL is HEADed before any write.
# ---------------------------------------------------------------------------

AVATAR_KEY = "models/test/default.png"
PROBE_BASE = "https://base.example/skill"
PROBE_URL = PROBE_BASE + "/" + AVATAR_KEY


def _reset_probe_state():
    """Clear the process-lifetime probe caches so tests cannot leak."""
    tool._PROBED.clear()
    tool._PROBE_STATE["failures"] = 0
    tool._PROBE_STATE["suppressed"] = False


def _make_tools(**overrides):
    """A Tools instance with test valves; nothing points at a real server."""
    valves = {
        "base_url": "http://instance.invalid",
        "jwt": "test-jwt",
        "dry_run": False,
        "avatar_base_url": PROBE_BASE,
        "probe_avatars": True,
    }
    valves.update(overrides)
    tools = tool.Tools()
    tools.valves = tool.Tools.Valves(**valves)
    return tools


def _make_record():
    """A writable record whose state does not match the requested update."""
    return {
        "id": "test/model",
        "name": "Old Name",
        "meta": {"description": "old", "profile_image_url": None},
        "params": {},
        "is_active": True,
        "write_access": True,
    }


def _spy_call(record):
    """Replace Tools._call with a recorder: GETs return the record, POSTs
    apply the form to it so read-back verification sees the write."""
    calls = []

    def fake_call(method, path, body=None):
        calls.append((method, path, body))
        if method == "GET":
            return record
        if method == "POST":
            form = body or {}
            record["name"] = form.get("name", record["name"])
            meta = dict(record.get("meta") or {})
            meta.update(form.get("meta") or {})
            record["meta"] = meta
        return {}

    return calls, fake_call


class _HeadResponse:
    """Stand-in for a 2xx/3xx urlopen response (a context manager)."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@contextlib.contextmanager
def _avatar_paths(paths):
    """Swap the AVATAR_PATHS allow-list for the duration of the block."""
    saved = tool.AVATAR_PATHS
    tool.AVATAR_PATHS = list(paths)
    try:
        yield
    finally:
        tool.AVATAR_PATHS = saved


@contextlib.contextmanager
def _patched_urlopen(responder):
    """Patch the urlopen tool.py calls with a Request recorder; yields the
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


def _http_error(code, url):
    return urllib.error.HTTPError(url, code, "err", {}, io.BytesIO(b""))


def _respond_200(req):
    return _HeadResponse()


def _respond_status(code):
    def respond(req):
        raise _http_error(code, req.full_url)
    return respond


def _respond_raise(exc):
    def respond(req):
        raise exc
    return respond


def _probe_problems(requests):
    """The JWT-leak guard: every probe is a credential-less HEAD."""
    problems = []
    for req in requests:
        if req.get_method() != "HEAD":
            problems.append("%s: method %s" % (req.full_url, req.get_method()))
        if req.has_header("Authorization"):
            problems.append("%s: carries an Authorization header" % req.full_url)
    return problems


def test_empty_avatar_base_valve_fails_with_valve_message():
    """An empty avatar_base_url Valve gets its own failure: the operator who
    cleared it needs a message about the Valve, not the library."""
    _reset_probe_state()
    with _avatar_paths([AVATAR_KEY]), _patched_urlopen(_respond_200) as requests:
        tools = _make_tools(avatar_base_url="")
        record = _make_record()
        calls, fake_call = _spy_call(record)
        tools._call = fake_call
        result = tools.update_model_metadata("test/model", "New Name", "new desc",
                                             avatar_path=AVATAR_KEY)
        error = result.get("error", "")
        check(result.get("status") == "failed", "empty base Valve fails the update",
              f"got {result}")
        check("avatar_base_url Valve is empty" in error,
              "the error names the avatar_base_url Valve", f"got {result}")
        check("install.py" in error,
              "the error points at install.py to restore the default", f"got {result}")
        check(not requests, "no probe with an empty base Valve",
              "urlopen must not be called")
        check(not any(method == "POST" for method, _, _ in calls),
              "no write with an empty base Valve", "the update must not be attempted")


def test_probe_404_and_410_fail_closed():
    """A definitive 404/410 fails closed: _avatar_published is False, the
    update reports "not published yet", and no write call is made."""
    for code in (404, 410):
        _reset_probe_state()
        with _avatar_paths([AVATAR_KEY]), _patched_urlopen(_respond_status(code)) as requests:
            tools = _make_tools()
            record = _make_record()
            calls, fake_call = _spy_call(record)
            tools._call = fake_call
            check(tools._avatar_published(PROBE_URL) is False,
                  f"_avatar_published is False on {code}", "should fail closed")
            result = tools.update_model_metadata("test/model", "New Name", "new desc",
                                                 avatar_path=AVATAR_KEY)
            check(result.get("status") == "failed"
                  and "not published yet" in result.get("error", ""),
                  f"the update fails closed on {code}", f"got {result}")
            check(not any(method == "POST" for method, _, _ in calls),
                  f"no write call after {code}", f"calls: {[m for m, _, _ in calls]}")
            problems = _probe_problems(requests)
            check(not problems, f"probe requests are credential-less HEADs ({code})",
                  "; ".join(problems))


def test_probe_transport_error_fails_open():
    """A transport failure (URLError) fails open: the write proceeds."""
    _reset_probe_state()
    responder = _respond_raise(urllib.error.URLError("no route to host"))
    with _avatar_paths([AVATAR_KEY]), _patched_urlopen(responder) as requests:
        tools = _make_tools()
        record = _make_record()
        calls, fake_call = _spy_call(record)
        tools._call = fake_call
        check(tools._avatar_published(PROBE_URL) is True,
              "_avatar_published fails open on URLError",
              "an unreachable host is not evidence the image is missing")
        result = tools.update_model_metadata("test/model", "New Name", "new desc",
                                             avatar_path=AVATAR_KEY)
        check(result.get("status") == "updated", "the write proceeds after a URLError",
              f"got {result}")
        check(any(method == "POST" for method, _, _ in calls),
              "the update POST was made", "fail-open must still write")
        problems = _probe_problems(requests)
        check(not problems, "probe requests are credential-less HEADs",
              "; ".join(problems))


def test_probe_disabled_never_heads():
    """probe_avatars=false: the avatar URL is never HEADed."""
    _reset_probe_state()
    with _avatar_paths([AVATAR_KEY]), _patched_urlopen(_respond_200) as requests:
        tools = _make_tools(probe_avatars=False)
        record = _make_record()
        calls, fake_call = _spy_call(record)
        tools._call = fake_call
        result = tools.update_model_metadata("test/model", "New Name", "new desc",
                                             avatar_path=AVATAR_KEY)
        check(result.get("status") == "updated", "the write proceeds with probing off",
              f"got {result}")
        check(not requests, "urlopen is never called when probe_avatars is false",
              f"{len(requests)} probe request(s) made")


def test_unknown_avatar_path_fails_before_probe():
    """An unknown path fails closed before any probe: no urlopen, no write."""
    _reset_probe_state()
    with _avatar_paths([AVATAR_KEY]), _patched_urlopen(_respond_200) as requests:
        tools = _make_tools()
        record = _make_record()
        calls, fake_call = _spy_call(record)
        tools._call = fake_call
        result = tools.update_model_metadata("test/model", "New Name", "new desc",
                                             avatar_path="models/does-not-exist.png")
        check(result.get("status") == "failed"
              and "not a published avatar" in result.get("error", ""),
              "an unknown path fails closed", f"got {result}")
        check(not requests, "no probe for an unknown path", "urlopen must not be called")
        check(not any(method == "POST" for method, _, _ in calls),
              "no write for an unknown path", "the update must not be attempted")


def test_probe_requests_carry_no_credentials():
    """Security guard: every probe Request is a credential-less HEAD — the
    admin JWT must never leave for GitHub."""
    _reset_probe_state()
    keys = ["models/test/one.png", "models/test/two.png", "models/test/three.png"]
    responders = [_respond_200, _respond_status(404),
                  _respond_raise(urllib.error.URLError("down"))]
    state = {"i": 0}

    def cycling(req):
        responder = responders[state["i"] % len(responders)]
        state["i"] += 1
        return responder(req)

    with _avatar_paths(keys), _patched_urlopen(cycling) as requests:
        tools = _make_tools()
        record = _make_record()
        calls, fake_call = _spy_call(record)
        tools._call = fake_call
        for key in keys:
            tools.update_model_metadata("test/model", "New Name", "new desc",
                                        avatar_path=key)
        check(len(requests) == len(keys), "one probe per avatar URL",
              f"{len(requests)} probes for {len(keys)} URLs")
        problems = _probe_problems(requests)
        check(not problems, "every probe is a HEAD with no Authorization header",
              "; ".join(problems))


def test_scheme_less_base_raises_tool_error():
    """A scheme-less avatar_base_url raises ToolError naming the Valve — a
    misconfiguration must not masquerade as "published". Request() itself
    rejects the URL (ValueError "unknown url type") before any socket opens."""
    _reset_probe_state()
    with _avatar_paths([AVATAR_KEY]), _patched_urlopen(_respond_200) as requests:
        tools = _make_tools(avatar_base_url="base.example/skill")  # no scheme
        record = _make_record()
        calls, fake_call = _spy_call(record)
        tools._call = fake_call
        raised = None
        try:
            tools.update_model_metadata("test/model", "New Name", "new desc",
                                        avatar_path=AVATAR_KEY)
        except tool.ToolError as exc:
            raised = exc
        check(raised is not None, "a scheme-less base raises ToolError",
              "no exception escaped update_model_metadata")
        check(raised is not None and "avatar_base_url" in str(raised),
              "the ToolError names the avatar_base_url Valve", f"got {raised}")
        check(not requests, "no urlopen call for a scheme-less URL",
              "Request() must reject it before any socket")


def test_probe_budget_suppresses_after_cap():
    """After PROBE_FAILURE_BUDGET consecutive transport failures the probes
    stop for the process lifetime, and the payload says so. Each update uses
    a distinct URL, so the cap bounds the probes exactly: fail-open verdicts
    are not cached (unverified), yet each distinct URL still burns one probe
    until suppression flips."""
    _reset_probe_state()
    responder = _respond_raise(urllib.error.URLError("network blackholed"))
    keys = ["models/test/budget-%d.png" % i for i in range(tool.PROBE_FAILURE_BUDGET + 1)]
    with _avatar_paths(keys), _patched_urlopen(responder) as requests:
        tools = _make_tools()
        record = _make_record()
        calls, fake_call = _spy_call(record)
        tools._call = fake_call
        for i, key in enumerate(keys):
            result = tools.update_model_metadata("test/model", "Name %d" % i, "new desc",
                                                 avatar_path=key)
            check(result.get("status") == "updated",
                  f"update {i + 1} still writes (fail open)", f"got {result}")
        check(len(requests) == tool.PROBE_FAILURE_BUDGET,
              "each distinct URL burns exactly one probe before the cap",
              f"{len(requests)} probes for budget {tool.PROBE_FAILURE_BUDGET}")
        check(tool._PROBE_STATE["suppressed"] is True,
              "the budget suppresses further probes", "state not flipped")
        result = tools.update_model_metadata("test/model", "Name after cap", "new desc",
                                             avatar_path=keys[-1])
        check(len(requests) == tool.PROBE_FAILURE_BUDGET,
              "no probe is made after the cap", f"{len(requests)} probes made")
        check(result.get("avatar_probe") == "skipped — consecutive transport failures",
              "the payload reports the skipped probe", f"got {result}")
        check(result.get("status") == "updated", "the write still proceeds",
              f"got {result}")


def test_probe_cache_positive_only():
    """A definitive positive verdict is cached (the second probe does not
    re-HEAD); a 404 is not (a pushed image self-heals); a fail-open transport
    verdict is not cached either — it was never verified."""
    _reset_probe_state()
    with _avatar_paths([AVATAR_KEY]):
        tools = _make_tools()
        with _patched_urlopen(_respond_200) as requests:
            check(tools._avatar_published(PROBE_URL) is True,
                  "the first probe publishes", "")
            check(tools._avatar_published(PROBE_URL) is True,
                  "the cached verdict still reports published", "")
            check(len(requests) == 1, "a positive verdict is cached",
                  f"{len(requests)} HEADs made")

        _reset_probe_state()
        state = {"published": False}

        def flipping(req):
            if not state["published"]:
                raise _http_error(404, req.full_url)
            return _HeadResponse()

        with _patched_urlopen(flipping) as requests:
            check(tools._avatar_published(PROBE_URL) is False, "a 404 fails closed", "")
            check(tools._avatar_published(PROBE_URL) is False,
                  "a 404 is not cached (it re-HEADs)", "")
            check(len(requests) == 2, "a negative verdict re-HEADs",
                  f"{len(requests)} HEADs made")
            state["published"] = True  # the image got pushed
            check(tools._avatar_published(PROBE_URL) is True,
                  "a pushed image self-heals",
                  "a stale 404 must not poison later runs")

        _reset_probe_state()
        with _patched_urlopen(_respond_raise(urllib.error.URLError("blip"))) as requests:
            check(tools._avatar_published(PROBE_URL) is True,
                  "a transport failure fails open", "")
            check(tools._avatar_published(PROBE_URL) is True,
                  "the fail-open verdict is not cached (it re-HEADs)", "")
            check(len(requests) == 2, "an unverified verdict does not stick",
                  f"{len(requests)} HEADs made")


def test_probe_skipped_annotation_on_unchanged_and_dry_run():
    """The budget-suppression note rides on every non-failed payload —
    unchanged and dry_run included, not just the updated path."""
    _reset_probe_state()
    tool._PROBE_STATE["suppressed"] = True  # the budget is already spent
    with _avatar_paths([AVATAR_KEY]):
        # unchanged: the record already carries the requested state
        tools = _make_tools()
        matching = {
            "id": "test/model",
            "name": "New Name",
            "meta": {"description": "new desc", "profile_image_url": PROBE_URL},
            "params": {},
            "is_active": True,
            "write_access": True,
        }
        calls, fake_call = _spy_call(matching)
        tools._call = fake_call
        result = tools.update_model_metadata("test/model", "New Name", "new desc",
                                             avatar_path=AVATAR_KEY)
        check(result.get("status") == "unchanged",
              "the matching record reports unchanged", f"got {result}")
        check(result.get("avatar_probe") == "skipped — consecutive transport failures",
              "the unchanged payload carries the skip note", f"got {result}")
        check(len(calls) == 1 and calls[0][0] == "GET",
              "unchanged performs only the initial record read", f"calls: {calls}")

        # dry_run: a differing record, reported without writing
        tools = _make_tools(dry_run=True)
        calls, fake_call = _spy_call(_make_record())
        tools._call = fake_call
        result = tools.update_model_metadata("test/model", "New Name", "new desc",
                                             avatar_path=AVATAR_KEY)
        check(result.get("status") == "dry_run",
              "the dry-run reports the planned change", f"got {result}")
        check(result.get("avatar_probe") == "skipped — consecutive transport failures",
              "the dry_run payload carries the skip note", f"got {result}")
        check(all(method == "GET" for method, _, _ in calls),
              "dry_run writes nothing", f"calls: {calls}")



def main():
    """Run all tests."""
    test_normalize_route_id()
    test_split_provider()
    test_family_folder()
    test_normalize_avatar_key()
    test_avatar_url()
    test_build_update_form()
    test_states_match()
    test_empty_avatar_base_valve_fails_with_valve_message()
    test_probe_404_and_410_fail_closed()
    test_probe_transport_error_fails_open()
    test_probe_disabled_never_heads()
    test_unknown_avatar_path_fails_before_probe()
    test_probe_requests_carry_no_credentials()
    test_scheme_less_base_raises_tool_error()
    test_probe_budget_suppresses_after_cap()
    test_probe_cache_positive_only()
    test_probe_skipped_annotation_on_unchanged_and_dry_run()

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
