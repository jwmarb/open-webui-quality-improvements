"""Offline tests for the Thinking Slider filter and installer."""

from __future__ import annotations

import asyncio
import json
import pathlib
import sys
from urllib.parse import unquote

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import install  # noqa: E402
from filter import (  # noqa: E402
    PROFILE_RULES,
    PROFILES,
    Filter,
    apply_params,
    detect_profile,
    parse_level,
    translate,
)


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- profiles

#: Every chat model the target instance served when the profiles were measured
#: (docs/PROBE.md) -> the profile it must get. None = no slider, on purpose.
SERVED = {
    "anthropic/claude-opus-4.6": "claude",
    "anthropic/claude-opus-5": "claude",
    "anthropic/claude-opus-5.5": "claude",
    "anthropic/claude-sonnet-4.6": "claude",
    "anthropic/claude-sonnet-5": "claude",
    "anthropic/claude-sonnet-5.5": "claude",
    "anthropic/claude-haiku-4.5": "claude",
    "anthropic/claude-haiku-5.5": "openrouter",
    "openai/gpt-6-luna": "openrouter",
    "qwen/qwen3.8-omni-flash": "openrouter",
    "xiaomi/mimo-v2.6-flash": "openrouter",
    "openai/gpt-oss-120b": "gpt-oss",
    "deepseek/deepseek-v4-flash": "deepseek",
    "deepseek/deepseek-v4-pro": "deepseek",
    "qwen/qwen3.8-27b": "qwen3.8-llamacpp",
    "qwen/qwen3.6-35b-a3b": "chat-template",
    "accio-lab/occamy-1.0": "chat-template",
    "apodex/apodex-1.1-mini": "chat-template",
    "xhtoken/spark-x2.6-4b": "spark",
    "inclusionai/ling-3.1-flash": "ling",
    "meta/muse-spark-1.3-contributor": "muse",
    "google/gemma-4-31b": "gemma",
    # No working knob on this route (LiteLLM drops every reasoning param, or none had an effect).
    "openai/gpt-5.6-luna": None,
    "openai/gpt-5.6-sol": None,
    "openai/gpt-5.6-terra": None,
    "amazon/nova-pro-v1": None,
    "meta/llama4-maverick-17b-instruct-v1": None,
    "z-ai/glm-5.3-flash": None,
    "liquidai/lfm-2.5-24b-a2b": None,
    "google/gemma-4-12b-it": None,
    "apodex/apodex-1.1-mini:free": None,
    # Not chat models / agents / unmeasured lookalikes.
    "qwen/qwen3-embedding-0.6b": None,
    "qwen-qwen-38-27b-non-reasoning": None,
    "subagent-worker": None,
    "anthropic/claude-3.5-haiku": None,
    "anthropic/claude3.7-sonnet": None,
    "qwen/qwen3-coder": None,
    "qwen/qwen3-235b-a22b-2507": None,
    "": None,
}


@pytest.mark.parametrize("model_id,expected", sorted(SERVED.items()))
def test_detect_profile(model_id, expected):
    assert detect_profile(model_id) == expected


def test_detect_profile_is_case_insensitive():
    assert detect_profile("  ANTHROPIC/Claude-Opus-5 ") == "claude"


def test_rules_and_profiles_agree():
    assert {p for p, _ in PROFILE_RULES} == set(PROFILES)


@pytest.mark.parametrize("profile", sorted(PROFILES))
def test_profile_shape(profile):
    spec = PROFILES[profile]
    steps = spec["steps"]
    keys = [s[0] for s in steps]
    levels = [s[2] for s in steps]
    assert len(steps) >= 2  # Open WebUI rejects a slider with fewer options
    assert len(set(keys)) == len(keys)
    assert levels == sorted(set(levels)) and all(0 <= lv <= 100 for lv in levels)
    assert spec["default"] is None  # an untouched slider sends nothing
    outputs = [json.dumps(s[3], sort_keys=True) for s in steps]
    assert len(set(outputs)) == len(outputs)  # every step does something different


# Values each route rejected when probed (docs/PROBE.md).
REJECTED = {
    "gpt-oss": [{"reasoning_effort": "none"}],
    "qwen3.8-llamacpp": [{"reasoning_effort": "high"}, {"reasoning_effort": "minimal"}],
    "muse": [{"reasoning": {"enabled": False}}],
}


