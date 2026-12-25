"""agentbench: grading, the tools the OpenAI loop gives the model, arm preparation."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("agentbench", ROOT / "bench" / "agentbench.py")
ab = importlib.util.module_from_spec(spec)
sys.modules["agentbench"] = ab
spec.loader.exec_module(ab)


def res(text, error=False):
    return {"error": error, "text": text}


class Grading(unittest.TestCase):
    gold = ["docs/ops/deploy.md"]

    def test_one_gold_path_on_the_last_answer_line(self):
        self.assertTrue(ab.graded(res("looked around\nANSWER: docs/ops/deploy.md"), self.gold))
        self.assertTrue(ab.graded(res("ANSWER: docs/a.md\nno, wait\nANSWER: `./docs/ops/deploy.md`"), self.gold))

    def test_hedging_and_missing_answer_fail(self):
        self.assertFalse(ab.graded(res("ANSWER: docs/a.md or docs/ops/deploy.md"), self.gold))
        self.assertFalse(ab.graded(res("it is probably docs/ops/deploy.md"), self.gold))
        self.assertFalse(ab.graded(res("ANSWER: old-docs/ops/deploy.md.bak"), self.gold))
        self.assertFalse(ab.graded(res("ANSWER: docs/ops/deploy.md", error=True), self.gold))


class Tools(unittest.TestCase):
    def test_list_and_grep_skip_vcs_and_index_internals(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            (root / "docs").mkdir()
            (root / "docs" / "a.md").write_text("deploy lock\n", "utf-8")
            (root / ".gitmark").mkdir()
            (root / ".gitmark" / "index.db").write_text("deploy lock\n", "utf-8")
            self.assertEqual(ab.exec_tool("list_files", {"glob": "**/*"}, root), "docs/a.md")
            self.assertEqual(ab.exec_tool("grep", {"pattern": "deploy"}, root), "docs/a.md:1: deploy lock")
            self.assertIn("no such file", ab.exec_tool("read_file", {"path": "../../etc/passwd"}, root))


class Stream(unittest.TestCase):
    def test_usage_of_a_streamed_message_counts_once_and_includes_cache(self):
        u = {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 1000}
        ev = lambda blk: json.dumps({"type": "assistant", "message": {"id": "m1", "usage": u, "content": [blk]}})
        out = ab.parse_stream([ev({"type": "text", "text": "hm"}),
                               ev({"type": "tool_use", "input": {"file_path": "docs/a.md"}})], ["docs/a.md"])
        self.assertEqual(out["first_hit_tokens"], 1015)


class Arms(unittest.TestCase):
    def test_arm_c_loses_frontmatter_and_ontology_arm_d_keeps_them(self):
        with tempfile.TemporaryDirectory() as d:
            repo, scratch = Path(d) / "repo", Path(d) / "scratch"
            (repo / "docs").mkdir(parents=True)
            scratch.mkdir()
            doc = "---\nnode_type: runbook\ntitle: Deploy\n---\n# Deploy\n\n---\n\nbody\n"
            (repo / "docs" / "deploy.md").write_text(doc, "utf-8")
            (repo / "docs" / "ontology.md").write_text("# vocabulary\n", "utf-8")
            (repo / "docs" / "README.md").write_text("# docs\n\n- [deploy](deploy.md)\n", "utf-8")
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
            engine = ROOT / "skills" / "kb-search" / "gitmark.py"
            c = ab.prepare(repo, "C", scratch, engine)
            d_ = ab.prepare(repo, "D", scratch, engine)
            self.assertEqual((c / "docs" / "deploy.md").read_text("utf-8"), "# Deploy\n\n---\n\nbody\n")
            self.assertFalse((c / "docs" / "ontology.md").exists())
            self.assertEqual((d_ / "docs" / "deploy.md").read_text("utf-8"), doc)
            self.assertTrue((d_ / "docs" / "ontology.md").exists())


if __name__ == "__main__":
    unittest.main()
