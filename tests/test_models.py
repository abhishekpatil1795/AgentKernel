import json
import os
import unittest
from unittest.mock import patch

import httpx

from agentkernel.models import generate


class ModelAdapterTests(unittest.TestCase):
    def test_openai_usage_cost_and_bounded_request(self):
        def handler(request):
            self.assertEqual(request.url.path, "/v1/responses")
            self.assertEqual(json.loads(request.content)["store"], False)
            return httpx.Response(200, json={"model":"gpt-test","output":[{"content":[{"type":"output_text","text":"untrusted proposal"}]}],"usage":{"input_tokens":12,"output_tokens":4}})
        env={"OPENAI_API_KEY":"test-key","OPENAI_INPUT_USD_PER_MILLION":"0.15","OPENAI_OUTPUT_USD_PER_MILLION":"0.60"}
        with patch.dict(os.environ,env,clear=False):
            result,attempted=generate("refund?",["openai"],transport=httpx.MockTransport(handler))
        self.assertEqual((result.text,result.input_tokens,result.output_tokens,result.cost_microusd),("untrusted proposal",12,4,4))
        self.assertEqual(attempted,["openai"])

    def test_anthropic_failure_falls_back_and_tracks_attempts(self):
        def handler(request):
            if request.url.host == "api.anthropic.com": return httpx.Response(503)
            return httpx.Response(200,json={"model":"gpt-test","output":[{"content":[{"type":"output_text","text":"answer"}]}],"usage":{"input_tokens":2,"output_tokens":3}})
        with patch.dict(os.environ,{"ANTHROPIC_API_KEY":"test-key","OPENAI_API_KEY":"test-key"},clear=False):
            result,attempted=generate("question",["anthropic","openai"],transport=httpx.MockTransport(handler))
        self.assertEqual(attempted,["anthropic","openai"])
        self.assertEqual(result.provider,"openai")
        self.assertEqual(result.text,"answer")

    def test_current_default_cost_rates_are_applied(self):
        with patch.dict(os.environ,{"OPENAI_API_KEY":"test-key"},clear=False):
            os.environ.pop("OPENAI_INPUT_USD_PER_MILLION",None)
            os.environ.pop("OPENAI_OUTPUT_USD_PER_MILLION",None)
            result,_=generate("question",["openai"],transport=httpx.MockTransport(lambda _: httpx.Response(200,json={"output":[],"usage":{"input_tokens":2,"output_tokens":3}})))
        self.assertEqual(result.cost_microusd,2)

    def test_ollama_local_provider_tracks_tokens_at_zero_cost(self):
        def handler(request):
            self.assertEqual(request.url, httpx.URL("http://127.0.0.1:11434/api/generate"))
            data=json.loads(request.content)
            self.assertEqual(data["model"],"qwen3:4b-instruct")
            self.assertFalse(data["stream"])
            return httpx.Response(200,json={"model":"qwen3:4b-instruct","response":"proposal","prompt_eval_count":11,"eval_count":7})
        with patch.dict(os.environ,{"OLLAMA_BASE_URL":"http://127.0.0.1:11434","OLLAMA_MODEL":"qwen3:4b-instruct"},clear=False):
            result,attempted=generate("review",["ollama"],transport=httpx.MockTransport(handler))
        self.assertEqual((result.provider,result.text,result.input_tokens,result.output_tokens,result.cost_microusd),("ollama","proposal",11,7,0))
        self.assertEqual(attempted,["ollama"])

    def test_ollama_timeout_or_failure_falls_back(self):
        transport=httpx.MockTransport(lambda request: httpx.Response(503) if request.url.path=="/api/generate" else httpx.Response(500))
        result,attempted=generate("review",["ollama","mock-backup"],transport=transport)
        self.assertEqual(result.provider,"mock-backup")
        self.assertEqual(attempted,["ollama","mock-backup"])


if __name__ == "__main__": unittest.main()