@pytest.mark.parametrize("profile", sorted(REJECTED))
def test_never_sends_rejected_values(profile):
    sent = [translate(profile, lv) for lv in range(101)]
    for bad in REJECTED[profile]:
        assert bad not in sent


def test_no_raw_anthropic_thinking_block_anywhere():
    for profile in PROFILES:
        for lv in range(101):
            assert "thinking" not in translate(profile, lv)


@pytest.mark.parametrize(
    "profile,level,expected",
    [
        ("claude", 0, {"reasoning_effort": "none"}),
        ("claude", 12, {"reasoning_effort": "none"}),
        ("claude", 13, {"reasoning_effort": "low"}),
        ("claude", 100, {"reasoning_effort": "max"}),
        ("openrouter", 0, {"reasoning": {"enabled": False}}),
        ("openrouter", 100, {"reasoning": {"effort": "xhigh"}}),
        ("gpt-oss", 0, {"reasoning_effort": "low"}),
        ("deepseek", 50, {"reasoning_effort": "low"}),  # tie between low/high goes low
        ("qwen3.8-llamacpp", 75, {"reasoning_effort": "medium"}),  # tie 50/100 -> lower
        ("qwen3.8-llamacpp", 100, {"reasoning_effort": "xhigh"}),
        ("chat-template", 0, {"chat_template_kwargs": {"enable_thinking": False}}),
        ("chat-template", 49, {"chat_template_kwargs": {"enable_thinking": False}}),
        ("chat-template", 51, {"chat_template_kwargs": {"enable_thinking": True}}),
        ("muse", 0, {"reasoning": {"effort": "low"}}),
        ("gemma", 100, {"reasoning_effort": "high"}),
    ],
)
def test_translate(profile, level, expected):
    assert translate(profile, level) == expected


def test_translate_returns_a_copy():
    translate("openrouter", 0)["reasoning"]["enabled"] = True
    assert translate("openrouter", 0) == {"reasoning": {"enabled": False}}


def test_translate_unknown_profile():
    assert translate("nope", 50) == {}


@pytest.mark.parametrize(
    "raw,expected",
    [(50, 50), ("75", 75), (25.4, 25), ("99.6", 100), (150, 100), (-3, 0), ("abc", None), (None, None),
     (True, None), (float("inf"), None), (float("nan"), None), ([], None)],
)
def test_parse_level(raw, expected):
    assert parse_level(raw) == expected


# --------------------------------------------------------------------------- apply_params


def test_apply_params_merges_template_kwargs():
    body = {"chat_template_kwargs": '{"keep": 1, "enable_thinking": true}'}
    apply_params(body, {"chat_template_kwargs": {"enable_thinking": False}})
    assert body["chat_template_kwargs"] == {"keep": 1, "enable_thinking": False}


def test_apply_params_reasoning_switches_replace_each_other():
    body = {"reasoning": {"effort": "high", "exclude": True}}
    apply_params(body, {"reasoning": {"enabled": False}})
    assert body["reasoning"] == {"exclude": True, "enabled": False}


@pytest.mark.parametrize("junk", ["not json", "[1, 2]", [1, 2], 5])
def test_apply_params_replaces_junk(junk):
    body = {"chat_template_kwargs": junk}
    apply_params(body, {"chat_template_kwargs": {"enable_thinking": True}})
    assert body["chat_template_kwargs"] == {"enable_thinking": True}


def test_apply_params_scalar_overwrites():
    body = {"reasoning_effort": "high"}
    apply_params(body, {"reasoning_effort": "none"})
    assert body == {"reasoning_effort": "none"}


# --------------------------------------------------------------------------- filter inlet


def body(model, **extra):
    return {"model": model, "messages": [{"role": "user", "content": "hi"}], **extra}


def test_no_thinking_level_is_untouched():
    b = body("anthropic/claude-opus-4.6", reasoning_effort="high")
    assert run(Filter().inlet(dict(b))) == b


