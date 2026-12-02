import pytest

from petitplanet_zero.entry_policy import EntryPolicy, load_entry_policy


def test_entry_policy_loads_auto_entry_timing(tmp_path):
    path = tmp_path / "auto-entry.yaml"
    path.write_text("retry_cooldown_ms: 5500\nretry_jitter_ms: 500\nstart_delay_max_ms: 200\n", encoding="utf-8")
    assert load_entry_policy(path) == EntryPolicy(5500, 500, 200)
    path.write_text("{}", encoding="utf-8")
    assert load_entry_policy(path) == EntryPolicy()


@pytest.mark.parametrize("yaml", [
    "[]", "unexpected: 500", "retry_jitter_ms: true", "retry_jitter_ms: 0.5",
    "start_delay_max_ms: -1", "retry_cooldown_ms: 5500\nretry_jitter_ms: 501",
])
def test_invalid_policy_is_rejected(tmp_path, yaml):
    path = tmp_path / "auto-entry.yaml"
    path.write_text(yaml, encoding="utf-8")
    with pytest.raises(ValueError):
        load_entry_policy(path)
