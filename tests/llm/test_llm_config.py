import os
import runpy
from pathlib import Path

import pytest

from dafny_agents.llm import (
    LLMSettings, OpenAICompatibleProvider, ProviderConfigError, load_settings, resolve_api_key,
)


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_llm.py"


def test_defaults_with_empty_env():
    settings = load_settings({})
    assert settings == LLMSettings()
    assert settings.base_url == "https://api.deepseek.com"
    assert settings.model == "deepseek-flash"
    assert settings.api_key_env == "LLM_API_KEY"
    assert settings.thinking == "disabled"
    assert settings.temperature == 0.0
    assert settings.max_output_tokens == 4096
    assert settings.max_retries == 0


def test_env_overrides_every_field():
    settings = load_settings({
        "LLM_BASE_URL": "http://localhost:11434/v1",
        "LLM_MODEL": "qwen2.5-coder",
        "LLM_THINKING": "Provider_Default",
        "LLM_REASONING_EFFORT": "high",
        "LLM_TEMPERATURE": "0.7",
        "LLM_MAX_OUTPUT_TOKENS": "1024",
        "LLM_TIMEOUT_SECONDS": "30.5",
        "LLM_MAX_RETRIES": "2",
    })
    assert settings == LLMSettings(
        base_url="http://localhost:11434/v1", model="qwen2.5-coder", thinking="provider_default",
        reasoning_effort="high", temperature=0.7, max_output_tokens=1024, timeout_seconds=30.5,
        max_retries=2)


@pytest.mark.parametrize("raw", ["none", "None", "NONE"])
def test_temperature_none_means_omitted(raw):
    assert load_settings({"LLM_TEMPERATURE": raw}).temperature is None


def test_empty_and_whitespace_values_count_as_unset():
    settings = load_settings({"LLM_MODEL": "", "LLM_TEMPERATURE": "  ", "LLM_MAX_RETRIES": ""})
    assert settings == LLMSettings()


def test_dotenv_fills_unset_names_but_never_overrides_real_variables(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("LLM_MODEL=from-file\nLLM_MAX_OUTPUT_TOKENS=99\nLLM_TIMEOUT_SECONDS=\n",
                      encoding="utf-8")
    settings = load_settings({"LLM_MODEL": "from-env"}, dotenv=dotenv)
    assert settings.model == "from-env"
    assert settings.max_output_tokens == 99
    assert settings.timeout_seconds == LLMSettings().timeout_seconds


def test_empty_real_variable_falls_back_to_dotenv(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("LLM_MODEL=from-file\n", encoding="utf-8")
    assert load_settings({"LLM_MODEL": ""}, dotenv=dotenv).model == "from-file"


def test_missing_dotenv_file_is_ignored(tmp_path):
    assert load_settings({}, dotenv=tmp_path / "absent.env") == LLMSettings()


def test_load_settings_never_mutates_the_process_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_MODEL", raising=False)
    dotenv = tmp_path / ".env"
    dotenv.write_text("LLM_MODEL=from-file\n", encoding="utf-8")
    load_settings({}, dotenv=dotenv)
    assert "LLM_MODEL" not in os.environ


@pytest.mark.parametrize(("name", "value"), [
    ("LLM_BASE_URL", "ftp-secret-value"),
    ("LLM_BASE_URL", "https://"),
    ("LLM_THINKING", "maybe-secret-value"),
    ("LLM_TEMPERATURE", "warm-secret-value"),
    ("LLM_TEMPERATURE", "nan"),
    ("LLM_TEMPERATURE", "-1"),
    ("LLM_MAX_OUTPUT_TOKENS", "many-secret-value"),
    ("LLM_MAX_OUTPUT_TOKENS", "0"),
    ("LLM_MAX_OUTPUT_TOKENS", "1.5"),
    ("LLM_TIMEOUT_SECONDS", "inf"),
    ("LLM_TIMEOUT_SECONDS", "0"),
    ("LLM_MAX_RETRIES", "-1"),
    ("LLM_MAX_RETRIES", "few-secret-value"),
])
def test_invalid_values_name_the_variable_but_not_the_value(name, value):
    with pytest.raises(ProviderConfigError) as caught:
        load_settings({name: value})
    assert name in str(caught.value)
    assert value not in str(caught.value)
    assert caught.value.__cause__ is None


def test_invalid_dotenv_value_names_the_variable(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("LLM_MAX_RETRIES=lots\n", encoding="utf-8")
    with pytest.raises(ProviderConfigError, match="LLM_MAX_RETRIES"):
        load_settings({}, dotenv=dotenv)


def test_resolve_api_key_prefers_env_then_dotenv(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("LLM_API_KEY=file-key\n", encoding="utf-8")
    settings = LLMSettings()
    assert resolve_api_key(settings, {"LLM_API_KEY": "env-key"}, dotenv) == "env-key"
    assert resolve_api_key(settings, {}, dotenv) == "file-key"
    assert resolve_api_key(settings, {"LLM_API_KEY": ""}, dotenv) == "file-key"


def test_resolve_api_key_uses_the_configured_variable_name():
    settings = LLMSettings(api_key_env="OTHER_KEY")
    assert resolve_api_key(settings, {"OTHER_KEY": "k", "LLM_API_KEY": "wrong"}) == "k"


def test_missing_key_names_the_variable():
    with pytest.raises(ProviderConfigError, match="DAFNY_AGENTS_TEST_UNSET_KEY"):
        resolve_api_key(LLMSettings(api_key_env="DAFNY_AGENTS_TEST_UNSET_KEY"), {})


def test_missing_key_raises_at_provider_construction(monkeypatch):
    monkeypatch.delenv("DAFNY_AGENTS_TEST_UNSET_KEY", raising=False)
    settings = LLMSettings(api_key_env="DAFNY_AGENTS_TEST_UNSET_KEY")
    with pytest.raises(ProviderConfigError, match="DAFNY_AGENTS_TEST_UNSET_KEY"):
        OpenAICompatibleProvider(settings)


def test_explicit_key_builds_a_client_without_reading_the_environment(monkeypatch):
    monkeypatch.delenv("DAFNY_AGENTS_TEST_UNSET_KEY", raising=False)
    settings = LLMSettings(api_key_env="DAFNY_AGENTS_TEST_UNSET_KEY")
    provider = OpenAICompatibleProvider(settings, api_key="explicit-key")
    assert provider.settings is settings
    assert "explicit-key" not in repr(provider)


def test_check_llm_script_exits_1_without_a_key(tmp_path, monkeypatch, capsys):
    for name in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    main = runpy.run_path(str(SCRIPT))["main"]
    assert main(["--env-file", str(tmp_path / "absent.env")]) == 1
    out = capsys.readouterr().out
    assert "LLM_API_KEY" in out
    assert "Traceback" not in out