@pytest.mark.parametrize(
    "model,level,expected",
    [
        ("anthropic/claude-opus-4.6", 75, {"reasoning_effort": "high"}),
        ("openai/gpt-6-luna", 0, {"reasoning": {"enabled": False}}),
        ("openai/gpt-oss-120b", 0, {"reasoning_effort": "low"}),
        ("qwen/qwen3.8-27b", 100, {"reasoning_effort": "xhigh"}),
        ("qwen/qwen3.6-35b-a3b", 0, {"chat_template_kwargs": {"enable_thinking": False}}),
        ("inclusionai/ling-3.1-flash", 100, {"reasoning": {"enabled": True}}),
    ],
)
def test_inlet_translates(model, level, expected):
    out = run(Filter().inlet(body(model, thinking_level=level)))
    assert out == {**body(model), **expected}


@pytest.mark.parametrize("model", ["openai/gpt-5.6-sol", "z-ai/glm-5.3-flash", "qwen/qwen3-embedding-0.6b", ""])
def test_unsupported_models_only_lose_the_level(model):
    assert run(Filter().inlet(body(model, thinking_level=50))) == body(model)


def test_ollama_options_level_is_stripped_and_used():
    b = {"model": "qwen/qwen3.6-35b-a3b", "messages": [], "options": {"thinking_level": 0, "num_ctx": 8}}
    out = run(Filter().inlet(b))
    assert out["options"] == {"num_ctx": 8}
    assert out["chat_template_kwargs"] == {"enable_thinking": False}


def test_disabled_still_strips_the_level():
    out = run(Filter({"enabled": False}).inlet(body("anthropic/claude-opus-4.6", thinking_level=50)))
    assert out == body("anthropic/claude-opus-4.6")


def test_excluded_model():
    f = Filter({"excluded_models": "qwen/qwen3.8-27b, other"})
    assert run(f.inlet(body("qwen/qwen3.8-27b", thinking_level=0))) == body("qwen/qwen3.8-27b")


@pytest.mark.parametrize("raw", ["lots", None, [], {"a": 1}, True])
def test_garbage_level_is_dropped(raw):
    assert run(Filter().inlet(body("openai/gpt-oss-120b", thinking_level=raw))) == body("openai/gpt-oss-120b")


def test_inlet_never_raises():
    class Boom(dict):
        def get(self, *a, **k):
            raise RuntimeError("boom")

    b = Boom(model="anthropic/claude-opus-4.6", thinking_level=50)
    assert run(Filter().inlet(b)) is b
    assert "thinking_level" not in b


def test_unknown_config_keys_are_ignored():
    assert Filter({"budget_ratio": 0.8, "debug": True}).valves.debug is True


# --------------------------------------------------------------------------- installer: pure parts


SOURCE = (ROOT / "filter.py").read_text(encoding="utf-8")


def test_installer_reads_the_filter_tables():
    rules, profiles = install.load_profiles(SOURCE)
    assert rules == PROFILE_RULES and profiles == PROFILES


def test_installer_rules_agree_with_the_filter():
    rules, _ = install.load_profiles(SOURCE)
    for model_id in SERVED:
        assert install.profile_for(model_id, rules) == detect_profile(model_id), model_id


def test_build_control_shape():
    _, profiles = install.load_profiles(SOURCE)
    control = install.build_control("claude", profiles)
    assert control["display"] == "slider" and control["label"] == "Thinking"
    assert "default" not in control
    assert list(control["options"]) == ["off", "low", "medium", "high", "max"]
    assert control["options"]["max"] == {"label": "Max", "params": {"thinking_level": 100}}
    assert install.is_ours(control)


def test_canonical_control():
    _, profiles = install.load_profiles(SOURCE)
    desired = install.build_control("claude", profiles)
    stored = json.loads(json.dumps(desired))
    assert install._canonical_control(stored) == install._canonical_control(desired)
    assert install._canonical_control({**desired, "default": None}) == install._canonical_control(desired)
    reordered = {**desired, "options": dict(reversed(list(desired["options"].items())))}
    assert install._canonical_control(reordered) != install._canonical_control(desired)  # order is the slider
    assert install._canonical_control(None) is None


@pytest.mark.parametrize(
    "control,ours",
    [
        ({"label": "T", "options": {"a": {"label": "A", "params": {"thinking_level": 0}}}}, True),
        ({"label": "T", "options": {"a": {"label": "A", "params": {"reasoning_effort": "low"}}}}, False),
        ({"label": "T", "options": {"a": {"label": "A", "params": {"thinking_level": 0, "x": 1}}}}, False),
        ({"label": "T", "options": {"a": {"label": "A", "params": {"thinking_level": True}}}}, False),
        ({"label": "T", "options": {}}, False),
        (None, False),
    ],
)
def test_is_ours(control, ours):
    assert install.is_ours(control) is ours


