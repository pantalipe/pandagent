import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from pandagent.usage import UsageStore


class UsageStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "nested" / "usage.sqlite3"
        self.store = UsageStore(self.db)

    def tearDown(self):
        self.temp.cleanup()

    def record(self, **kwargs):
        values = dict(project="demo", task="chat", provider="openai", model="model-a", status="success",
                      usage=None, elapsed_ms=12)
        values.update(kwargs)
        self.store.record(**values)

    def test_missing_usage_remains_unknown_and_zero_is_a_known_value(self):
        self.record(usage=None)
        self.record(usage={"input_tokens": 0, "output_tokens": 0})
        row = self.store.summary()[0]
        self.assertEqual(row["calls"], 2)
        self.assertEqual(row["calls_with_usage"], 1)
        self.assertEqual(row["input_tokens"], 0)
        self.assertEqual(row["cached_input_tokens"], None)
        self.assertEqual(row["output_tokens"], 0)

    def test_aggregation_cache_and_reasoning_are_subsets(self):
        self.record(usage={"input_tokens": 100, "cached_input_tokens": 80,
                           "output_tokens": 40, "reasoning_output_tokens": 9})
        self.record(usage={"input_tokens": 20, "output_tokens": 10})
        row = self.store.summary()[0]
        self.assertEqual(row["input_tokens"], 120)
        self.assertEqual(row["cached_input_tokens"], 80)
        self.assertEqual(row["output_tokens"], 50)
        self.assertEqual(row["reasoning_output_tokens"], 9)
        self.assertEqual(row["calls_with_usage"], 2)

    def test_filters_and_group_dimensions(self):
        self.record(project="alpha", task="chat")
        self.record(project="alpha", task="embed", provider="other")
        self.record(project="beta")
        all_rows = self.store.summary()
        self.assertEqual(len(all_rows), 3)
        self.assertEqual(len(self.store.summary(project="alpha")), 2)
        self.assertEqual(len(self.store.summary(project="missing")), 0)
        self.assertEqual(len(self.store.summary(since="2999-01-01")), 0)
        self.assertEqual(len(self.store.summary(since="2000-01-01")), 3)

    def test_parallel_process_writes_are_not_lost(self):
        script = (
            "from pandagent.usage import UsageStore; import sys; "
            "s=UsageStore(sys.argv[1]); "
            "[s.record(project='multi',task='task',provider='p',model='m',status='ok',"
            "usage={'input_tokens':1},elapsed_ms=1) for _ in range(12)]"
        )
        env = dict(os.environ)
        root = str(Path(__file__).resolve().parents[1])
        env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = [pool.submit(subprocess.run, [sys.executable, "-c", script, str(self.db)],
                                env=env, check=True, capture_output=True, text=True)
                    for _ in range(4)]
            for job in jobs:
                job.result(timeout=60)
        self.assertEqual(self.store.summary()[0]["calls"], 48)
        self.assertEqual(self.store.summary()[0]["input_tokens"], 48)

    def test_validates_bounds_and_subset_counters(self):
        for usage in ({"input_tokens": -1}, {"input_tokens": True},
                      {"input_tokens": 2, "cached_input_tokens": 3},
                      {"output_tokens": 1, "reasoning_output_tokens": 2},
                      {"secret": "should not be stored"}):
            with self.subTest(usage=usage), self.assertRaises(ValueError):
                self.record(usage=usage)


if __name__ == "__main__":
    unittest.main()
