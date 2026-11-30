"""Text-only, non-interactive Codex adapter using the existing ChatGPT login."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


class CodexError(RuntimeError):
    def __init__(self, message: str, *, usage: dict | None = None, status: str = "error"):
        super().__init__(message)
        self.usage = usage
        self.status = status


def find_codex() -> str:
    executable = os.environ.get("PANDAGENT_CODEX_EXECUTABLE") or shutil.which("codex")
    if executable:
        return executable
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    candidates = list((base / "OpenAI" / "Codex" / "bin").glob("*/codex.exe"))
    if candidates:
        return str(max(candidates, key=lambda p: p.stat().st_mtime))
    raise CodexError("Codex CLI não encontrado; configure PANDAGENT_CODEX_EXECUTABLE.")


def parse_events(raw: bytes) -> tuple[dict | None, bool, bool]:
    """Retain counters only; never store the event stream or model text."""
    totals: dict[str, int] = {}
    completed = failed = False
    for line in raw.decode("utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind in {"turn.failed", "error"}:
            failed = True
        if kind != "turn.completed":
            continue
        completed = True
        usage = event.get("usage")
        if not isinstance(usage, dict):
            continue
        for key in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens"):
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2**63 - 1:
                totals[key] = totals.get(key, 0) + value
    return totals or None, completed, failed


def _terminate(process: subprocess.Popen, flags: int) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           capture_output=True, timeout=15, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)


def run_text(prompt: str, *, model: str, timeout: float = 240,
             executable: str | None = None, output_schema: dict | None = None,
             instructions: str = "") -> dict:
    executable = executable or find_codex()
    env = {k: v for k, v in os.environ.items() if k not in {
        "OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "OPENAI_ORG_ID", "CODEX_ACCESS_TOKEN",
    }}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        auth = subprocess.run([executable, "login", "status"], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=20,
                              env=env, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CodexError("Não foi possível verificar o login do Codex.") from None
    if auth.returncode or "chatgpt" not in (auth.stdout + auth.stderr).lower():
        raise CodexError("Codex exige login ChatGPT: execute codex login.")

    with tempfile.TemporaryDirectory(prefix="pandagent-text-") as folder:
        output = Path(folder) / "response.txt"
        base_instructions = Path(folder) / "text-instructions.md"
        base_instructions.write_text(
            "You generate text for an automated pipeline. Follow the developer instructions "
            "and answer the user's requested task. Return the requested output directly. "
            "Do not use tools, inspect files, or perform external actions.", encoding="utf-8")
        cmd = [executable, "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
               "--skip-git-repo-check", "--sandbox", "read-only", "--color", "never", "--json",
               "-c", 'model_provider="openai"', "-c", 'forced_login_method="chatgpt"',
               "-c", "project_doc_max_bytes=0", "-c", "features.shell_tool=false",
               "-c", "features.multi_agent=false", "-c", "features.image_generation=false",
               "-c", "features.apps=false", "-c", "features.plugins=false",
               "-c", "features.memories=false", "-c", "skills.include_instructions=false",
               "-c", "skills.bundled.enabled=false", "-c", 'web_search="disabled"',
               "-c", "model_instructions_file=" + json.dumps(str(base_instructions)),
               "-c", 'model_reasoning_effort="low"', "--model", model, "-C", folder,
               "-o", str(output)]
        if instructions:
            cmd += ["-c", "developer_instructions=" + json.dumps(instructions, ensure_ascii=False)]
        if output_schema is not None:
            schema = Path(folder) / "schema.json"
            schema.write_text(json.dumps(output_schema), encoding="utf-8")
            cmd += ["--output-schema", str(schema)]
        cmd.append("-")
        try:
            process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, env=env, creationflags=flags)
        except OSError:
            raise CodexError("Não foi possível iniciar o Codex CLI.") from None
        try:
            raw, _ = process.communicate(prompt.encode("utf-8"), timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _terminate(process, flags)
            usage, _, _ = parse_events(exc.output or b"")
            raise CodexError("Timeout do Codex", usage=usage, status="timeout") from None
        usage, completed, failed = parse_events(raw)
        if process.returncode or failed or not completed or not output.exists():
            raise CodexError("Codex falhou; verifique login, franquia e conectividade.", usage=usage)
        text = output.read_text(encoding="utf-8").strip()
        if not text:
            raise CodexError("Codex retornou uma resposta vazia.", usage=usage)
        return {"output": text, "usage": usage}