def test_model_form_keeps_grants_and_images_out():
    record = {
        "id": "m", "name": "M", "base_model_id": None, "is_active": False,
        "access_grants": [{"principal_id": "*"}],
        "meta": {"description": "d", "profile_image_url": "data:x", "voice_avatar": {}, "tags": []},
        "params": {"system": "s"},
    }
    form = install.model_form(record, {"system": "s", "model_controls": {}})
    assert "access_grants" not in form and "is_active" not in form
    assert form["meta"] == {"description": "d", "tags": []}
    assert form["params"]["system"] == "s"


# --------------------------------------------------------------------------- installer: against a fake API


class FakeApi:
    """Enough of install.Api: served list, per-id records, model update, functions."""

    def __init__(self, served, records, base_only=()):
        self.served = list(served)
        self.records = records
        self.base_only = list(base_only)  # records listed by /models/base but not served
        self.writes: list[tuple[str, str]] = []
        self.functions: dict[str, dict] = {}
        self.fail_update_for: set[str] = set()

    def get(self, path):
        if path == "/api/models":
            return {"data": [{"id": mid} for mid in self.served]}
        if path == "/api/v1/models/base":
            return [{"id": mid} for mid in sorted(set(self.served) | set(self.base_only)) if mid in self.records]
        raise AssertionError(path)

    def get_or_none(self, path, absent=(404,)):
        if path.startswith("/api/v1/models/model?id="):
            mid = unquote(path.split("id=", 1)[1])
            rec = self.records.get(mid)
            return json.loads(json.dumps({"write_access": True, **rec})) if rec else None
        if path.startswith("/api/v1/functions/id/"):
            fid = path.rsplit("/", 1)[1]
            return json.loads(json.dumps(self.functions[fid])) if fid in self.functions else None
        raise AssertionError(path)

    def post(self, path, form):
        self.writes.append(("POST", path))
        if path == "/api/v1/models/model/update":
            if form["id"] in self.fail_update_for:
                raise install.ApiError(500, "POST", path, "boom")
            self.records[form["id"]]["params"] = form["params"]
            return form
        if path == "/api/v1/functions/create":
            self.functions[form["id"]] = {**form, "is_active": False, "is_global": False}
            return form
        fid = path.split("/api/v1/functions/id/", 1)[1].split("/", 1)[0]
        if path.endswith("/toggle/global"):
            self.functions[fid]["is_global"] = not self.functions[fid]["is_global"]
        elif path.endswith("/toggle"):
            self.functions[fid]["is_active"] = not self.functions[fid]["is_active"]
        elif path.endswith("/update"):
            self.functions[fid].update(form)
        return {}

    def delete(self, path):
        self.writes.append(("DELETE", path))
        fid = path.split("/api/v1/functions/id/", 1)[1].split("/", 1)[0]
        self.functions.pop(fid, None)


def record(mid, **extra):
    return {"id": mid, "name": mid, "base_model_id": None, "meta": {}, "params": {}, **extra}


OTHER = {"label": "Speed", "options": {"fast": {"label": "Fast", "params": {"service_tier": "flex"}}}}


def controls_of(api, mid):
    return api.records[mid]["params"].get("model_controls")


def test_sync_adds_preserves_and_is_idempotent():
    api = FakeApi(
        served=["anthropic/claude-opus-4.6", "anthropic/claude-haiku-4.5", "openai/gpt-5.6-sol",
                "subagent-worker", "qwen/qwen3.8-27b"],
        records={
            "anthropic/claude-opus-4.6": record("anthropic/claude-opus-4.6",
                                                params={"function_calling": "native",
                                                        "model_controls": {"speed": OTHER}}),
            "openai/gpt-5.6-sol": record("openai/gpt-5.6-sol"),
            "subagent-worker": record("subagent-worker", base_model_id="qwen/qwen3.8-27b"),
            "qwen/qwen3.8-27b": record("qwen/qwen3.8-27b"),
        },
    )
    tally = install.sync_controls(api, SOURCE, dry_run=False)
    assert tally.counts == {"added": 2, "skipped": 1}  # haiku-4.5 has no record
    opus = api.records["anthropic/claude-opus-4.6"]["params"]
    assert opus["function_calling"] == "native"
    assert opus["model_controls"]["speed"] == OTHER
    assert opus["model_controls"]["thinking"]["display"] == "slider"
    assert controls_of(api, "openai/gpt-5.6-sol") is None
    assert controls_of(api, "subagent-worker") is None

    api.writes.clear()
    assert install.sync_controls(api, SOURCE, dry_run=False).counts == {"unchanged": 2, "skipped": 1}
    assert api.writes == []


