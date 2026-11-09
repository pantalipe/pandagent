import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock


MODULE_PATH = Path(__file__).resolve().parents[1] / "pandagent" / "daily_briefing.py"
SPEC = importlib.util.spec_from_file_location("daily_briefing_under_test", MODULE_PATH)
briefing = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(briefing)


class DailyBriefingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / "state"
        self.registry = self.root / "projects.json"
        self.registry.write_text(json.dumps({"projects": {"panda-cli": {"path": str(self.root)}}}), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def args(self, **overrides):
        values = {
            "scheduled": False,
            "state_dir": str(self.state),
            "registry": str(self.registry),
            "collect_only": False,
            "preview": False,
            "codex": "codex",
            "timeout": 240,
            "model": "gpt-6-luna",
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def save_record(self, day, delivery, report="previous prepared report"):
        folder = self.state / "history"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{day}.json"
        briefing.atomic_json(path, {"date": day, "delivery": delivery, "report": report, "projects": []})
        return path

    @staticmethod
    def sender(send_result=True):
        return SimpleNamespace(_credentials=mock.Mock(return_value=("token", "chat")),
                               send=mock.Mock(return_value=send_result))

    def test_clean_redacts_common_secret_forms_and_personal_paths(self):
        value = "API_KEY=shh\nAuthorization: Bearer opaque\n" \
                "token: my-secret\nuser@example.com https://example.test/private " \
                "C:\\Users\\alice\\repo"
        cleaned = briefing.clean(value)
        self.assertNotIn("shh", cleaned)
        self.assertNotIn("opaque", cleaned)
        self.assertNotIn("my-secret", cleaned)
        self.assertNotIn("user@example.com", cleaned)
        self.assertNotIn("example.test", cleaned)
        self.assertNotIn("C:\\Users", cleaned)
        self.assertIn("[REMOVIDO]", cleaned)
        self.assertIn("[LINK/CONTATO]", cleaned)
        self.assertIn("[CAMINHO]", cleaned)

    def test_prompt_is_bounded_and_includes_previous_baseline(self):
        projects = [{
            "name": f"project-{i}", "objective": "A" * 500, "priority": "high",
            "head": "abc123", "changed_files": 1, "commits": ["new work"],
            "plan": {"items": ["TODO next"], "done": 2},
            "tasks": [], "progress": {"new_head": True},
        } for i in range(100)]
        previous = {"date": "2026-10-15", "report": "Yesterday's comparison baseline"}
        prompt = briefing.build_prompt(projects, previous, "2026-10-16")
        payload = json.loads(prompt[len(briefing.INSTRUCTIONS):])
        self.assertLessEqual(len(prompt), 24000)
        self.assertEqual(payload["previous_date"], "2026-10-15")
        self.assertEqual(payload["previous_report"], "Yesterday's comparison baseline")
        self.assertEqual(payload["total_projects"], 100)
        self.assertTrue(payload["omitted"])

    def test_render_accepts_no_action_and_rejects_multiple_actions(self):
        data = {"progresso": [], "bloqueios": [], "tarefas": [],
                "acompanhamento": "Sem informação nova sobre a recomendação anterior."}
        text = briefing.render(data, "2026-10-18")
        self.assertIn("Sem mudança relevante", text)
        self.assertNotIn("Próxima ação", text)
        action = {"projeto": "fixture", "tarefa": "Concluir integração", "motivo": "Continuidade"}
        self.assertIn("Próxima ação", briefing.render(dict(data, tarefas=[action]), "2026-10-18"))
        with self.assertRaises(ValueError):
            briefing.render(dict(data, tarefas=[action, action]), "2026-10-18")
        with self.assertRaises(ValueError):
            briefing.render(dict(data, acompanhamento=""), "2026-10-18")
        with self.assertRaises(ValueError):
            briefing.render(dict(data, progresso=["item"] * 4), "2026-10-18")

    def test_focus_followup_and_weekly_baseline_survive_prompt_budget(self):
        action = {"projeto": "focus", "tarefa": "Concluir integração", "motivo": "Continuidade"}
        previous = {"date": "2026-10-18", "report": "Ontem", "report_data": {"tarefas": [action]}}
        projects = [{"name": "busy", "progress": {"new_head": True}}, {"name": "focus"}]
        prompt = briefing.build_prompt(projects, previous, "2026-10-19",
            focus={"project": "focus", "objective": "Concluir integração"}, recent=[previous],
            weekly=True, weekly_baseline={"date": "2026-10-12", "projects": projects})
        payload = json.loads(prompt[len(briefing.INSTRUCTIONS):])
        self.assertEqual(payload["projects"][0]["name"], "focus")
        self.assertEqual(payload["previous_recommendation"], [action])
        self.assertEqual(payload["recent_reports"][0]["recommendation"], [action])
        self.assertTrue(payload["weekly"])
        self.assertEqual(payload["weekly_baseline"]["date"], "2026-10-12")
        self.assertEqual(briefing.report_schema()["properties"]["tarefas"]["maxItems"], 1)

    def test_preview_after_sent_generates_fresh_report_without_sending_or_overwriting_history(self):
        path = self.save_record("2026-10-19", "sent", "Original report")
        original = path.read_bytes()
        self.state.joinpath("focus.json").write_text(json.dumps({"project": "panda-cli"}), encoding="utf-8")
        data = {"progresso": [], "bloqueios": [], "tarefas": [], "acompanhamento": "Sem informação."}
        with mock.patch.object(briefing, "collect", return_value=[]), \
             mock.patch.object(briefing, "codex_report", return_value=data), \
             mock.patch.object(briefing, "build_prompt", wraps=briefing.build_prompt) as prompt, \
             mock.patch.object(briefing, "telegram_sender") as sender:
            self.assertEqual(briefing.execute(self.args(preview=True), datetime(2026, 10, 19, 8)), 0)
        sender.assert_not_called()
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(prompt.call_args.kwargs["weekly"])
        self.assertEqual(prompt.call_args.kwargs["focus"], {"project": "panda-cli"})
        preview = briefing.read_json(self.state / "preview.json")
        self.assertIn("Revisão semanal", preview["report"])
        self.assertEqual(preview["report_data"], data)

    def test_large_weekly_baseline_is_bounded(self):
        projects = [{"name": f"p-{i}", "priority": "high" * 100} for i in range(300)]
        prompt = briefing.build_prompt(projects, {}, "2026-10-19", weekly=True,
                                       weekly_baseline={"date": "2026-10-12", "projects": projects})
        self.assertLessEqual(len(prompt), briefing.MAX_INPUT)
        payload = json.loads(prompt[len(briefing.INSTRUCTIONS):])
        self.assertGreater(payload["weekly_baseline"]["omitted_count"], 0)

    def test_unknown_focus_is_rejected_before_model_or_send(self):
        self.state.mkdir()
        self.state.joinpath("focus.json").write_text('{"project": "missing"}', encoding="utf-8")
        with mock.patch.object(briefing, "codex_report") as model, \
             mock.patch.object(briefing, "telegram_sender") as sender:
            with self.assertRaisesRegex(ValueError, "não consta no registro"):
                briefing.execute(self.args(preview=True), datetime(2026, 10, 18, 8))
        model.assert_not_called()
        sender.assert_not_called()

    def test_os_lock_blocks_overlap_and_releases_after_context(self):
        self.state.mkdir()
        with briefing.run_lock(self.state):
            with self.assertRaisesRegex(RuntimeError, "Outra execução"):
                with briefing.run_lock(self.state):
                    pass
        with briefing.run_lock(self.state):
            pass

    def test_scheduled_run_before_six_skips_collection_and_delivery(self):
        with mock.patch.object(briefing, "collect") as collect, \
             mock.patch.object(briefing, "telegram_sender") as sender:
            result = briefing.execute(self.args(scheduled=True), datetime(2026, 10, 16, 5, 59))
        self.assertEqual(result, 0)
        collect.assert_not_called()
        sender.assert_not_called()

    def test_same_day_sent_record_skips_collection_model_and_send(self):
        self.save_record("2026-10-16", "sent")
        with mock.patch.object(briefing, "collect") as collect, \
             mock.patch.object(briefing, "codex_report") as model, \
             mock.patch.object(briefing, "telegram_sender") as sender:
            result = briefing.execute(self.args(), datetime(2026, 10, 16, 8, 0))
        self.assertEqual(result, 0)
        collect.assert_not_called()
        model.assert_not_called()
        sender.assert_not_called()

    def test_sending_and_unknown_records_never_attempt_duplicate_delivery(self):
        for delivery in ("sending", "unknown"):
            with self.subTest(delivery=delivery):
                self.save_record("2026-10-16", delivery)
                with mock.patch.object(briefing, "collect") as collect, \
                     mock.patch.object(briefing, "codex_report") as model, \
                     mock.patch.object(briefing, "telegram_sender") as sender:
                    result = briefing.execute(self.args(), datetime(2026, 10, 16, 8, 0))
                self.assertEqual(result, 2)
                collect.assert_not_called()
                model.assert_not_called()
                sender.assert_not_called()

    def test_prepared_report_reuses_model_output_on_delivery_retry(self):
        path = self.save_record("2026-10-16", "prepared", "Already prepared report")
        sender = self.sender()
        with mock.patch.object(briefing, "collect") as collect, \
             mock.patch.object(briefing, "codex_report") as model, \
             mock.patch.object(briefing, "build_prompt") as prompt, \
             mock.patch.object(briefing, "telegram_sender", return_value=sender):
            result = briefing.execute(self.args(), datetime(2026, 10, 16, 8, 0))
        self.assertEqual(result, 0)
        collect.assert_not_called()
        model.assert_not_called()
        prompt.assert_not_called()
        sender.send.assert_called_once_with("Already prepared report")
        self.assertEqual(briefing.read_json(path)["delivery"], "sent")

    def test_failed_send_is_journaled_unknown_and_never_retried(self):
        sender = self.sender(send_result=False)
        with mock.patch.object(briefing, "collect", return_value=[]), \
             mock.patch.object(briefing, "build_prompt", return_value="safe prompt"), \
             mock.patch.object(briefing, "codex_report", return_value={
                 "progresso": [], "bloqueios": [], "tarefas": [],
                 "acompanhamento": "Sem informação nova.",
             }) as model, \
             mock.patch.object(briefing, "telegram_sender", return_value=sender):
            result = briefing.execute(self.args(), datetime(2026, 10, 16, 8, 0))
        path = self.state / "history" / "2026-10-16.json"
        self.assertEqual(result, 2)
        self.assertEqual(briefing.read_json(path)["delivery"], "unknown")
        sender.send.assert_called_once()
        model.assert_called_once()
        with mock.patch.object(briefing, "telegram_sender") as sender_again:
            second_result = briefing.execute(self.args(), datetime(2026, 10, 16, 9, 0))
        self.assertEqual(second_result, 2)
        sender_again.assert_not_called()

    def test_collect_reads_a_temporary_git_repository_without_mutating_it(self):
        repo = self.root / "fixture-repo"
        repo.mkdir()
        subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "Briefing Test"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "briefing@example.invalid"], check=True)
        plan = repo / "planning.md"
        plan.write_text("# Plan\n- [x] Finished item\n- [ ] TODO next item\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "planning.md"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Add plan"], check=True, capture_output=True)
        registry = self.root / "gitmanager" / "projects.json"
        registry.parent.mkdir()
        registry.write_text(json.dumps({"projects": {"fixture": {"path": str(repo)}}}), encoding="utf-8")

        result = briefing.collect(registry, {}, datetime(2026, 10, 16, 8, 0))

        self.assertEqual(len(result), 1)
        project = result[0]
        self.assertNotIn("error", project)
        self.assertIn("Add plan", project["commits"][0])
        self.assertEqual(project["plan"]["done"], 1)
        self.assertTrue(any("TODO next item" in item for item in project["plan"]["items"]))
        self.assertEqual(project["changed_files"], 0)
        self.assertEqual(subprocess.run(["git", "-C", str(repo), "status", "--porcelain"],
                                        check=True, capture_output=True, text=True).stdout, "")

    def test_collect_compares_baseline_planning_todos_head_and_local_changes(self):
        repo = self.root / "baseline-repo"
        repo.mkdir()
        subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "Briefing Test"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "briefing@example.invalid"], check=True)
        plan = repo / "planning.md"
        plan.write_text("- [ ] finish feature\n- [ ] review release\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "planning.md"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Start plan"], check=True, capture_output=True)

        baseline_head = briefing.git(repo, "log", "-1", "--format=%h|%cI")
        baseline_status = briefing.git(repo, "status", "--porcelain=v1", "--untracked-files=normal")
        baseline_stats = [briefing.git(repo, "diff", "--numstat", "--no-ext-diff", "--no-textconv"),
                          briefing.git(repo, "diff", "--cached", "--numstat", "--no-ext-diff", "--no-textconv")]
        baseline_fingerprint = briefing.digest([baseline_status, baseline_stats])

        plan.write_text("- [x] finish feature\n- [ ] review release\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "planning.md"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Finish feature"], check=True, capture_output=True)
        plan.write_text("- [x] finish feature\n- [ ] review release\n- [ ] TODO document rollout\n", encoding="utf-8")

        todos_dir = self.root / "gitmanager" / "todos"
        todos_dir.mkdir(parents=True)
        registry = todos_dir.parent / "projects.json"
        registry.write_text(json.dumps({"projects": {"fixture": {"path": str(repo), "priority": "high"}}}),
                            encoding="utf-8")
        (todos_dir / "fixture.json").write_text(json.dumps({"todos": [
            {"text": "review release", "done": False},
            {"text": "finish feature", "done": True},
        ]}), encoding="utf-8")
        previous = {"projects": [{
            "name": "fixture", "head": baseline_head, "status_fingerprint": baseline_fingerprint,
            "plan": {"done": 0, "items": ["finish feature", "review release"], "completed_items": []},
            "open_count": 2, "done_count": 0, "priority": "high",
            "signature": "previous-signature", "unchanged_since": "2026-10-15",
        }]}

        project = briefing.collect(registry, previous, datetime(2026, 10, 16, 8, 0))[0]

        self.assertNotIn("error", project)
        self.assertTrue(project["progress"]["new_head"])
        self.assertTrue(project["progress"]["local_changed"])
        self.assertEqual(project["progress"]["planning_completed_delta"], 1)
        self.assertEqual(project["newly_completed_plan"], ["- [x] finish feature"])
        self.assertEqual(project["progress"]["open_delta"], -1)

    def test_uppercase_planning_filename_stays_unchanged_across_baseline(self):
        repo = self.root / "case-repo"
        repo.mkdir()
        subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "Briefing Test"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "briefing@example.invalid"], check=True)
        (repo / "PLANNING.md").write_text("- [ ] next step\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "PLANNING.md"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "Add uppercase plan"], check=True, capture_output=True)
        registry = self.root / "case-projects.json"
        registry.write_text(json.dumps({"projects": {"case-project": {"path": str(repo)}}}), encoding="utf-8")
        now = datetime(2026, 10, 16, 8, 0)

        first = briefing.collect(registry, {}, now)
        second = briefing.collect(registry, {"projects": first}, now)

        self.assertNotIn("error", first[0])
        self.assertEqual(first[0]["plan"]["items"], ["- [ ] next step"])
        self.assertEqual(second[0]["signature"], first[0]["signature"])
        self.assertEqual(second[0]["unchanged_since"], first[0]["unchanged_since"])
        self.assertFalse(any(second[0]["progress"].values()))

    def test_codex_timeout_kills_process_when_taskkill_also_times_out(self):
        process = mock.Mock(pid=123, returncode=None)
        process.communicate.side_effect = subprocess.TimeoutExpired("codex", 1)
        process.poll.return_value = None
        auth = subprocess.CompletedProcess(args=["codex", "login", "status"], returncode=0,
                                          stdout="Logged in using ChatGPT", stderr="")
        with mock.patch.object(briefing.os, "name", "nt"), \
             mock.patch.object(briefing.subprocess, "Popen", return_value=process) as popen, \
             mock.patch.object(briefing.subprocess, "run", side_effect=[
                 auth, subprocess.TimeoutExpired("taskkill", 15),
             ]) as run:
            with self.assertRaisesRegex(RuntimeError, "Timeout do Codex"):
                briefing.codex_report("prompt", "codex", 1, "gpt-6-luna")

        self.assertEqual(popen.call_count, 1)
        self.assertEqual(run.call_count, 2)
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=10)


if __name__ == "__main__":
    unittest.main()
