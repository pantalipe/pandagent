# Shared text generation

`pandagent.text.TextClient` is the common message-based interface for Rotman and
the daily briefing. Existing `PandaClient` consumers keep their existing behavior;
they enter this accounting scope when explicitly migrated to `TextClient`.

```python
from pandagent.text import TextClient

client = TextClient(provider="codex", project="rotman", model="gpt-6-luna")
result = client.chat([
    {"role": "system", "content": "Write in Brazilian Portuguese."},
    {"role": "user", "content": "Write a short opening about Bitcoin."},
], task="script")
print(result["output"])
```

`provider="local"` uses the existing OpenAI-compatible chat endpoint (default
`http://localhost:8081`). Pass `model` and `base_url` explicitly when needed.
The default Codex model is `gpt-6-luna`; local default is `qwen3:4b`.
Both providers return `output`, `model`, `provider`, `usage`, and `usage_recorded`.
Failures raise `RuntimeError`; there are no automatic retries or provider switches.
Callers retain their existing validation and retry policies. Every attempt is counted.

The Codex adapter runs `codex exec --json` with the existing ChatGPT login,
an ephemeral session, a read-only sandbox, and a dedicated temporary directory.
API key environment overrides are removed; API-authenticated logins are rejected.
Set `PANDAGENT_CODEX_EXECUTABLE` for a specific executable, or pass `executable`.
System messages become developer instructions; previous user and assistant turns
are retained as a transcript for validation retries. `output_schema` is supported
for Codex and is passed to the CLI's structured-output option.

The adapter uses concise text-only base instructions and disables shell, apps,
plugins, image generation, memory and bundled skill instructions for this path.
This reduces agent context, but does not eliminate Codex's own context overhead.
Do not estimate consumption from prompt length alone. A tiny integration probe
on 2026-10-25 reported 6,633 input tokens and 15 output tokens after this reduction;
this is one observation, not a per-call cost guarantee.

`temperature` and `max_tokens` apply to the local HTTP provider. The Codex CLI
does not expose equivalent controls in this adapter: neither parameter is a hard
limit for Codex output. `timeout` bounds execution time, not token consumption.

The daily briefing uses this same adapter with task `daily_briefing`. Its prompt,
focus, schedule and delivery journal remain unchanged. No Telegram message is sent
by `TextClient` itself.

See [usage accounting](usage.md) for token statistics. Counts are provider-reported
tokens, not currency charges or exact consumption of the ChatGPT plan's quotas.
The text adapter deliberately does not implement image generation.