def test_sync_removes_our_stale_slider_only():
    _, profiles = install.load_profiles(SOURCE)
    ours = install.build_control("claude", profiles)
    api = FakeApi(
        served=["openai/gpt-5.6-sol", "subagent-worker"],
        records={
            "openai/gpt-5.6-sol": record("openai/gpt-5.6-sol", params={"model_controls": {"thinking": ours}}),
            "subagent-worker": record("subagent-worker", base_model_id="x",
                                      params={"model_controls": {"thinking": ours, "speed": OTHER}}),
        },
    )
    assert install.sync_controls(api, SOURCE, dry_run=False).counts == {"removed": 2}
    assert controls_of(api, "openai/gpt-5.6-sol") == {}
    assert controls_of(api, "subagent-worker") == {"speed": OTHER}


def test_sync_leaves_a_foreign_thinking_control_alone():
    foreign = {"label": "Thinking", "options": {"hi": {"label": "Hi", "params": {"reasoning_effort": "high"}}}}
    api = FakeApi(
        served=["anthropic/claude-opus-4.6", "openai/gpt-5.6-sol"],
        records={
            "anthropic/claude-opus-4.6": record("anthropic/claude-opus-4.6",
                                                params={"model_controls": {"thinking": foreign}}),
            "openai/gpt-5.6-sol": record("openai/gpt-5.6-sol", params={"model_controls": {"thinking": foreign}}),
        },
    )
    tally = install.sync_controls(api, SOURCE, dry_run=False)
    assert tally.counts == {"skipped": 1}
    assert api.writes == []
    install.remove_controls(api, dry_run=False)
    assert api.writes == []


def test_sync_never_writes_without_write_access():
    # GET /models/model returns params={} to a caller without write access.
    api = FakeApi(served=["anthropic/claude-opus-4.6"],
                  records={"anthropic/claude-opus-4.6": record("anthropic/claude-opus-4.6", write_access=False)})
    assert install.sync_controls(api, SOURCE, dry_run=False).counts == {"skipped": 1}
    assert api.writes == []


def test_one_failed_model_does_not_stop_the_run():
    api = FakeApi(
        served=["anthropic/claude-opus-4.6", "qwen/qwen3.8-27b"],
        records={"anthropic/claude-opus-4.6": record("anthropic/claude-opus-4.6"),
                 "qwen/qwen3.8-27b": record("qwen/qwen3.8-27b")},
    )
    api.fail_update_for = {"anthropic/claude-opus-4.6"}
    tally = install.sync_controls(api, SOURCE, dry_run=False)
    assert tally.counts == {"failed": 1, "added": 1} and tally.failed == 1
    assert "thinking" in controls_of(api, "qwen/qwen3.8-27b")


def test_dry_run_changes_nothing():
    api = FakeApi(served=["qwen/qwen3.8-27b"], records={"qwen/qwen3.8-27b": record("qwen/qwen3.8-27b")})
    assert install.sync_controls(api, SOURCE, dry_run=True).counts == {"added": 1}
    assert api.writes == []
    assert install.filter_state(api, SOURCE) == "would be created"


def test_upsert_filter_create_then_unchanged_then_update():
    api = FakeApi(served=[], records={})
    assert install.upsert_filter(api, SOURCE) == "created"
    fn = api.functions[install.FILTER_ID]
    assert fn["is_active"] and fn["is_global"]
    assert install.filter_state(api, SOURCE) == "unchanged"
    api.writes.clear()
    assert install.upsert_filter(api, SOURCE) == "unchanged"
    assert api.writes == []
    assert install.upsert_filter(api, SOURCE + "\n# changed\n") == "updated"


