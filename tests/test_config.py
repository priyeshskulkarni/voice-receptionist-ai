"""Tests for environment configuration."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.config import DEFAULT_WELCOME_GREETING, Settings, load_dotenv


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.missing_dotenv = Path(self.tmp.name) / "missing.env"

    def test_defaults_are_safe(self) -> None:
        settings = Settings.from_env(environ={}, dotenv_path=self.missing_dotenv)
        self.assertTrue(settings.validate_twilio_signature)
        self.assertEqual(settings.port, 8000)
        self.assertEqual(settings.business_timezone, "America/New_York")
        self.assertEqual(settings.welcome_greeting, DEFAULT_WELCOME_GREETING)
        self.assertEqual(settings.llm_api_key, "")
        self.assertEqual(settings.llm_max_retries, 2)
        self.assertEqual(settings.llm_timeout_seconds, 8.0)
        self.assertEqual(settings.turn_deadline_seconds, 14.0)

    def test_reads_values_from_environment(self) -> None:
        env = {
            "PORT": "9090",
            "LLM_TIMEOUT_SECONDS": "3.5",
            "LLM_MAX_TOKENS": "111",
            "TURN_DEADLINE_SECONDS": "9.5",
            "VALIDATE_TWILIO_SIGNATURE": "false",
            "PUBLIC_BASE_URL": "https://demo.ngrok.app/",
            "LLM_MODEL": "demo-model",
            "RELAY_TTS_PROVIDER": "ElevenLabs",
            "RELAY_VOICE": "voice-123",
        }
        settings = Settings.from_env(environ=env, dotenv_path=self.missing_dotenv)
        self.assertEqual(settings.port, 9090)
        self.assertEqual(settings.llm_timeout_seconds, 3.5)
        self.assertEqual(settings.llm_max_tokens, 111)
        self.assertEqual(settings.turn_deadline_seconds, 9.5)
        self.assertFalse(settings.validate_twilio_signature)
        self.assertEqual(settings.public_base_url, "https://demo.ngrok.app")
        self.assertEqual(settings.llm_model, "demo-model")
        self.assertEqual(settings.relay_tts_provider, "ElevenLabs")
        self.assertEqual(settings.relay_voice, "voice-123")

    def test_bad_numbers_fall_back_to_defaults(self) -> None:
        env = {"PORT": "not-a-number", "LLM_TIMEOUT_SECONDS": "soon", "VALIDATE_TWILIO_SIGNATURE": "maybe"}
        settings = Settings.from_env(environ=env, dotenv_path=self.missing_dotenv)
        self.assertEqual(settings.port, 8000)
        self.assertEqual(settings.llm_timeout_seconds, 8.0)
        self.assertTrue(settings.validate_twilio_signature)

    def test_dotenv_is_loaded_and_real_env_wins(self) -> None:
        dotenv = Path(self.tmp.name) / ".env"
        dotenv.write_text(
            "# comment line\n\nPORT=7000\nLLM_MODEL=dotenv-model\nWELCOME_GREETING=Hello from file\n",
            encoding="utf-8",
        )
        settings = Settings.from_env(environ={"PORT": "7100"}, dotenv_path=dotenv)
        self.assertEqual(settings.port, 7100)
        self.assertEqual(settings.llm_model, "dotenv-model")
        self.assertEqual(settings.welcome_greeting, "Hello from file")

    def test_load_dotenv_strips_quotes_and_skips_junk(self) -> None:
        dotenv = Path(self.tmp.name) / ".env"
        dotenv.write_text('GOOD="quoted value"\nSINGLE=\'one\'\nBAD LINE\n=empty-key\n', encoding="utf-8")
        values = load_dotenv(dotenv)
        self.assertEqual(values.get("GOOD"), "quoted value")
        self.assertEqual(values.get("SINGLE"), "one")
        self.assertEqual(len(values), 2)

    def test_load_dotenv_missing_file(self) -> None:
        self.assertEqual(load_dotenv(self.missing_dotenv), {})

    def test_config_issues_flag_missing_token_and_key(self) -> None:
        settings = Settings.from_env(environ={}, dotenv_path=self.missing_dotenv)
        issues = settings.config_issues()
        self.assertEqual(len(issues), 2)
        self.assertTrue(any("TWILIO_AUTH_TOKEN" in issue for issue in issues))
        self.assertTrue(any("LLM_API_KEY" in issue for issue in issues))

    def test_config_issues_empty_when_configured(self) -> None:
        env = {"TWILIO_AUTH_TOKEN": "fake-token-value", "LLM_API_KEY": "fake-llm-value"}
        settings = Settings.from_env(environ=env, dotenv_path=self.missing_dotenv)
        self.assertEqual(settings.config_issues(), [])

    def test_signature_validation_off_needs_no_token(self) -> None:
        env = {"VALIDATE_TWILIO_SIGNATURE": "false", "LLM_API_KEY": "fake-llm-value"}
        settings = Settings.from_env(environ=env, dotenv_path=self.missing_dotenv)
        self.assertEqual(settings.config_issues(), [])

    def test_invalid_port_and_timers_are_reported(self) -> None:
        settings = Settings(port=70000, turn_deadline_seconds=0, twilio_auth_token="x", llm_api_key="y")
        issues = settings.config_issues()
        self.assertTrue(any("PORT" in issue for issue in issues))
        self.assertTrue(any("positive" in issue for issue in issues))


if __name__ == "__main__":
    unittest.main()
