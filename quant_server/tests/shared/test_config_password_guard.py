"""T3-2：数据库口令不得在代码里有兜底字面量，且缺失/过弱必须在构造期告警。

背景：`DatabaseSettings.PASSWORD` 曾默认 `"123456"`，`.env` 缺失或 `DEV_DB_PASSWORD` /
`PROD_DB_PASSWORD` 没配时会静默用弱口令连库（"口令没配"被伪装成"口令配了"）。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from pydantic import SecretStr

from shared.config.config_manager import DatabaseSettings, resolve_database_env

_PASSWORD_SOURCES = (
    "DB_PASSWORD", "DEV_DB_PASSWORD", "PROD_DB_PASSWORD", "DB_DEV_PASSWORD", "DB_RO_PASSWORD",
)

# 非空口令字面量：password = "xxx" / PASSWORD: str = "xxx"（空的 `""` 是"无兜底"，允许）
_LITERAL_RE = re.compile(
    r"(?i)\b(password|passwd|pwd)\b\s*(?::\s*[A-Za-z_\[\], |]+)?\s*[:=]\s*[\"'][^\"']+[\"']"
)


@pytest.fixture(autouse=True)
def _reset_strength_warned():
    """`_STRENGTH_WARNED` 是进程级去重表，用例之间必须清空，否则后面的用例收不到告警。"""
    from shared.config import config_manager as cm

    cm._STRENGTH_WARNED.clear()
    yield
    cm._STRENGTH_WARNED.clear()


def _clear_password_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _PASSWORD_SOURCES:
        monkeypatch.delenv(key, raising=False)


def _warnings(caplog: pytest.LogCaptureFixture) -> str:
    return "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and record.name == "shared.config.config_manager"
    )


def test_default_password_is_empty_not_a_literal():
    """默认值必须是空口令：代码里不能有可用的兜底口令。"""
    # 2026-11-29（T3-2.2）：字段类型改 `SecretStr`，意图不变（默认不可用）。
    default = DatabaseSettings.model_fields["PASSWORD"].default
    assert isinstance(default, SecretStr)
    assert default.get_secret_value() == ""


def test_config_module_has_no_password_literal():
    """`config_manager.py` 源码里不能出现口令字面量（AC-1 的测试版）。"""
    source = Path(__file__).resolve().parents[2] / "shared" / "config" / "config_manager.py"
    hits = [
        f"{i}: {line.strip()}"
        for i, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1)
        if _LITERAL_RE.search(line)
    ]
    assert hits == [], f"仍存在口令字面量：{hits}"


@pytest.mark.parametrize("password", ["123456", "password", "12345678", "qwerty"])
def test_common_weak_password_is_warned(password, caplog):
    caplog.set_level(logging.WARNING, logger="shared.config.config_manager")
    DatabaseSettings(PASSWORD=password)

    message = _warnings(caplog)
    assert "强度不足" in message, message
    assert "常见弱口令" in message, message


@pytest.mark.parametrize("password", ["abc", "a1", "1234"])
def test_short_password_is_warned_as_too_short(password, caplog):
    caplog.set_level(logging.WARNING, logger="shared.config.config_manager")
    DatabaseSettings(PASSWORD=password)

    message = _warnings(caplog)
    assert "强度不足" in message, message
    assert "过短" in message, message


def test_strong_password_is_silent(caplog):
    caplog.set_level(logging.WARNING, logger="shared.config.config_manager")
    DatabaseSettings(PASSWORD="Str0ng-Random-Passphrase-42")

    assert _warnings(caplog) == ""


def test_empty_password_without_any_source_is_warned(monkeypatch, caplog):
    _clear_password_env(monkeypatch)
    caplog.set_level(logging.WARNING, logger="shared.config.config_manager")
    DatabaseSettings()

    message = _warnings(caplog)
    assert "口令未配置" in message, message


def test_empty_password_with_prefixed_source_is_not_a_false_alarm(monkeypatch, caplog):
    """`scripts/_db_env.py` 先构默认对象、再按 DEV_/PROD_ 前缀覆盖，不应误报"未配置"。"""
    _clear_password_env(monkeypatch)
    monkeypatch.setenv("DEV_DB_PASSWORD", "from-env-only")
    caplog.set_level(logging.WARNING, logger="shared.config.config_manager")
    DatabaseSettings()

    assert _warnings(caplog) == ""


def test_base_password_no_longer_leaks_into_environment_resolution(monkeypatch):
    """回退语义未变：环境前缀键缺省时回退 base（此时 base 的口令是调用方给的，不是 123456）。"""
    _clear_password_env(monkeypatch)
    base = {"HOST": "h", "PORT": 5432, "USER": "u", "PASSWORD": "", "NAME": "n"}
    values, missing = resolve_database_env(
        "production", base, lambda key, default=None: default
    )

    assert values["PASSWORD"] == ""
    assert "PROD_DB_PASSWORD" in missing


def test_resolved_prefixed_password_is_warned_on_real_startup_path(monkeypatch, caplog):
    """真实启动路径必须告警：口令来自 DEV_DB_PASSWORD（构造期 DB_ 前缀读不到）。

    `resolve_database_config` 用 `setattr` 写入口令，**不会**触发 pydantic validator，
    因此必须在解析后再判一次，否则"口令偏弱"只在测试里可见、真实启动永远静默。
    """
    _clear_password_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DEV_DB_PASSWORD", "123456")

    from shared.config.config_manager import ConfigSettings

    with caplog.at_level(logging.WARNING):
        settings = ConfigSettings()

    assert settings.DATABASE.password_plain == "123456"
    assert "强度不足" in _warnings(caplog)
    assert "常见弱口令" in _warnings(caplog)


def test_resolved_strong_prefixed_password_is_silent(monkeypatch, caplog):
    """解析后口令达标时不得再刷告警（避免每次启动都有一条噪声）。"""
    _clear_password_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DEV_DB_PASSWORD", "Str0ng-Random-Pass-9f3c")

    from shared.config.config_manager import ConfigSettings

    with caplog.at_level(logging.WARNING):
        ConfigSettings()

    assert _warnings(caplog) == ""


def test_strong_db_password_overridden_by_weak_prefixed_password_is_warned(monkeypatch, caplog):
    """构造期口令强、但环境前缀口令弱（最终生效的是弱口令）→ 必须告警。

    这是评审指出的真实漏报：只用 `base["PASSWORD"]` 是否为空当门槛，会漏掉
    「`DB_PASSWORD` 强 + `DEV_DB_PASSWORD` 弱」→ 最终连库用的是弱口令却全程静默。
    """
    _clear_password_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DB_PASSWORD", "Str0ng-Random-Pass-9f3c")
    monkeypatch.setenv("DEV_DB_PASSWORD", "123456")

    from shared.config.config_manager import ConfigSettings

    with caplog.at_level(logging.WARNING):
        settings = ConfigSettings()

    assert settings.DATABASE.password_plain == "123456"
    assert "强度不足" in _warnings(caplog)


def test_legacy_db_dev_password_name_is_accepted_without_false_alarm(monkeypatch, caplog):
    """旧名 `DB_DEV_PASSWORD` 是 `resolve_database_env` 的兼容回退 → 不应报"未配置"。"""
    _clear_password_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DB_DEV_PASSWORD", "Str0ng-Random-Pass-9f3c")

    from shared.config.config_manager import ConfigSettings

    with caplog.at_level(logging.WARNING):
        settings = ConfigSettings()

    assert settings.DATABASE.password_plain == "Str0ng-Random-Pass-9f3c"
    assert "未配置" not in _warnings(caplog)


def test_readonly_password_source_is_not_main_password(monkeypatch, caplog):
    """只配 `DB_RO_PASSWORD` 不能被当成"主库口令已配"（否则主库缺口令静默）。"""
    _clear_password_env(monkeypatch)
    monkeypatch.setenv("DB_RO_PASSWORD", "Ro-Strong-Pass-1")

    from shared.config.config_manager import DatabaseSettings

    with caplog.at_level(logging.WARNING):
        DatabaseSettings()

    assert "未配置" in _warnings(caplog)


def test_readonly_settings_warn_when_ro_password_missing(monkeypatch, caplog):
    """主库配了口令、只读库没配 → `ReadOnlyDatabaseSettings()` 自身要告警"未配置"。"""
    _clear_password_env(monkeypatch)
    monkeypatch.setenv("DEV_DB_PASSWORD", "Str0ng-Random-Pass-9f3c")

    from shared.config.config_manager import ReadOnlyDatabaseSettings

    with caplog.at_level(logging.WARNING):
        ReadOnlyDatabaseSettings()

    assert "DB_RO_PASSWORD" in _warnings(caplog)
    assert "未配置" in _warnings(caplog)


def test_weak_password_is_warned_only_once(monkeypatch, caplog):
    """pydantic-settings 两阶段校验会重复调用 validator → 同一条告警只出现一次。"""
    _clear_password_env(monkeypatch)
    monkeypatch.setenv("DB_PASSWORD", "123456")

    from shared.config.config_manager import DatabaseSettings

    with caplog.at_level(logging.WARNING):
        DatabaseSettings()

    hits = [r for r in caplog.records if "强度不足" in r.getMessage()]
    assert len(hits) == 1
