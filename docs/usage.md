# Model usage store

`pandagent.usage.UsageStore` records call metadata and token counters in a local
SQLite database. It stores no prompts, responses, credentials, or raw errors.
Unknown usage is represented by SQL `NULL`; a known zero remains `0`. Cached
input is a subset of input, and reasoning output is a subset of output, so
adding the four counters together would double-count. Total token usage is
input plus output.

The default database is `%LOCALAPPDATA%/Pandagent/usage.sqlite3` on Windows
when `LOCALAPPDATA` is set, and `~/.local/state/pandagent/usage.sqlite3`
elsewhere. Override it with `PANDAGENT_USAGE_DB` or the CLI's `--db` option.

Summarize calls grouped by project, task, provider, model, and status:

```console
python -m pandagent.usage
python -m pandagent.usage --project panda-cli --since 2026-10-01
python -m pandagent.usage --db ./usage.sqlite3
```

The JSON counters are sums over values that were available. A `null` aggregate
means every call in that group lacked that counter; it does not mean zero.
`calls_with_usage` counts calls with at least one reported counter. The store
does not infer provider billing, token prices, context-window use, or exact plan
quota consumption from token counts.
