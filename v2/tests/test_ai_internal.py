"""사내 AI Studio 엔드포인트 호출: 요청 모양과 응답 읽기. 네트워크 없이 돈다."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from beautyscope import ai


class FakeResp:
    def __init__(self, data):
        self.data = json.dumps(data).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.data


class InternalEndpoint(unittest.TestCase):
    def conf(self, model):
        return ai.AIConfig(base_url="https://ai.example/api", model=model, api_key="k", api="internal")

    def call(self, model, reply, messages):
        sent = {}

        def fake_open(req, timeout=None, context=None):
            sent["url"] = req.full_url
            sent["body"] = json.loads(req.data)
            sent["auth"] = req.get_header("Authorization")
            return FakeResp(reply)

        with mock.patch("urllib.request.urlopen", fake_open):
            out = ai.chat(self.conf(model), messages, max_tokens=100)
        return out, sent

    def test_gpt_responses(self):
        msgs = [{"role": "system", "content": "sys"},
                {"role": "user", "content": [{"type": "text", "text": "hi"},
                                             {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAA"}}]}]
        reply = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "1~2개"}]}]}
        out, sent = self.call("gpt-6.1-sol", reply, msgs)
        self.assertEqual(out, "1-2개")
        self.assertTrue(sent["url"].endswith("/openai/responses"))
        self.assertEqual(sent["auth"], "Bearer k")
        b = sent["body"]
        self.assertEqual(b["instructions"], "sys")
        self.assertEqual(b["reasoning"], {"effort": "low"})
        self.assertEqual(b["max_output_tokens"], 100)
        self.assertEqual(b["input"][0]["content"][1], {"type": "input_image", "image_url": "data:image/jpeg;base64,AAA"})

    def test_terra_uses_azure_deployment_chat(self):
        msgs = [{"role": "system", "content": "sys"},
                {"role": "user", "content": [{"type": "text", "text": "hi"},
                                             {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAA"}}]}]
        out, sent = self.call("gpt-6.1-terra", {"choices": [{"message": {"content": "요약"}}]}, msgs)
        self.assertEqual(out, "요약")
        self.assertIn("/openai/deployments/gpt-6.1-terra/chat/completions?api-version=", sent["url"])
        self.assertEqual(sent["body"]["messages"], msgs)
        self.assertEqual(sent["body"]["max_completion_tokens"], 100)
        self.assertEqual(sent["body"]["reasoning_effort"], "low")
        self.assertNotIn("temperature", sent["body"])

    def test_gemini(self):
        msgs = [{"role": "user", "content": [{"type": "text", "text": "hi"},
                                             {"type": "image_url", "image_url": {"url": "data:image/png;base64,BBB"}}]}]
        reply = {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}
        out, sent = self.call("gemini-3.8-flash", reply, msgs)
        self.assertEqual(out, "ok")
        self.assertTrue(sent["url"].endswith("/v1beta/models/gemini-3.8-flash:generateContent"))
        self.assertEqual(sent["body"]["contents"][0]["parts"][1], {"inlineData": {"mimeType": "image/png", "data": "BBB"}})

    def test_unknown_family(self):
        with self.assertRaises(ai.AIError):
            ai.chat(self.conf("qwen"), [{"role": "user", "content": "x"}])

    def test_env_file_reads_only_named_keys(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_text("OTHER=secret\nexport AI_URL='https://ai.example/api/'\nAI_KEY=\"k\"\nAI_SSL=false\n", encoding="utf-8")
            with mock.patch.dict("os.environ", {}, clear=True):
                conf = ai.ai_config({"ai": {"api": "internal", "model": "gpt-x", "env_file": str(p),
                                            "base_url_env": "AI_URL", "api_key_env": "AI_KEY",
                                            "verify_ssl_env": "AI_SSL"}})
        self.assertEqual(conf.base_url, "https://ai.example/api")
        self.assertEqual(conf.api_key, "k")
        self.assertFalse(conf.verify_ssl)
        self.assertTrue(conf.ready)
        self.assertEqual(ai.read_env_file(str(p), {"AI_KEY"}), {})  # 지운 뒤라 빈 값


if __name__ == "__main__":
    unittest.main()