def test_upsert_filter_missing_is_active_makes_no_toggle():
    # A read-back whose JSON has NO is_active key must not be read as inactive:
    # the toggle would flip a working filter off.
    api = FakeApi(served=[], records={})
    api.functions[install.FILTER_ID] = {
        "id": install.FILTER_ID, "name": install.FILTER_NAME,
        "content": install.replace_imports(SOURCE), "type": "filter",
        "meta": {"description": install.FILTER_DESCRIPTION},
        "is_global": True}
    assert install.upsert_filter(api, SOURCE) == "unchanged"
    assert api.writes == []
    assert install.filter_state(api, SOURCE) == "unchanged"


def test_uninstall_removes_sliders_everywhere_then_the_filter():
    _, profiles = install.load_profiles(SOURCE)
    ours = install.build_control("claude", profiles)
    api = FakeApi(
        served=["anthropic/claude-opus-4.6"],
        records={
            "anthropic/claude-opus-4.6": record("anthropic/claude-opus-4.6",
                                                params={"model_controls": {"thinking": ours, "speed": OTHER}}),
            "anthropic/claude-sonnet-4.6": record("anthropic/claude-sonnet-4.6",  # inactive: not served
                                                  params={"model_controls": {"thinking": ours}}),
        },
        base_only=["anthropic/claude-sonnet-4.6"],
    )
    install.upsert_filter(api, SOURCE)
    api.writes.clear()
    assert install.uninstall(api, dry_run=False) == 0
    assert controls_of(api, "anthropic/claude-opus-4.6") == {"speed": OTHER}
    assert controls_of(api, "anthropic/claude-sonnet-4.6") == {}
    assert install.FILTER_ID not in api.functions
    assert api.writes[-1][0] == "DELETE"  # the filter goes last


def test_uninstall_keeps_the_filter_when_a_slider_cannot_be_removed():
    _, profiles = install.load_profiles(SOURCE)
    ours = install.build_control("claude", profiles)
    api = FakeApi(served=["anthropic/claude-opus-4.6"],
                  records={"anthropic/claude-opus-4.6": record("anthropic/claude-opus-4.6",
                                                               params={"model_controls": {"thinking": ours}})})
    install.upsert_filter(api, SOURCE)
    api.fail_update_for = {"anthropic/claude-opus-4.6"}
    assert install.uninstall(api, dry_run=False) == 1
    assert install.FILTER_ID in api.functions


def test_uninstall_with_filter_only_is_refused():
    with pytest.raises(SystemExit):
        install.main(["--uninstall", "--filter-only", "--token", "t"])


# --------------------------------------------------------------------------- installer: credentials


def _clear_env(monkeypatch):
    for names in install.ENV_KEYS.values():
        for name in names:
            monkeypatch.delenv(name, raising=False)


def test_credentials_accept_the_repo_env_name(monkeypatch):
    _clear_env(monkeypatch)
    env = {"OPEN_WEBUI_JWT": "jwt-from-dotenv"}
    layer = {name: install._first(install.ENV_KEYS[name], env) for name in ("token", "email", "password")}
    assert install.choose_credential({}, {}, layer)[:2] == ("token", "jwt-from-dotenv")
    assert install.choose_credential({"token": "cli"}, {}, layer)[:2] == ("token", "cli")


def test_environment_beats_dotenv(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("OPENWEBUI_URL", "http://env")
    assert install.setting({"OPENWEBUI_URL": "http://dotenv"}, "base_url") == "http://env"
    monkeypatch.delenv("OPENWEBUI_URL")
    assert install.setting({"OPENWEBUI_URL": "http://dotenv"}, "base_url") == "http://dotenv"


def test_cli_password_beats_an_env_token(monkeypatch):
    _clear_env(monkeypatch)
    mode, _value, email, password = install.choose_credential(
        {"token": None, "email": "a@b", "password": "pw"}, {"token": "ENV", "email": None, "password": None}, {})
    assert (mode, email, password) == ("password", "a@b", "pw")


def test_password_mode_fills_missing_parts_from_lower_layers(monkeypatch):
    _clear_env(monkeypatch)
    assert install.choose_credential({"password": "pw"}, {}, {"email": "d@e"}) == ("password", None, "d@e", "pw")
