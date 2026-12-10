"""Unit tests for OpenAI-compatible LLMClient."""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from meetingos.agent.llm_client import LLMClient


class TestLLMClient:

    def test_endpoint_normalization(self):
        c1 = LLMClient(api_key="nvapi-test-key-123456", base_url="https://integrate.api.nvidia.com/v1")
        assert c1.endpoint_url == "https://integrate.api.nvidia.com/v1/chat/completions"

        c2 = LLMClient(api_key="nvapi-test-key-123456", base_url="https://integrate.api.nvidia.com/v1/chat/completions")
        assert c2.endpoint_url == "https://integrate.api.nvidia.com/v1/chat/completions"

    def test_synthesize_answer_parses_openai_response_and_tracks_usage(self):
        client = LLMClient(
            api_key="nvapi-test-key-123456",
            model="nvidia/nemotron-3.5-lightning-30b-a3b",
            base_url="https://integrate.api.nvidia.com/v1",
        )

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": '```json\n'
                        + json.dumps({
                            "answer": "Team TS3006 dropped speech recognition in TS3006d.",
                            "citations": [
                                {
                                    "meeting_id": "TS3006d",
                                    "quote": "Okay so we drop the speech. And drop it yeah?",
                                }
                            ],
                        })
                        + "\n```"
                    }
                }
            ],
            "usage": {"prompt_tokens": 500, "completion_tokens": 80},
        }

        with patch("meetingos.agent.llm_client.requests.post", return_value=mock_resp) as mock_post:
            ans = client.synthesize_answer(
                question_id="Q01",
                question_text="What feature did Team TS3006 drop?",
                team_id="TS3006",
                evidence_turns=[
                    {
                        "meeting_id": "TS3006d",
                        "turn_id": "TS3006d_A_0107",
                        "speaker_id": "A",
                        "text": "Okay so we drop the speech. And drop it yeah?",
                    }
                ],
            )

        assert ans is not None
        assert ans.question_id == "Q01"
        assert "speech recognition" in ans.answer
        assert len(ans.citations) == 1
        assert ans.citations[0].meeting_id == "TS3006d"

        # Verify OpenAI Bearer header and Nemotron thinking toggle
        call_kwargs = mock_post.call_args.kwargs
        assert call_kwargs["headers"]["Authorization"] == "Bearer nvapi-test-key-123456"
        assert call_kwargs["json"]["chat_template_kwargs"] == {"enable_thinking": False}

        usage = client.get_usage_summary()
        assert usage["requests"] == 1
        assert usage["input_tokens"] == 500
        assert usage["output_tokens"] == 80
        assert usage["estimated_cost_usd"] == 0.0

    def test_graceful_fallback_on_api_error(self):
        client = LLMClient(
            api_key="nvapi-test-key-123456",
            model="mistralai/mistral-large-4-1t-a52b",
            base_url="https://integrate.api.nvidia.com/v1",
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.text = "Internal Server Error"

        with patch("meetingos.agent.llm_client.requests.post", return_value=mock_resp):
            ans = client.synthesize_answer("Q01", "Test?", "TS3006", [])
        assert ans is None
