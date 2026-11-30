import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pandagent import codex_text
from pandagent.text import TextClient
from pandagent.usage import UsageStore


class TextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = UsageStore(Path(self.temp.name) / "usage.sqlite3")
        self.messages = [{"role": "system", "content": "Only JSON"},
                         {"role": "user", "content": "secret prompt"},
                         {"role": "assistant", "content": "previous answer"},
                         {"role": "user", "content": "Repair it"}]

    def tearDown(self):
        self.temp.cleanup()

    def test_codex_records_usage_and_preserves_conversation(self):
        usage = {"input_tokens": 100, "cached_input_tokens": 70, "output_tokens": 12}
        client = TextClient(provider="codex", project="rotman", model="gpt-6-luna", usage_store=self.store)
        with mock.patch("pandagent.text.run_text", return_value={"output": "{}", "usage": usage}) as run:
            result = client.chat(self.messages, task="script", output_schema={"type": "object"})
        self.assertEqual(result["usage"], usage)
        self.assertTrue(result["usage_recorded"])
        self.assertEqual(json.loads(run.call_args.args[0].split("\n", 1)[1]), self.messages[1:])
        self.assertIn("Only JSON", run.call_args.kwargs["instructions"])
        row = self.store.summary(project="rotman")[0]
        self.assertEqual((row["calls"], row["input_tokens"], row["output_tokens"]), (1, 100, 12))
        self.assertEqual(row["task"], "script")
        self.assertNotIn(b"secret prompt", self.store.path.read_bytes())

    def test_local_http_usage_and_unknown_usage(self):
        client = TextClient(project="rotman", model="local-model", usage_store=self.store)
        response = mock.MagicMock()
        response.__enter__.return_value = response
        data = {"choices": [{"message": {"content": " local answer "}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 7,
                          "prompt_tokens_details": {"cached_tokens": 8}}}
        response.read.return_value = json.dumps(data).encode()
        with mock.patch("pandagent.text.urllib.request.urlopen", return_value=response) as request:
            result = client.chat(self.messages, task="seo")
        self.assertEqual(result["output"], "local answer")
        self.assertEqual(result["usage"]["cached_input_tokens"], 8)
        self.assertEqual(json.loads(request.call_args.args[0].data)["messages"], self.messages)
        data.pop("usage")
        response.read.return_value = json.dumps(data).encode()
        with mock.patch("pandagent.text.urllib.request.urlopen", return_value=response):
            client.chat(self.messages, task="seo")
        row = self.store.summary()[0]
        self.assertEqual((row["calls"], row["calls_with_usage"], row["input_tokens"]), (2, 1, 20))

    def test_failure_records_partial_usage_without_retry(self):
        client = TextClient(provider="codex", usage_store=self.store)
        error = codex_text.CodexError("Timeout do Codex", usage={"input_tokens": 12}, status="timeout")
        with mock.patch("pandagent.text.run_text", side_effect=error) as run:
            with self.assertRaisesRegex(RuntimeError, "Timeout"):
                client.chat(self.messages)
        self.assertEqual(run.call_count, 1)
        row = self.store.summary()[0]
        self.assertEqual(row["status"], "timeout")
        self.assertEqual(row["input_tokens"], 12)
        self.assertIsNone(row["output_tokens"])

    def test_usage_write_failure_warns_without_repeating_generation(self):
        store = mock.Mock()
        store.record.side_effect = OSError("private filesystem error")
        client = TextClient(provider="codex", usage_store=store)
        with mock.patch("pandagent.text.run_text", return_value={"output": "ok", "usage": None}) as run:
            with self.assertWarnsRegex(RuntimeWarning, "could not record usage"):
                result = client.chat(self.messages)
        self.assertEqual(result["output"], "ok")
        self.assertFalse(result["usage_recorded"])
        self.assertEqual(run.call_count, 1)

    def test_invalid_detail_counters_do_not_discard_known_usage(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps({
            "choices": [{"message": {"content": "answer"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2,
                      "prompt_tokens_details": {"cached_tokens": 30}},
        }).encode()
        client = TextClient(usage_store=self.store)
        with mock.patch("pandagent.text.urllib.request.urlopen", return_value=response):
            result = client.chat(self.messages)
        self.assertTrue(result["usage_recorded"])
        row = self.store.summary()[0]
        self.assertEqual(row["input_tokens"], 3)
        self.assertIsNone(row["cached_input_tokens"])

    def test_nontext_local_response_is_a_recorded_failure(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"choices":[{"message":{"content":["wrong shape"]}}]}'
        with mock.patch("pandagent.text.urllib.request.urlopen", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "empty response"):
                TextClient(usage_store=self.store).chat(self.messages)
        self.assertEqual(self.store.summary()[0]["status"], "error")


class CodexRunnerTests(unittest.TestCase):
    def auth(self):
        return subprocess.CompletedProcess([], 0, "Logged in using ChatGPT", "")

    def test_parser_ignores_content_and_sums_turns_without_double_counting(self):
        raw = b'noise\n{"type":"item.completed","item":{"text":"secret"}}\n'
        raw += b'{"type":"turn.completed","usage":{"input_tokens":10,"cached_input_tokens":6,"output_tokens":3}}\n'
        raw += b'{"type":"turn.completed","usage":{"input_tokens":4,"output_tokens":2}}\n'
        usage, complete, failed = codex_text.parse_events(raw)
        self.assertEqual(usage, {"input_tokens": 14, "cached_input_tokens": 6, "output_tokens": 5})
        self.assertTrue(complete)
        self.assertFalse(failed)
        self.assertEqual(codex_text.parse_events(b'{"type":"turn.completed"}')[0], None)

    def test_runner_retains_schema_and_rejects_success_exit_without_completed_turn(self):
        process = mock.Mock(returncode=0)
        def popen(cmd, **kwargs):
            Path(cmd[cmd.index("-o") + 1]).write_text('{"ok":true}', encoding="utf-8")
            schema = json.loads(Path(cmd[cmd.index("--output-schema") + 1]).read_text())
            self.assertEqual(schema, {"type": "object"})
            self.assertIn("--json", cmd)
            self.assertIn("features.image_generation=false", cmd)
            for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"):
                self.assertNotIn(key, kwargs["env"])
            return process
        with mock.patch.object(codex_text.subprocess, "run", return_value=self.auth()), \
             mock.patch.object(codex_text.subprocess, "Popen", side_effect=popen):
            process.communicate.return_value = (b'{"type":"turn.completed","usage":{"input_tokens":4,"output_tokens":2}}', None)
            result = codex_text.run_text("prompt", executable="codex", model="gpt-6-luna", output_schema={"type": "object"})
            self.assertEqual(result["usage"]["input_tokens"], 4)
            process.communicate.return_value = (b'{"type":"turn.failed"}', None)
            with self.assertRaises(codex_text.CodexError):
                codex_text.run_text("prompt", executable="codex", model="gpt-6-luna", output_schema={"type": "object"})

    def test_api_login_is_rejected_before_generation(self):
        auth = subprocess.CompletedProcess([], 0, "Logged in using API key", "")
        with mock.patch.object(codex_text.subprocess, "run", return_value=auth), \
             mock.patch.object(codex_text.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(codex_text.CodexError, "login ChatGPT"):
                codex_text.run_text("prompt", executable="codex", model="gpt-6-luna")
        popen.assert_not_called()

    def test_timeout_kills_process_even_when_taskkill_times_out(self):
        process = mock.Mock(pid=123, returncode=None)
        process.communicate.side_effect = subprocess.TimeoutExpired("codex", 1)
        process.poll.return_value = None
        with mock.patch.object(codex_text.os, "name", "nt"), \
             mock.patch.object(codex_text.subprocess, "Popen", return_value=process), \
             mock.patch.object(codex_text.subprocess, "run", side_effect=[self.auth(), subprocess.TimeoutExpired("taskkill", 15)]):
            with self.assertRaisesRegex(codex_text.CodexError, "Timeout"):
                codex_text.run_text("prompt", executable="codex", model="gpt-6-luna", timeout=1)
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=10)


if __name__ == "__main__":
    unittest.main()
