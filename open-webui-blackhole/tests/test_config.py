from open_webui_blackhole.config import (
    CompactionConfig,
    MemoryConfig,
    ModelsConfig,
    default_config,
    parse_config,
)


def test_default_config_matches_spec():
    cfg = default_config()
    assert cfg.compaction == CompactionConfig(True, 24000, 0.75, 4000, 6)
    assert cfg.memory == MemoryConfig(True, 8000, 40, 12, 25, 1500)
    assert cfg.models == ModelsConfig((), (), ())
    assert cfg.cooldown_seconds == 60
    assert cfg.debug is False


def test_parse_config_keeps_valid_siblings_and_defaults_invalid_fields():
    cfg = parse_config({
        "compaction": {"enabled": False, "keepRecentMessages": -1},
        "memory": {"observerThresholdTokens": 9000},
        "models": {"observer": ["provider/cheap", "", 7]},
        "cooldownSeconds": 10,
    })
    assert cfg.compaction.enabled is False
    assert cfg.compaction.keep_recent_messages == 6
    assert cfg.memory.observer_threshold_tokens == 9000
    assert cfg.models.observer == ("provider/cheap",)
    assert cfg.cooldown_seconds == 30


def test_parse_config_absent_compact_after_tokens_key_falls_back_to_default():
    assert parse_config({'compaction': {}}).compaction.compact_after_tokens == 24000
