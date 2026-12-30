"""HTTP and webhook tests: dashboard page, health, TwiML, Twilio signature validation."""

from __future__ import annotations

import tempfile
import unittest

from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from app.config import Settings
from app.main import build_twiml, create_app
from tests.helpers import ScriptedLLM, make_settings

FORM = {
    "CallSid": "CA-demo-webhook-1",
    "From": "+15550101",
    "To": "+15550199",
    "CallStatus": "ringing",
}


class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def client_for(self, **overrides):
        settings = make_settings(self.tmp.name, **overrides)
        app = create_app(settings, llm=ScriptedLLM([]))
        return TestClient(app)

    def test_dashboard_page(self) -> None:
        with self.client_for() as client:
            response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/html"))
        self.assertIn("Live Call Dashboard", response.text)
        self.assertIn("/ws/dashboard", response.text)
        self.assertIn("book_appointment", response.text)

    def test_healthz(self) -> None:
        with self.client_for() as client:
            response = client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_initial_state_is_empty(self) -> None:
        with self.client_for() as client:
            response = client.get("/api/state")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["type"], "snapshot")
        self.assertEqual(body["calls"], [])
        self.assertEqual(body["appointments"], [])

    def test_twiml_webhook_without_signature_validation(self) -> None:
        greeting = 'Hi & welcome to "Northstar"'
        with self.client_for(public_base_url="https://demo.ngrok.app", welcome_greeting=greeting) as client:
            response = client.post("/twilio/voice", data=FORM)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("application/xml"))
        body = response.text
        self.assertIn("<ConversationRelay", body)
        self.assertIn('url="wss://demo.ngrok.app/ws/relay"', body)
        self.assertIn('welcomeGreeting="Hi &amp; welcome to &quot;Northstar&quot;"', body)
        self.assertIn('interruptible="any"', body)
        self.assertIn('language="en-US"', body)
        self.assertIn('speechTimeout="auto"', body)
        self.assertNotIn("ttsProvider=", body)

    def test_twiml_uses_request_host_when_public_url_is_empty(self) -> None:
        with self.client_for() as client:
            response = client.post("/twilio/voice", data=FORM)
        self.assertEqual(response.status_code, 200)
        self.assertIn('url="ws://testserver/ws/relay"', response.text)

    def test_build_twiml_includes_optional_provider_overrides(self) -> None:
        settings = Settings(relay_tts_provider="ElevenLabs", relay_voice="voice-abc", public_base_url="")
        xml = build_twiml(settings, "wss://example.test/ws/relay")
        self.assertIn('ttsProvider="ElevenLabs"', xml)
        self.assertIn('voice="voice-abc"', xml)
        self.assertTrue(xml.startswith('<?xml version="1.0" encoding="UTF-8"?>'))

    def test_signature_validation_without_token_returns_503(self) -> None:
        with self.client_for(validate_twilio_signature=True, twilio_auth_token="") as client:
            response = client.post("/twilio/voice", data=FORM)
        self.assertEqual(response.status_code, 503)
        self.assertIn("TWILIO_AUTH_TOKEN", response.json()["detail"])

    def test_signature_validation_accepts_valid_signature(self) -> None:
        token = "fake-auth-token"
        validator = RequestValidator(token)
        signature = validator.compute_signature("https://demo.ngrok.app/twilio/voice", FORM)
        with self.client_for(
            validate_twilio_signature=True,
            twilio_auth_token=token,
            public_base_url="https://demo.ngrok.app",
        ) as client:
            response = client.post("/twilio/voice", data=FORM, headers={"X-Twilio-Signature": signature})
        self.assertEqual(response.status_code, 200)
        self.assertIn("<ConversationRelay", response.text)

    def test_signature_validation_rejects_bad_or_missing_signature(self) -> None:
        token = "fake-auth-token"
        validator = RequestValidator(token)
        wrong_signature = validator.compute_signature("https://demo.ngrok.app/other-path", FORM)
        with self.client_for(
            validate_twilio_signature=True,
            twilio_auth_token=token,
            public_base_url="https://demo.ngrok.app",
        ) as client:
            missing = client.post("/twilio/voice", data=FORM)
            wrong = client.post("/twilio/voice", data=FORM, headers={"X-Twilio-Signature": wrong_signature})
            tampered = client.post(
                "/twilio/voice",
                data={**FORM, "From": "+15550100"},
                headers={"X-Twilio-Signature": validator.compute_signature("https://demo.ngrok.app/twilio/voice", FORM)},
            )
        self.assertEqual(missing.status_code, 403)
        self.assertEqual(wrong.status_code, 403)
        self.assertEqual(tampered.status_code, 403)
        self.assertEqual(missing.json()["detail"], "Invalid Twilio signature.")

    def test_signature_validation_uses_request_url_without_public_base(self) -> None:
        token = "fake-auth-token"
        url = "http://testserver/twilio/voice"
        signature = RequestValidator(token).compute_signature(url, FORM)
        with self.client_for(validate_twilio_signature=True, twilio_auth_token=token) as client:
            response = client.post("/twilio/voice", data=FORM, headers={"X-Twilio-Signature": signature})
        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
