"""Shared text providers and per-project usage accounting (pure stdlib)."""
from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
import warnings

from pandagent.codex_text import CodexError, run_text
from pandagent.usage import UsageStore


def _local_usage(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    values = {"input_tokens": value.get("prompt_tokens"),
              "output_tokens": value.get("completion_tokens")}
    for detail_key, source, target in (
        ("prompt_tokens_details", "cached_tokens", "cached_input_tokens"),
        ("completion_tokens_details", "reasoning_tokens", "reasoning_output_tokens"),
    ):
        details = value.get(detail_key)
        if isinstance(details, dict):
            values[target] = details.get(source)
    counters = {key: count for key, count in values.items()
                if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= 2**63 - 1}
    for detail, total in (("cached_input_tokens", "input_tokens"),
                          ("reasoning_output_tokens", "output_tokens")):
        if detail in counters and total in counters and counters[detail] > counters[total]:
            del counters[detail]
    return counters or None


class TextClient:
    """A message-preserving facade for local HTTP or ChatGPT-authenticated Codex.

    Only calls made through this client are included in the usage database.
    No automatic retry or provider fallback: callers own their retry policy.
    """

    def __init__(self, *, provider: str = "local", project: str = "pandagent",
                 model: str | None = None, base_url: str = "http://localhost:8081",
                 timeout: float = 240, executable: str | None = None,
                 usage_store: UsageStore | None = None):
        if provider not in {"local", "codex"}:
            raise ValueError("Text provider must be local or codex")
        if model is None:
            model = "gpt-6-luna" if provider == "codex" else "qwen3:4b"
        if not isinstance(timeout, (float, int)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Text timeout must be positive and finite")
        for name, value in (("project", project), ("model", model)):
            if not isinstance(value, str) or not value.strip() or len(value) > 200:
                raise ValueError(f"Invalid text {name}")
        self.provider, self.project, self.model = provider, project, model
        self.base_url, self.timeout, self.executable = base_url.rstrip("/"), timeout, executable
        self.usage_store = usage_store if usage_store is not None else UsageStore()

    def chat(self, messages: list[dict], *, task: str = "text", temperature: float = 0.5,
             max_tokens: int = 4096, output_schema: dict | None = None) -> dict:
        if not messages or any(not isinstance(m, dict) or m.get("role") not in {
            "system", "user", "assistant"
        } or not isinstance(m.get("content"), str) for m in messages):
            raise ValueError("Expected text messages with system/user/assistant roles")
        if not isinstance(task, str) or not task.strip() or len(task) > 200:
            raise ValueError("Invalid text task")
        start = time.monotonic()
        usage = None
        status = "error"
        recorded = False
        try:
            if self.provider == "codex":
                # CLI exec accepts a single user prompt. Put system constraints in
                # developer instructions, and preserve retry turns in the transcript.
                instructions = ("Generate text only, following the supplied instructions. "
                                "Return only the requested final text. Do not use tools.\n" +
                                "\n\n".join(m["content"] for m in messages if m["role"] == "system"))
                transcript = [m for m in messages if m["role"] != "system"]
                prompt = "Continue this conversation, answering its last user turn:\n" + json.dumps(transcript, ensure_ascii=False)
                result = run_text(prompt, model=self.model, timeout=self.timeout,
                                  executable=self.executable, output_schema=output_schema,
                                  instructions=instructions)
                output, usage = result["output"], result["usage"]
            else:
                if output_schema is not None:
                    raise ValueError("output_schema is supported by the Codex text provider only")
                payload = {"model": self.model, "messages": messages, "temperature": temperature,
                           "max_tokens": max_tokens, "stream": False}
                request = urllib.request.Request(f"{self.base_url}/v1/chat/completions",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    data = json.loads(response.read().decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("Expected a response object")
                usage = _local_usage(data.get("usage"))
                output = data.get("choices", [{}])[0].get("message", {}).get("content") or ""
            if not isinstance(output, str) or not output.strip():
                raise RuntimeError("Text provider returned an empty response")
            status = "completed"
        except CodexError as exc:
            usage, status = exc.usage, exc.status
            raise
        except (TimeoutError, urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError):
            raise RuntimeError("Text provider failed; check model, connectivity and configuration.") from None
        finally:
            try:
                self.usage_store.record(project=self.project, task=task, provider=self.provider,
                    model=self.model, status=status, usage=usage,
                    elapsed_ms=max(0, int((time.monotonic() - start) * 1000)))
                recorded = True
            except Exception:
                # Do not repeat a successful generation just because telemetry failed.
                warnings.warn("Pandagent could not record usage for this call.", RuntimeWarning, stacklevel=2)
        return {"output": output.strip(), "model": self.model, "provider": self.provider,
                "usage": usage, "usage_recorded": recorded}
