"""Tests for the fail-closed provider-agnostic AI adapter."""

import json
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings

from core.integrations.ai_adapter import (
    AiNotConfiguredError,
    AiProviderError,
    ai_configured,
    ai_provider,
    generate_completion,
)


def _mock_response(status_code=200, payload=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = json.dumps(payload or {}).encode("utf-8")
    resp.json.return_value = payload or {}
    return resp


class AiAdapterTests(SimpleTestCase):
    @override_settings(AI_PROVIDER="", AI_API_KEY="", AI_MODEL="")
    def test_unconfigured_fails_closed(self):
        self.assertFalse(ai_configured())
        with self.assertRaises(AiNotConfiguredError):
            generate_completion(
                system_prompt="System",
                messages=[{"role": "user", "content": "Briefing"}],
            )

    @override_settings(AI_PROVIDER="gemini", AI_API_KEY="", AI_MODEL="gemini-2.5-flash")
    def test_missing_api_key_fails_closed(self):
        self.assertFalse(ai_configured())
        with self.assertRaises(AiNotConfiguredError):
            generate_completion(
                system_prompt="System",
                messages=[{"role": "user", "content": "Briefing"}],
            )

    @override_settings(AI_PROVIDER="unknown_llm", AI_API_KEY="secret", AI_MODEL="x")
    def test_unsupported_provider_fails_closed(self):
        self.assertEqual(ai_provider(), "")
        self.assertFalse(ai_configured())
        with self.assertRaises(AiNotConfiguredError):
            generate_completion(
                system_prompt="System",
                messages=[{"role": "user", "content": "Briefing"}],
            )

    @override_settings(
        AI_PROVIDER="gemini",
        AI_API_KEY="gem-secret-key",
        AI_MODEL="gemini-2.5-flash",
    )
    @patch("core.integrations.ai_adapter.requests.post")
    def test_gemini_dispatch_sends_header_key_and_parses_usage(self, mock_post):
        mock_post.return_value = _mock_response(
            200,
            {
                "candidates": [{"content": {"parts": [{"text": "Attendance is 92% today."}]}}],
                "usageMetadata": {
                    "promptTokenCount": 40,
                    "candidatesTokenCount": 12,
                    "totalTokenCount": 52,
                },
            },
        )
        result = generate_completion(
            system_prompt="School context",
            messages=[
                {"role": "user", "content": "How is attendance?"},
                {"role": "assistant", "content": "Good."},
                {"role": "user", "content": "Give details."},
            ],
        )
        self.assertEqual(result.provider, "gemini")
        self.assertEqual(result.model, "gemini-2.5-flash")
        self.assertEqual(result.text, "Attendance is 92% today.")
        self.assertEqual(result.total_tokens, 52)
        called_url = mock_post.call_args.args[0]
        self.assertNotIn("gem-secret-key", called_url)
        self.assertEqual(mock_post.call_args.kwargs["headers"]["x-goog-api-key"], "gem-secret-key")
        contents = mock_post.call_args.kwargs["json"]["contents"]
        self.assertEqual([c["role"] for c in contents], ["user", "model", "user"])

    @override_settings(AI_PROVIDER="openai", AI_API_KEY="sk-test", AI_MODEL="gpt-4o-mini")
    @patch("core.integrations.ai_adapter.requests.post")
    def test_openai_dispatch_parses_tokens(self, mock_post):
        mock_post.return_value = _mock_response(
            200,
            {
                "choices": [{"message": {"content": "2 uncovered bell slots."}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40},
            },
        )
        result = generate_completion(
            system_prompt="School context",
            messages=[{"role": "user", "content": "Any uncovered slots?"}],
        )
        self.assertEqual(result.provider, "openai")
        self.assertEqual(result.text, "2 uncovered bell slots.")
        self.assertEqual(result.total_tokens, 40)
        self.assertEqual(
            mock_post.call_args.kwargs["headers"]["Authorization"],
            "Bearer sk-test",
        )

    @override_settings(
        AI_PROVIDER="anthropic",
        AI_API_KEY="ant-test",
        AI_MODEL="claude-3-5-haiku-latest",
    )
    @patch("core.integrations.ai_adapter.requests.post")
    def test_anthropic_dispatch_and_http_error(self, mock_post):
        mock_post.return_value = _mock_response(
            200,
            {
                "content": [{"type": "text", "text": "Dear Parents, please clear fees."}],
                "usage": {"input_tokens": 25, "output_tokens": 15},
            },
        )
        result = generate_completion(
            system_prompt="School context",
            messages=[{"role": "user", "content": "Draft notice"}],
        )
        self.assertEqual(result.provider, "anthropic")
        self.assertEqual(result.total_tokens, 40)
        self.assertEqual(mock_post.call_args.kwargs["headers"]["x-api-key"], "ant-test")

        mock_post.return_value = _mock_response(500, {"error": "upstream"})
        with self.assertRaises(AiProviderError):
            generate_completion(
                system_prompt="School context",
                messages=[{"role": "user", "content": "Draft notice"}],
            )
