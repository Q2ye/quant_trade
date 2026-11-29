"""T3-2.2：`DatabaseSettings.PASSWORD` 改 `SecretStr` 后的回归用例（AC-1~AC-9）。

设计意图：口令是**唯一**需要"能取到明文"的敏感字段。
- 字段本身用 `SecretStr`：`repr()` / `str()` / `model_dump()` / `model_dump_json()` / 异常栈
  都只会显示 `**********`（AC-1）；
- 需要真实值的出口只有 `password_plain`（连接 URL、驱动参数）；
- 展示型出口（`get_database_config` / `get_all_settings`）一律掩码。
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy.engine import make_url

from shared.config import config_manager as cm
from shared.config.config_manager import ConfigSettings, DatabaseSettings, ReadOnlyDatabaseSettings

_PLAIN = "Sup3r-Secret-PW-8f21"

_PASSWORD_ENV_KEYS = (
    "DB_PASSWORD",
    "DEV_DB_PASSWORD",
    "PROD_DB_PASSWORD",
    "DB_DEV_PASSWORD",
    "DB_RO_PASSWORD",
)

_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _clean_env_and_warnings(monkeypatch: pytest.MonkeyPatch):
    """清空口令环境变量与告警去重表，避免用例之间互相干扰。"""
    for key in _PASSWORD_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    cm._STRENGTH_WARNED.clear()
    yield
    cm._STRENGTH_WARNED.clear()


def _warnings(caplog: pytest.LogCaptureFixture) -> str:
    return "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and record.name == "shared.config.config_manager"
    )


# ── AC-1：口令不出现在任何文本形式里 ─────────────────────────────


def test_password_is_absent_from_repr_str_and_json():
    settings = DatabaseSettings(PASSWORD=_PLAIN)

    for text in (repr(settings), str(settings), settings.model_dump_json()):
        assert _PLAIN not in text

    # 掩码是 pydantic 的固定形态，用来确保"确实印了东西但没印口令"
    assert "**********" in repr(settings)


def test_password_field_stores_secret_str():
    settings = DatabaseSettings(PASSWORD=_PLAIN)
    assert isinstance(settings.PASSWORD, SecretStr)
    assert settings.password_plain == _PLAIN


# ── AC-3：`DB_PASSWORD` 注入路径 ───────────────────────────────


def test_env_injection_keeps_secret_str(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DB_PASSWORD", _PLAIN)

    settings = DatabaseSettings()

    assert isinstance(settings.PASSWORD, SecretStr)
    assert settings.password_plain == _PLAIN
    assert _PLAIN not in repr(settings)


# ── AC-2：连接 URL 仍带明文（驱动需要），但对象本身不泄漏 ──────────


def test_urls_still_carry_plaintext_for_drivers():
    settings = DatabaseSettings(PASSWORD=_PLAIN)

    assert _PLAIN in settings.url
    assert _PLAIN in settings.async_url
    # 用 SQLAlchemy 自己的解析器交叉验证 URL 结构没被改坏
    assert make_url(settings.async_url).password == _PLAIN
    assert make_url(settings.url).password == _PLAIN
    # 同一对象的口令仍然不落文本
    assert _PLAIN not in repr(settings)


# ── AC-4：`resolve_database_config` 的 setattr 路径 ────────────


def test_resolved_password_stays_secret_str(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DEV_DB_PASSWORD", _PLAIN)

    settings = ConfigSettings()

    # 关键点：setattr 绕过 pydantic 校验，若不显式包 SecretStr，这里会是裸 str
    assert isinstance(settings.DATABASE.PASSWORD, SecretStr)
    assert settings.DATABASE.password_plain == _PLAIN
    assert _PLAIN not in repr(settings.DATABASE)


# ── AC-5：五个消费方拿到的是明文 `str` ──────────────────────────


def _load_backfill_module():
    path = _ROOT / "scripts" / "data" / "backfill_suspend_info.py"
    spec = importlib.util.spec_from_file_location("_t322_backfill", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("module_name", "func_name"),
    [
        ("modules.data.services.market_state_classifier", "_get_db_config"),
        ("modules.strategy.services.training_service", "_default_db_config"),
        ("modules.strategy.strategies.etf.bottom_strategy", "_pg_conn_cfg"),
    ],
)
def test_module_consumers_receive_plain_str(
    module_name: str, func_name: str, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        cm.config.settings.DATABASE, "PASSWORD", SecretStr(_PLAIN), raising=True
    )
    module = importlib.import_module(module_name)
    cfg = getattr(module, func_name)()

    password = cfg["password"]
    assert isinstance(password, str)
    assert not isinstance(password, SecretStr)
    # 评审 F5：原断言只与全局单例比且未要求非空，口令为空时恒真。
    assert password == _PLAIN


def test_backfill_script_consumer_receives_plain_str(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        cm.config.settings.DATABASE, "PASSWORD", SecretStr(_PLAIN), raising=True
    )
    cfg = _load_backfill_module()._get_db_config()

    password = cfg["password"]
    assert isinstance(password, str)
    assert not isinstance(password, SecretStr)
    # 评审 F5：原断言只与全局单例比且未要求非空，口令为空时恒真。
    assert password == _PLAIN


def test_connection_pool_builds_url_with_plain_password(monkeypatch: pytest.MonkeyPatch):
    from shared.database.session.connection_pool import ConnectionPoolManager

    db = cm.config.settings.DATABASE
    monkeypatch.setattr(db, "PASSWORD", SecretStr(_PLAIN), raising=True)
    monkeypatch.setattr(db, "TYPE", "postgresql", raising=True)

    url = ConnectionPoolManager._build_database_url()

    assert _PLAIN in url
    assert make_url(url).password == _PLAIN


# ── AC-6/AC-7：展示型出口掩码 ─────────────────────────────────


def test_get_database_config_masks_password(monkeypatch: pytest.MonkeyPatch):
    # 评审 F3：原断言 `in ("***REDACTED***", "")` 在无 `.env` 的干净检出里恒真
    # （口令本来就是空串），去掉掩码的变异不会被杀。强制非空口令后只接受掩码。
    db = cm.config.settings.DATABASE
    monkeypatch.setattr(db, "PASSWORD", SecretStr(_PLAIN), raising=True)

    cfg = cm.config.get_database_config()

    assert cfg["password"] == "***REDACTED***"
    assert _PLAIN not in str(cfg)


def test_get_all_settings_still_redacts_password():
    data = ConfigSettings().get_all_settings()

    assert data["DATABASE"]["PASSWORD"] == "***REDACTED***"


# ── AC-8：空口令不炸 ─────────────────────────────────────────


def test_empty_password_is_tolerated():
    settings = DatabaseSettings()

    assert isinstance(settings.PASSWORD, SecretStr)
    assert settings.password_plain == ""
    assert settings.url.endswith(f"/{settings.NAME}")
    # 评审 F5：原来是恒真断言（`_PLAIN` 从未赋给该对象）。空口令也必须走 SecretStr。
    # 实测：pydantic 对**空** `SecretStr` 的 JSON 序列化结果是 `''`（非空才是 `**********`），
    # 两种情况都不含明文，所以断言取实际行为而不是想象中的掩码。
    assert settings.model_dump(mode="json")["PASSWORD"] == ""
    assert isinstance(settings.model_dump()["PASSWORD"], SecretStr)


def test_readonly_settings_inherits_secret_str():
    settings = ReadOnlyDatabaseSettings()

    assert isinstance(settings.PASSWORD, SecretStr)
    assert settings.password_plain == ""


# ── AC-9：弱口令告警按明文判定（不能拿掩码去判强度）──────────────


def test_weak_password_warning_uses_plaintext(monkeypatch: pytest.MonkeyPatch, caplog):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DEV_DB_PASSWORD", "123456")

    with caplog.at_level(logging.WARNING):
        ConfigSettings()

    text = _warnings(caplog)
    assert "强度不足" in text
    assert "常见弱口令" in text


def test_construction_time_weak_password_warns(caplog):
    """构造期（不经过 resolve）也必须按明文判强度。"""
    with caplog.at_level(logging.WARNING):
        DatabaseSettings(PASSWORD="123456")

    assert "强度不足" in _warnings(caplog)


def test_strong_password_produces_no_strength_warning(monkeypatch: pytest.MonkeyPatch, caplog):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DEV_DB_PASSWORD", _PLAIN)

    with caplog.at_level(logging.WARNING):
        ConfigSettings()

    assert "强度不足" not in _warnings(caplog)


# ── 评审 F1：`resolve_database_env` 必须把 `SecretStr` 归一为明文 ──


def _load_script_module(relpath: str, name: str):
    path = _ROOT / "scripts" / relpath
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _no_env(key: str, default=None):
    """模拟「该环境变量不存在」：返回调用方给的默认值（而不是恒 None）。"""
    return default

def test_resolve_database_env_unwraps_secret_from_model_dump(
    monkeypatch: pytest.MonkeyPatch,
):
    # 口令只来自通用 `DB_PASSWORD`（没有 DEV_/DB_DEV_ 覆盖）时，`base` 里的值是
    # `SecretStr`；修复前 `resolve_database_env` 原样返回它，脚本拼出的 URL 带掩码。
    # 用 `getenv=lambda ...: None` 把「无环境覆盖」这条路径钉死，不依赖本机 `.env`。
    monkeypatch.setenv("DB_PASSWORD", _PLAIN)
    base = DatabaseSettings().model_dump()
    assert isinstance(base["PASSWORD"], SecretStr)  # 前提：model_dump 不改类型

    values, _ = cm.resolve_database_env(
        "development", base, getenv=_no_env
    )

    assert values["PASSWORD"] == _PLAIN
    assert isinstance(values["PASSWORD"], str)


def test_resolve_database_env_unwraps_in_production_branch(
    monkeypatch: pytest.MonkeyPatch,
):
    # 生产分支同样走 `_plain_password`（评审 F1 指出的 4 个调用点都有 prod 形态）。
    monkeypatch.setenv("DB_PASSWORD", _PLAIN)
    base = DatabaseSettings().model_dump()

    values, _ = cm.resolve_database_env(
        "production", base, getenv=_no_env
    )

    assert values["PASSWORD"] == _PLAIN
    assert isinstance(values["PASSWORD"], str)


def test_resolve_database_env_unwraps_hardcoded_default():
    # 无任何口令环境变量时，`base` 里是 `SecretStr("")`，归一后应是空字符串。
    base = DatabaseSettings().model_dump()

    values, _ = cm.resolve_database_env(
        "development", base, getenv=_no_env
    )

    assert values["PASSWORD"] == ""
    assert isinstance(values["PASSWORD"], str)


def test_script_db_env_url_is_parseable(monkeypatch: pytest.MonkeyPatch):
    # `scripts/_db_env.py` 被 21 个脚本导入，它拼 URL 用的是
    # `DatabaseSettings().model_dump()` + `resolve_database_env`（评审 F1）。
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DEV_DB_USER", "quant_dev")
    monkeypatch.setenv("DEV_DB_PASSWORD", _PLAIN)
    monkeypatch.setenv("DB_PASSWORD", "db-scoped-password-9f3c")

    db_env = _load_script_module("_db_env.py", "_t322_db_env")

    url = db_env.db_url()

    assert make_url(url).password == _PLAIN
    # 归一后 `db_kwargs()` 交给 psycopg2/asyncpg 的必须是 `str`，不是 `SecretStr`。
    assert isinstance(db_env.db_kwargs()["password"], str)


# ── 评审 F4：`get_config("all")` 必须仍可 JSON 序列化且不含明文 ──


def test_get_config_all_is_json_serializable_and_masked(
    monkeypatch: pytest.MonkeyPatch,
):
    import json

    monkeypatch.setattr(
        cm.config.settings.DATABASE, "PASSWORD", SecretStr(_PLAIN), raising=True
    )

    payload = cm.config.get_config("all")
    dumped = json.dumps(payload)

    assert _PLAIN not in dumped
    assert payload["DATABASE"]["PASSWORD"] == "***REDACTED***"
