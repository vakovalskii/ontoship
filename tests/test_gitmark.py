"""gitmark regression tests (stdlib unittest): python3 -m unittest discover -s tests"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gitmark", ROOT / "skills/kb-search/gitmark.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

OKF_DOC = textwrap.dedent("""\
    ---
    node_type: service          # REQUIRED — comment must not leak into the value
    title: "Billing: overview"
    service: [billing, api]
    links:
      documents: [../../src/billing]
      depends_on:
        - ../reference/arch.md
    generated: { by: claude-code/opus-5-5, at: 2026-09-27T22:53:05Z }
    verified:
      - { by: process:validate-format, at: 2026-09-28T09:01:00Z }
      - by: human:alice
        at: 2026-09-28T09:00:00Z
    stale_after: 2026-09-23T00:00:00Z
    notes: |
      line one
      line two
    ---
    # Billing
    """)


def write(root: Path, rel: str, text: str):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text), encoding="utf-8")


class Frontmatter(unittest.TestCase):
    def test_yaml_and_mini_parser_agree(self):
        full = g.parse_frontmatter(OKF_DOC)
        mini = g._mini_yaml(g.split_frontmatter(OKF_DOC)[0])
        self.assertEqual(full, mini)

    def test_fields(self):
        fm = g._mini_yaml(g.split_frontmatter(OKF_DOC)[0])
        self.assertEqual(fm["node_type"], "service")
        self.assertEqual(fm["title"], "Billing: overview")
        self.assertEqual(g.fm_links(fm), [("documents", "../../src/billing"),
                                          ("depends_on", "../reference/arch.md")])
        self.assertEqual(g.trust_tier(fm), "human")
        self.assertTrue(g.is_stale(fm))
        self.assertEqual(fm["notes"], "line one\nline two")

    def test_okf_type_alias_and_trust_tiers(self):
        self.assertEqual(g.node_type_of({"type": "Playbook"}), "Playbook")
        self.assertEqual(g.trust_tier({}), "unverified")
        self.assertEqual(g.trust_tier({"verified": {"by": "process:ci", "at": "x"}}), "machine")

    def test_not_quite_yaml_falls_back(self):
        self.assertEqual(g.parse_frontmatter("---\ntitle: a: b\nnode_type: plan\n---\n"),
                         {"title": "a: b", "node_type": "plan"})


class Search(unittest.TestCase):
    def test_stem_and_stopwords(self):
        self.assertEqual(g.stem("деплоймента"), "деплоймент")
        self.assertEqual(g.query_terms("Как задеплоить cache-router на стенд?"),
                         ["задеплоить", "cache-router", "стенд"])


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        r = self.root = Path(self.tmp.name)
        write(r, "docs/README.md", "# Docs\n- [Arch](reference/arch.md)\n")
        write(r, "docs/reference/README.md", "# Ref\n")
        write(r, "docs/reference/arch.md", """\
            ---
            node_type: reference
            title: Architecture
            description: How requests flow from the gateway to the billing service.
            status: deprecated
            ---
            # Architecture
            Gateway forwards to billing.
            """)
        write(r, "docs/reference/arch2.md", """\
            ---
            node_type: reference
            title: Architecture v2
            status: active
            links:
              supersedes: [arch.md]
              documents: [../../src/missing.py]
            ---
            # Architecture v2
            Gateway forwards to billing via the queue. See [old](arch.md) and [gone](nope.md).
            """)
        write(r, "notes/scratch.md", "# Scratch\nTODO: ask about billing.\n")
        write(r, "vendor-ish/lib.md", "# Vendored\nbilling gateway\n")
        write(r, ".gitignore", "vendor-ish/\n")
        subprocess.run(["git", "init", "-q", str(r)], check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_discovery_respects_gitignore_and_gitmarkignore(self):
        write(self.root, ".gitmarkignore", "notes\n")
        rels = {p.relative_to(self.root).as_posix() for p in g.iter_md(self.root)}
        self.assertNotIn("vendor-ish/lib.md", rels)
        self.assertNotIn("notes/scratch.md", rels)
        self.assertIn("docs/reference/arch2.md", rels)

    def test_search_prefers_typed_live_doc(self):
        g.cmd_index(self.root)
        res = g.cmd_search(self.root, "billing gateway", 5)
        self.assertEqual(res[0]["path"], "docs/reference/arch2.md")
        self.assertEqual(res[0]["node_type"], "reference")
        only_dep = g.cmd_search(self.root, "billing", 5, statuses=["deprecated"])
        self.assertEqual([r["path"] for r in only_dep], ["docs/reference/arch.md"])
        self.assertEqual(g.cmd_search(self.root, "billing", 5, scope="history"), [])

    def test_lint_typed_links(self):
        codes = {(i[1], i[2]) for i in g.cmd_lint(self.root)["issues"]}
        self.assertNotIn(("I6", "docs/reference/arch2.md"), codes)     # target is deprecated
        self.assertIn(("I7", "docs/reference/arch2.md"), codes)        # src/missing.py
        self.assertIn(("I4", "docs/reference/arch2.md"), codes)        # nope.md

    def test_lint_entry_point(self):
        i9 = lambda: {(i[2], i[3].split(" ")[0]) for i in g.cmd_lint(self.root)["issues"] if i[1] == "I9"}
        self.assertEqual(i9(), {("AGENTS.md", "нет")})                       # docs/ есть, входа нет
        write(self.root, "CLAUDE.md", "# Rules\nsee [docs](docs/README.md)\n")
        self.assertEqual({p for p, _ in i9()}, {"CLAUDE.md"})              # всё в CLAUDE.md
        write(self.root, "AGENTS.md", "# Proj\n> Start: [docs/README.md](docs/README.md)\n")
        self.assertEqual({p for p, _ in i9()}, {"CLAUDE.md"})              # CLAUDE.md без импорта
        write(self.root, "CLAUDE.md", "# CLAUDE.md\n\n@AGENTS.md\n")
        self.assertEqual(i9(), set())
        write(self.root, "AGENTS.md", "# Proj\nno map\n")
        self.assertEqual({p for p, _ in i9()}, {"AGENTS.md"})              # нет ссылки на индекс
        write(self.root, "AGENTS.md", "# Proj\n> KB: [kb/README.md](kb/README.md)\n")
        self.assertEqual(i9(), set())                                      # БЗ в своей папке

    def test_summary_alias_and_frozen(self):
        write(self.root, "docs/reference/snap.md",
              "---\nnode_type: report\nsummary: Fleet snapshot on a date\nstatus: frozen\n"
              "links:\n  relates_to: [arch2.md]\n---\n# Snap\n")
        d = g.load_doc(self.root, self.root / "docs/reference/snap.md")
        self.assertEqual(d["meta"]["description"], "Fleet snapshot on a date")
        i2 = [i for i in g.cmd_lint(self.root)["issues"] if i[1] == "I2" and i[2] == "docs/reference/snap.md"]
        self.assertEqual(i2, [])

    def test_lint_baseline_ratchet(self):
        r = self.root
        git = lambda *a: subprocess.run(["git", "-C", str(r), *a], check=True, capture_output=True)
        git("add", "-A"); git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
        same = g.cmd_lint_baseline(r, "HEAD")
        self.assertFalse(same["grew"]); self.assertEqual(same["new"], [])
        write(r, "docs/reference/bad.md", "# Bad\nno frontmatter, see [x](missing.md)\n")
        grew = g.cmd_lint_baseline(r, "HEAD")
        self.assertTrue(grew["grew"])
        self.assertTrue(all(i[2] == "docs/reference/bad.md" for i in grew["new"]))
        self.assertIn("error", g.cmd_lint_baseline(r, "no-such-ref"))

    def test_toc_builds_index_block(self):
        r = self.root
        write(r, "docs/reference/README.md", "# Reference\n\nintro\n\n<!-- gitmark:toc -->\nold\n<!-- /gitmark:toc -->\n")
        check = g.cmd_toc(r)
        self.assertEqual(check["stale"], ["docs/reference/README.md"])
        g.cmd_toc(r, write=True)
        text = (r / "docs/reference/README.md").read_text()
        self.assertIn("intro", text)
        self.assertIn("- [Architecture v2](arch2.md)", text)
        self.assertNotIn("old", text)
        self.assertEqual(g.cmd_toc(r)["stale"], [])

    def test_secrets(self):
        r = self.root
        write(r, "docs/ops/keys.md", "token: ghp_" + "a" * 36 + "\npassword: <your-password>\napi_key=${API_KEY}\n")
        found = g.cmd_secrets(r)["found"]
        self.assertEqual([(f[0], f[1], f[2]) for f in found], [("docs/ops/keys.md", 1, "github-token"),
                                                             ("docs/ops/keys.md", 1, "assigned-secret")])
        self.assertTrue(all("a" * 10 not in f[3] for f in found))   # значение замаскировано

    def test_attrs(self):
        r = self.root
        self.assertEqual(len(g.cmd_attrs(r)["missing"]), len(g.UNION_LINES))
        g.cmd_attrs(r, write=True)
        self.assertEqual(g.cmd_attrs(r)["missing"], [])
        self.assertIn("merge=union", (r / ".gitattributes").read_text())

    def test_query(self):
        r = g.cmd_query(self.root, ["type=reference", "status!=deprecated"])
        self.assertEqual([x["path"] for x in r["rows"]], ["docs/reference/arch2.md"])
        r = g.cmd_query(self.root, ["description?"])
        self.assertEqual(r["matched"], 1)
        r = g.cmd_query(self.root, ["links.supersedes~arch"], count_by="status")
        self.assertEqual(r["counts"], [("active", 1)])


class LintGraph(unittest.TestCase):
    """I10–I12 и счётчики: каждая проверка ловит своё и молчит, когда всё в порядке."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def lint(self, code, paths=None):
        return [(i[2], i[3]) for i in g.cmd_lint(self.root, paths)["issues"] if i[1] == code]

    # ── I10 ──
    def test_slugs_github_and_gitlab(self):
        for head, *anchors in [
            ("Billing API", "billing-api"),
            ("Что делать, если упало?", "что-делать-если-упало"),
            ("Pay & refund", "pay--refund", "pay-refund"),                    # GitHub / GitLab
            ("`acme_pay()` — retry", "acme_pay--retry", "acme_pay-retry"),
            ("See [the **docs**](x.md#y) now", "see-the-docs-now"),
            ("_Soft_ **hard** snake_case", "soft-hard-snake_case"),
            ("Run `<svc>` in `a_b`", "run-svc-in-a_b"),
            ("🚀 Launch", "-launch"), ("⚠️ Careful", "-careful"), (":rocket: Go", "-go"),
            ("1.2 Setup", "12-setup"), ("2026", "2026", "anchor-2026"),
            ("R&amp;D", "rd"), ('<a id="x"></a> Refunds', "-refunds", "refunds"),
        ]:
            for a in anchors:
                self.assertIn(a, g.heading_slugs(head), head)
        self.assertNotIn("billing", g.heading_slugs("Billing API"))

    def test_anchors_ok(self):
        write(self.root, "docs/billing guide.md", """\
            # Billing
            ## Setup
            ## Setup
            ## Setup
            Setext head
            -----------
            > ### Quoted
            <a id="Legacy"></a><h2 align="center">Html
            head</h2>
            ## Custom {#own-id}
            """)
        write(self.root, "docs/a.md", """\
            # Оплата и возврат
            [1](#оплата-и-возврат) [2](#%D0%BE%D0%BF%D0%BB%D0%B0%D1%82%D0%B0-%D0%B8-%D0%B2%D0%BE%D0%B7%D0%B2%D1%80%D0%B0%D1%82)
            [3](billing%20guide.md#setup) [4](<billing guide.md#setup-1> "t") [5](/docs/billing%20guide.md#setup-2)
            [6](billing%20guide.md#setext-head) [7](billing%20guide.md#quoted) [8](billing%20guide.md#legacy)
            [9](billing%20guide.md#html-head) [10](billing%20guide.md#own-id)
            """)
        r = g.cmd_lint(self.root)
        self.assertEqual([i for i in r["issues"] if i[1] == "I10"], [])
        self.assertEqual(r["counters"]["anchors"], 10)

    def test_anchors_broken(self):
        write(self.root, "docs/b.md", "# B\n## Setup\n```sh\n# In code\n```\n~~~\n## Tilde\n~~~\n")
        write(self.root, "docs/a.md", "# A\n[1](#nope) [2](b.md#setup-1) [3](b.md#in-code) [4](b.md#tilde)\n\n[r]: b.md#gone\n")
        self.assertEqual([m.split("→ ")[1] for _, m in self.lint("I10")],
                         ["#nope", "b.md#setup-1", "b.md#in-code", "b.md#tilde", "b.md#gone"])
        self.assertTrue(all(i[0] == "WARN" for i in g.cmd_lint(self.root)["issues"] if i[1] == "I10"))
        self.assertEqual(self.lint("I10", ["docs/b.md"]), [])               # пути ограничивают проверку

    def test_anchors_not_ours(self):
        write(self.root, "docs/b.md", "# B\n")
        write(self.root, "docs/a.md", """\
            # A
            [line](b.md#L10) [range](b.md#L10-L20) [plain](b.md?plain=1#L3) [top](#top) [empty](#) [route](#/pay)
            [code](../src/pay.py#nope) [url](https://acme.test/b.md#nope) [lost](gone/b.md#nope) [note](#fn-1)
            `[x](#in-span)` <!-- [x](#in-comment) --> \\[x\\](#escaped)
            ```
            [x](#in-fence)
            ```
            """)
        write(self.root, "src/notes.md", "# N\n[x](#outside-kb)\n")
        r = g.cmd_lint(self.root)
        self.assertEqual([i for i in r["issues"] if i[1] == "I10"], [])
        self.assertEqual(r["counters"]["anchors"], 0)

    # ── I11 ──
    def test_reach_finds_island_that_is_not_an_orphan(self):
        doc = "---\nnode_type: reference\nstatus: active\n---\n# T\n"
        write(self.root, "AGENTS.md", "# Acme\n[docs](docs/README.md)\n")
        write(self.root, "docs/README.md", "# Docs\n[ref](reference/)\n")
        write(self.root, "docs/reference/README.md", "# Ref\n[a](a.md)\n")
        write(self.root, "docs/reference/a.md", "---\nlinks:\n  depends_on: [typed.md]\n---\n# A\n")
        write(self.root, "docs/reference/typed.md", doc)
        write(self.root, "docs/reference/x.md", doc + "[y](y.md)\n")
        write(self.root, "docs/reference/y.md", doc + "[x](x.md) [idx](README.md)\n")
        write(self.root, "docs/reference/old.md", doc.replace("active", "archived"))
        self.assertEqual(self.lint("I3"), [("docs/reference/old.md", "сирота — нет связей (ни in, ни out)")])
        self.assertEqual([p for p, _ in self.lint("I11")], ["docs/reference/x.md", "docs/reference/y.md"])
        self.assertEqual(g.cmd_lint(self.root)["counters"]["reachable"], 4)
        self.assertEqual([p for p, _ in self.lint("I11", ["docs/reference/y.md"])], ["docs/reference/y.md"])

    def test_reach_counts_every_doc_so_the_ratchet_sees_new_ones(self):
        write(self.root, "README.md", "# Acme\n[docs](docs)\n")
        write(self.root, "docs/README.md", "# Docs\n")
        write(self.root, "docs/ops/README.md", "# Ops\n[a](a.md)\n")
        write(self.root, "docs/ops/a.md", "# X\n")
        self.assertEqual([p for p, _ in self.lint("I11")], ["docs/ops/README.md", "docs/ops/a.md"])

    def test_reach_other_link_forms(self):
        write(self.root, "CLAUDE.md", "@docs/rules.md\n")
        write(self.root, "docs/rules.md", "# R\n[a][ref] <a href='b.md'>b</a> [![i](i.png)](c.md) [d [x]](my%20d.md#s)\n\n[ref]: a.md\n")
        for rel in ("a", "b", "c", "my d"):
            write(self.root, f"docs/{rel}.md", "# X\n")
        self.assertEqual(self.lint("I11"), [])

    def test_reach_skipped_without_entry(self):
        write(self.root, "docs/a.md", "# A\n")
        self.assertEqual(self.lint("I11"), [])
        self.assertEqual(g.cmd_lint(self.root)["counters"]["reachable"], 0)

    # ── I12 ──
    TOC = "# Ops\n\n<!-- gitmark:toc -->\n<!-- /gitmark:toc -->\n"

    def test_toc_drift_and_union_leftover(self):
        write(self.root, "docs/ops/README.md", self.TOC)
        write(self.root, "docs/ops/a.md", "# Restart\n")
        self.assertEqual(len(self.lint("I12")), 1)                          # блок устарел
        g.cmd_toc(self.root, write=True)
        self.assertEqual(self.lint("I12"), [])
        idx = self.root / "docs/ops/README.md"
        idx.write_text(idx.read_text() + "- [Restart (old title)](./a.md) — x\n")
        self.assertEqual(g.cmd_toc(self.root, write=True)["stale"], [])     # генератор её не видит
        found = self.lint("I12")
        self.assertEqual(len(found), 1)
        self.assertIn("./a.md", found[0][1])
        self.assertEqual(self.lint("I12", ["docs/ops/a.md"]), [])

    def test_toc_write_never_eats_prose(self):
        idx = self.root / "docs/ops/README.md"
        write(self.root, "docs/ops/a.md", "# Restart\n")
        text = "Use `<!-- gitmark:toc -->` here.\n\nKEEP\n\n```\n<!-- gitmark:toc -->\n```\n\n<!-- gitmark:toc -->\n<!-- /gitmark:toc -->\ntail\n"
        write(self.root, "docs/ops/README.md", text)
        g.cmd_toc(self.root, write=True)
        self.assertEqual(idx.read_text(), text.replace("-->\n<!-- /", "-->\n- [Restart](a.md)\n<!-- /"))
        self.assertEqual(self.lint("I12"), [])
        half = "# Ops\n<!-- gitmark:toc -->\nKEEP\n"
        write(self.root, "docs/ops/README.md", half)
        self.assertEqual(len(g.cmd_toc(self.root, write=True)["broken"]), 1)
        self.assertEqual(idx.read_text(), half)
        self.assertEqual(len(self.lint("I12")), 1)

    def test_examples_are_neither_anchors_nor_routes(self):
        write(self.root, "AGENTS.md", "# Acme\n<!-- [a](docs/a.md) -->\n[b](docs/b.md)\n@docs/c.md\n")
        write(self.root, "docs/a.md", "# A\n")
        write(self.root, "docs/b.md", "# B\n<!--\n## Hidden\n-->\n`<a id=\"code\">`\n[1](#hidden) [2](#code)\n")
        write(self.root, "docs/c.md", "# C\n@d.md\n")
        write(self.root, "docs/d.md", "# D\n")
        self.assertEqual([p for p, _ in self.lint("I11")], ["docs/a.md"])
        self.assertEqual(len(self.lint("I10")), 2)
        self.assertEqual(len(self.lint("I10", ["./docs/b.md"])), 2)
        self.assertEqual(len(self.lint("I10", [str(self.root / "docs/b.md")])), 2)

    def test_toc_no_false_alarm(self):
        write(self.root, "docs/ops/a.md", "# Restart\n## Fast\n")
        write(self.root, "docs/ops/README.md", self.TOC + """
Start with [Restart](a.md).
- [elsewhere](../b.md) — not in the block
- [Fast restart](a.md#fast) — a section, not an entry
- see [Restart](a.md) first
```
- [Restart](a.md)
```
""")
        write(self.root, "docs/b.md", "# B\n")
        write(self.root, "docs/README.md", "# How to\n`<!-- gitmark:toc -->` … `<!-- /gitmark:toc -->`\n")
        write(self.root, "docs/other/README.md", "# No block\n- [B](../b.md)\n- [B](../b.md)\n")
        g.cmd_toc(self.root, write=False)
        idx = self.root / "docs/ops/README.md"
        idx.write_text(g._toc_rebuild("docs/ops/README.md", idx.read_text(), g.toc_span(idx.read_text()), g.toc_entries(g.load_docs(self.root))))
        r = g.cmd_lint(self.root)
        self.assertEqual([i for i in r["issues"] if i[1] == "I12"], [])
        self.assertEqual(r["counters"]["toc_blocks"], 1)

    # ── счётчики ──
    def test_counters_in_every_output(self):
        run = lambda *a: subprocess.run([sys.executable, str(ROOT / "skills/kb-search/gitmark.py"), "--root",
                                         str(self.root), "lint", *a], capture_output=True, text=True, encoding="utf-8",
                                        env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        empty = run("--strict")
        self.assertEqual(empty.returncode, 0)
        self.assertIn("проверять нечего", empty.stdout)
        self.assertIn("доков 0 · ссылок 0 · якорей 0 · достижимо от входа 0 · toc-блоков 0", empty.stdout)
        write(self.root, "AGENTS.md", "# Acme\n[docs](docs/README.md)\n")
        write(self.root, "docs/README.md", "# Docs\n[up](#docs)\n")
        green = run()
        self.assertIn("✓ чисто", green.stdout)
        self.assertIn("доков 2 · ссылок 1 · якорей 1 · достижимо от входа 1 · toc-блоков 0", green.stdout)
        data = json.loads(run("--json").stdout)
        self.assertEqual(data["counters"], {"docs": 2, "links": 1, "anchors": 1, "reachable": 1, "toc_blocks": 0})
        self.assertEqual({"errors", "warnings", "checked", "issues"} - set(data), set())


class StrictLint(unittest.TestCase):
    """0.5: a link must resolve by its path, decisions and service overviews must be typed."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        write(self.root, "docs/services/billing/README.md", "---\nnode_type: service\nservice: billing\n---\n# Billing\n")
        write(self.root, "docs/reference/arch.md", "---\nnode_type: reference\n---\n# Arch\n")
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def found(self, rel):
        return [(i[1], i[3]) for i in g.cmd_lint(self.root)["issues"] if i[2] == rel and i[1] in ("I1", "I2", "I4")]

    def test_same_name_in_another_folder_is_a_broken_link(self):
        write(self.root, "docs/ops/a.md", """\
            ---
            node_type: runbook
            links:
              depends_on: [gone/arch.md]
            ---
            [bad](removed/arch.md) [good](../reference/arch.md) [from root](/docs/reference/arch.md)
            """)
        found = self.found("docs/ops/a.md")
        self.assertEqual([code for code, _ in found], ["I4", "I4"], found)
        self.assertTrue(all("docs/reference/arch.md" in msg for _, msg in found), found)

    def test_untyped_decisions_specs_and_overviews(self):
        for rel in ("docs/adr/1.md", "docs/specs/1.md", "docs/services/api/README.md"):
            write(self.root, rel, "# No header\n")
            self.assertEqual([code for code, _ in self.found(rel)], ["I1"], rel)
        write(self.root, "docs/services/README.md", "# Services\n")
        self.assertEqual(self.found("docs/services/README.md"), [])

    def test_service_is_a_folder_of_docs_services(self):
        for svc, codes in (("billing", []), ("_platform", []), ("reference", ["I2"])):
            write(self.root, "docs/ops/b.md", f"---\nnode_type: runbook\nservice: {svc}\n---\n[a](../reference/arch.md)\n")
            self.assertEqual([code for code, _ in self.found("docs/ops/b.md")], codes, svc)


class Map(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        write(self.root, "docs/README.md", "# Docs </script><script>alert(1)</script> __ROOTNAME__\n")
        write(self.root, ".env", "SECRET=1\n")
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def test_sanitizer(self):
        clean = g.sanitize_html
        for bad in ("<script>x()</script>", "<img src=x onerror=x()>", "<a href=\"java\nscript:x()\">a</a>",
                    "<a href=' &#106;avascript:x()'>a</a>", "<svg onload=x()><a href=1>b</a></svg>",
                    "<iframe src=//e></iframe>", "<style>*{}</style>", "<a href='data:text/html,x'>a</a>",
                    "<scr<script>ipt>x()</script>", "<div style='x' onclick=x()>t</div>"):
            out = clean(bad).lower()
            for needle in ("<script", "onerror", "onload", "onclick", "javascript", "data:", "<iframe", "<style", "style=", "<svg"):
                self.assertNotIn(needle, out, bad)
        good = '<h2 id="a">T &amp; x</h2><p><a href="../b.md#c">l</a> <code>a&lt;b</code><br><img src="i.png" alt="q"></p>'
        self.assertEqual(clean(good), good)
        self.assertEqual(clean("<script>x</script><p>after</p>"), "<p>after</p>")

    def test_document_text_cannot_leave_the_data_block(self):
        out = self.root / "docs/docs-map.html"
        g.cmd_map(self.root, out)
        page = out.read_text(encoding="utf-8")
        self.assertNotIn("<script>alert(1)", page)
        self.assertEqual(page.count("</script>"), g._MAP_HTML.count("</script>"))
        self.assertIn("__ROOTNAME__", page)       # the document's own words stay as written

    def test_serve_gives_only_the_map(self):
        import http.client
        import threading
        self.assertIsNone(g.map_server(self.root, 0))
        write(self.root, "docs-map.html", "MAP")
        with g.map_server(self.root, 0) as httpd:
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                def get(path, host="127.0.0.1"):
                    c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                    c.request("GET", path, headers={"Host": host})
                    r = c.getresponse()
                    return r.status, r.read()
                self.assertEqual(get("/docs-map.html"), (200, b"MAP"))
                self.assertEqual(get("/"), (200, b"MAP"))
                for path in ("/.env", "/.git/config", "/docs/README.md", "/docs-map.html/../.env", "/%2eenv"):
                    self.assertEqual(get(path)[0], 404, path)
                self.assertEqual(get("/", host="evil.example")[0], 404)
            finally:
                httpd.shutdown()


class Release(unittest.TestCase):
    def test_versions_and_plugin_folders_agree(self):
        market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in market["plugins"]], ["gitmark", "ontoship-flow"])
        for entry in market["plugins"]:
            manifest = json.loads((ROOT / entry["source"] / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
            self.assertEqual((manifest["name"], manifest["version"]), (entry["name"], g.VERSION))
        self.assertFalse((ROOT / "commands/ship.md").exists())
        self.assertEqual((ROOT / "skills/kb-search/gitmark.py").read_bytes(),
                         (ROOT / ".qwen/skills/kb-search/gitmark.py").read_bytes())


class Budget(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        r = self.root = Path(self.tmp.name).resolve()
        old, g.BUDGET = g.BUDGET, {"startup": 100, "doc": 300, "entry": 40}
        self.addCleanup(setattr, g, "BUDGET", old)
        write(r, "AGENTS.md", "# Acme\n[docs](docs/README.md)\n@docs/rules.md\n<!-- @docs/big.md -->\n~~~\n@docs/big.md\n~~~\n")
        write(r, "CLAUDE.md", "@AGENTS.md\n")
        write(r, "docs/rules.md", "# Rules\n@more.md\n")
        write(r, "docs/more.md", "# More\n@rules.md\n")
        write(r, "docs/README.md", "# Docs\n- [Other](other.md) — %s\n" % ("long " * 20))
        write(r, "docs/big.md", "# Big\n" + "word " * 100)
        write(r, ".claude/rules/scoped.md", "---\npaths: [src/**]\n---\n# Scoped\n")
        write(r, ".claude/rules/always.md", "# Always\n")
        subprocess.run(["git", "init", "-q", str(r)], check=True)
        self.commit("base"); self.git("branch", "base")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *a):
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                       check=True, capture_output=True)

    def commit(self, msg):
        self.git("add", "-A"); self.git("commit", "-qm", msg)

    def fails(self, ref="base"):
        return sorted(g.cmd_budget(self.root, ref)["fail"])

    def test_startup_set_follows_real_imports_only(self):
        self.assertEqual({x for x, _ in g.always_loaded(self.root)},
                         {"AGENTS.md", "CLAUDE.md", "docs/rules.md", "docs/more.md", ".claude/rules/always.md"})

    def test_old_debt_does_not_block_growth_does(self):
        self.assertEqual({k for k, _ in self.fails(None)}, {"startup", "doc", "entry"})
        self.assertEqual(self.fails(), [])
        write(self.root, "docs/rules.md", "# Rules\n@more.md\n" + "more\n" * 30)
        self.assertEqual([k for k, _ in self.fails()], ["startup"])

    def test_moved_is_not_grown_but_a_deletion_is_no_allowance(self):
        self.git("mv", "docs/big.md", "docs/huge.md")
        self.assertEqual(self.fails(), [])
        (self.root / "docs/huge.md").unlink()
        write(self.root, "docs/unrelated.md", "# New\n" + "text " * 80)
        self.assertEqual(self.fails(), [("doc", "docs/unrelated.md")])

    def test_not_compared_is_not_a_pass(self):
        for ref in ("no-such-ref", ""):
            self.assertIn("error", g.cmd_budget(self.root, ref))

    def test_link_out_of_the_repo_does_not_break_comparison(self):
        (self.root / "docs/out.md").symlink_to("/etc/hosts")
        self.commit("link")
        self.assertNotIn("error", g.cmd_budget(self.root, "HEAD"))
        self.assertNotIn("error", g.cmd_lint_baseline(self.root, "HEAD"))


if __name__ == "__main__":
    unittest.main()
