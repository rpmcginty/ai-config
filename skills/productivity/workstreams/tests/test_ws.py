"""Tests for scripts/ws.py. Run from the repo root:

    python3 -I -m unittest discover -s skills/productivity/workstreams/tests -v

Everything happens in temporary folders; `gh` is never called because pr_state is patched.
"""
import argparse, contextlib, datetime, glob, io, json, os, re, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

# ws.py reads CLAUDE_CONFIG_DIR and XDG_CONFIG_HOME at import time, so set them first.
BASE = tempfile.mkdtemp(prefix="ws-tests-")
os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(BASE, "claude")
os.environ["XDG_CONFIG_HOME"] = os.path.join(BASE, "xdg")
os.environ["AGENT_THREADS_HOME"] = os.path.join(BASE, "unused")
os.environ["AGENT_THREADS_HOST"] = "mergehost"
PROJECTS = os.path.join(BASE, "claude", "projects")
os.makedirs(PROJECTS)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import ws  # noqa: E402


def tearDownModule():
    shutil.rmtree(BASE, ignore_errors=True)


NOW = datetime.datetime.now(datetime.timezone.utc)


def uid(n):
    return f"{n:08x}-1111-4111-8111-{n:012x}"


def ago(**kw):
    return (NOW - datetime.timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def entry(n, **kw):
    """A sessions.json entry as scan_sessions writes it."""
    e = dict(id=uid(n), host="laptop", title=f"session {n}", start_dir="/tmp/x", repo=None, repo_full=None,
             owned_branches=[], pr_refs=[], end=ago(hours=n), prompts=1, last_prompt=f"last prompt {n}",
             status=None, status_text="", waiting=False, final_excerpt="", fork=None, workstream=None,
             candidates=[], matched_by="none")
    e.update(kw)
    return e


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(dir=BASE)
        os.environ["AGENT_THREADS_HOME"] = self.root
        os.environ["AGENT_THREADS_HOST"] = "mergehost"
        ws.write_text(os.path.join(self.root, ".workstreams.conf"), "merge_host=mergehost\n")
        patcher = mock.patch.object(ws, "pr_state", return_value=None)
        self.pr_state = patcher.start()
        self.addCleanup(patcher.stop)

    def handoff(self, wid, body="", **fm):
        fm.setdefault("status", "open")
        fm.setdefault("updated", NOW.date().isoformat())
        path = os.path.join(self.root, wid + ".md")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        ws.write_doc(path, fm, body)
        return path

    def sessions(self, entries, h="laptop"):
        d = os.path.join(self.root, "hosts", h)
        os.makedirs(d, exist_ok=True)
        ws.write_json(os.path.join(d, "sessions.json"), entries)

    def run_cmd(self, fn, **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            fn(argparse.Namespace(**kw))
        return out.getvalue()

    def proposals(self, days=14):
        return json.loads(self.run_cmd(ws.cmd_proposals, days=days, json=True))


class HeaderTests(Base):
    def write(self, text):
        path = os.path.join(self.root, "a", "x.md")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def test_flow_block_and_quoted_values(self):
        path = self.write("---\ntitle: 'it''s here'\nstatus: open\nrepos: [harmony, \"a, b\"]\n"
                          "branches:\n  - feat/x\n  - 'fix/y'\nprs: []\njira:\n---\n# body\n")
        fm, body, problems = ws.read_doc(path)
        self.assertEqual(problems, [])
        self.assertEqual(fm["title"], "it's here")
        self.assertEqual(fm["repos"], ["harmony", "a, b"])
        self.assertEqual(fm["branches"], ["feat/x", "fix/y"])
        self.assertEqual(fm["prs"], [])
        self.assertEqual(ws.as_list(fm["jira"]), [])
        self.assertEqual(body, "# body\n")

    def test_round_trip(self):
        fm = dict(title="a: b # c", status="open", repos=["x", "y, z"], next="'quoted'", updated="2026-12-01")
        path = os.path.join(self.root, "a", "rt.md")
        os.makedirs(os.path.dirname(path))
        ws.write_doc(path, fm, "body\n")
        self.assertEqual(ws.read_doc(path)[:2], (fm, "body\n"))

    def test_unparsable_header_is_not_rewritten(self):
        text = "---\ntitle: x\nstatus: open\nnext: first line\n  continued on a second line\n---\n# body\n"
        path = self.write(text)
        self.assertEqual(ws.read_doc(path)[2], ["  continued on a second line"])
        self.run_cmd(ws.cmd_index)
        with open(path) as f:
            self.assertEqual(f.read(), text)


class AssignTests(Base):
    def assign(self, e):
        return ws.assign(e, ws.workstreams(self.root))

    def test_listed_wins_over_pr_even_when_done(self):
        self.handoff("a/old", status="done", body=f"## Sessions\n\n- `{uid(1)}` (laptop, 2026-12-01T10:00Z): x\n")
        self.handoff("a/pr", prs=["o/harmony#5"])
        self.assertEqual(self.assign(entry(1, pr_refs=["o/harmony#5"])), ("a/old", [], "listed"))

    def test_listed_by_prefix(self):
        self.handoff("a/one", body=f"## Sessions\n\n- `{uid(1)[:8]}` (laptop, 2026-12-01): x\n")
        self.assertEqual(self.assign(entry(1))[2], "listed")

    def test_only_the_sessions_section_lists(self):
        self.handoff("a/zeta", body=f"## Sessions\n\n- `{uid(1)}` (laptop, 2026-12-01T10:00Z): x\n")
        self.handoff("a/alpha", status="proposed",
                     body=f"## Status\n\nSee `{uid(1)[:8]}`.\n\n## Sessions\n\n- `{uid(2)}` (laptop, 2026-12-01T10:00Z): y\n\n"
                          f"## Evidence\n\n- last prompt: Compare with what we found in session {uid(1)}\n")
        self.assertEqual(self.assign(entry(1)), ("a/zeta", [], "listed"))
        self.assertEqual(ws.workstreams(self.root)[0]["sessions"], {uid(2)})

    def test_pr_then_branch_then_repo(self):
        self.handoff("a/one", repos=["harmony"], branches=["feat/x"], prs=["o/harmony#5"])
        self.handoff("a/two", repos=["harmony"], branches=["feat/y"])
        self.assertEqual(self.assign(entry(1, repo="harmony", owned_branches=["feat/y"], pr_refs=["o/harmony#5"])),
                         ("a/one", [], "pr"))
        self.assertEqual(self.assign(entry(1, repo="harmony", owned_branches=["feat/y"])), ("a/two", [], "branch"))
        self.assertEqual(self.assign(entry(1, repo="other")), (None, [], "none"))

    def test_repo_alone_is_only_a_candidate(self):
        # One live handoff in a repo must not claim unrelated sessions there (seen live: FASTQ work landing in
        # the OCS cost handoff); the repo only makes it a candidate.
        self.handoff("a/one", repos=["harmony"])
        self.assertEqual(self.assign(entry(1, repo="Harmony")), (None, ["a/one"], "none"))
        self.handoff("a/two", repos=["harmony"])
        self.assertEqual(self.assign(entry(1, repo="harmony")), (None, ["a/one", "a/two"], "none"))

    def test_closed_statuses_match_only_listed_sessions(self):
        for status in ("done", "dismissed"):
            with self.subTest(status=status):
                self.handoff("a/one", status=status, repos=["harmony"], branches=["feat/x"],
                             body=f"## Sessions\n\n- `{uid(1)}` (laptop, 2026-12-01T10:00Z): x\n")
                self.assertEqual(self.assign(entry(1, repo="harmony"))[2], "listed")
                self.assertEqual(self.assign(entry(2, repo="harmony", owned_branches=["feat/x"])),
                                 (None, [], "none"))

    def test_proposed_matches_by_branch_and_pr_but_not_repo_alone(self):
        self.handoff("a/one", status="proposed", repos=["harmony"], branches=["feat/a"], prs=["o/harmony#5"])
        self.assertEqual(self.assign(entry(2, repo="harmony", owned_branches=["feat/a"])), ("a/one", [], "branch"))
        self.assertEqual(self.assign(entry(2, pr_refs=["o/harmony#5"])), ("a/one", [], "pr"))
        self.assertEqual(self.assign(entry(2, repo="harmony")), (None, ["a/one"], "none"))
        self.assertEqual(self.assign(entry(2, repo="harmony", owned_branches=["feat/b"])), (None, ["a/one"], "none"))
        self.handoff("a/two", repos=["harmony"])  # an accepted handoff does not claim by repo alone either
        self.assertEqual(self.assign(entry(2, repo="harmony")), (None, ["a/one", "a/two"], "none"))

    def test_moved_handoff_claims_branch_and_pr_but_not_repo_alone(self):
        self.handoff("app/feature-y", moved_to="app:docs/feature-y.md", repos=["app"], branches=["feature-y"],
                     prs=["o/app#3"])
        self.assertEqual(self.assign(entry(1, repo="app", owned_branches=["feature-y"])),
                         ("app/feature-y", [], "branch"))
        self.assertEqual(self.assign(entry(1, pr_refs=["o/app#3"])), ("app/feature-y", [], "pr"))
        self.assertEqual(self.assign(entry(1, repo="app", owned_branches=["other"]))[0], None)

    def test_forks_of_a_listed_session_join_its_handoff_whatever_its_status(self):
        for status in ("open", "parked", "proposed", "done", "dismissed"):
            with self.subTest(status=status):
                self.handoff("ocs/cost", status=status, repos=["ocs"],
                             body=f"## Sessions\n\n- `{uid(1)}` (laptop, 2026-12-01T10:00Z): x\n")
                self.handoff("ocs/other", repos=["ocs"])
                wss = ws.workstreams(self.root)
                es = [entry(n, repo="ocs", owned_branches=["release/prod"], fork="u1") for n in (1, 2, 3)]
                ws.assign_all(es, wss)
                self.assertEqual([(e["workstream"], e["matched_by"]) for e in es],
                                 [("ocs/cost", "listed"), ("ocs/cost", "fork"), ("ocs/cost", "fork")])

    def test_fork_listed_in_two_handoffs_is_not_guessed(self):
        self.handoff("a/one", body=f"## Sessions\n\n- `{uid(1)}` (laptop, 2026-12-01T10:00Z): x\n")
        self.handoff("a/two", body=f"## Sessions\n\n- `{uid(2)}` (laptop, 2026-12-01T10:00Z): x\n")
        es = [entry(n, fork="u1") for n in (1, 2, 3)]
        ws.assign_all(es, ws.workstreams(self.root))
        self.assertEqual(es[2]["workstream"], None)


class NewActivityTests(unittest.TestCase):
    def ws_with(self, folded=None):
        return dict(folded={uid(1): folded} if folded else {})

    def test_unlisted_same_day_counts(self):
        e = dict(id=uid(1), end="2026-12-08T09:00:00Z", matched_by="repo")
        self.assertTrue(ws.has_new_activity(e, self.ws_with(), "2026-12-08"))
        self.assertFalse(ws.has_new_activity(e, self.ws_with(), "2026-12-09"))

    def test_listed_within_grace_does_not_count(self):
        e = dict(id=uid(1), end="2026-12-08T23:10:59.123Z", matched_by="listed")
        self.assertFalse(ws.has_new_activity(e, self.ws_with("2026-12-08T22:46Z"), "2026-12-08"))

    def test_listed_resumed_later_counts(self):
        e = dict(id=uid(1), end="2026-12-08T23:17:00Z", matched_by="listed")
        self.assertTrue(ws.has_new_activity(e, self.ws_with("2026-12-08T22:46Z"), "2026-12-09"))

    def test_listed_without_time_counts_only_later_days(self):
        e = dict(id=uid(1), end="2026-12-08T23:17:00Z", matched_by="listed")
        self.assertFalse(ws.has_new_activity(e, self.ws_with(), "2026-12-08"))
        self.assertTrue(ws.has_new_activity(e, self.ws_with(), "2026-12-07"))


class DigestTests(Base):
    def test_digest_never_overwrites(self):
        with mock.patch.object(ws, "scan_sessions", return_value=[entry(1)]), \
                mock.patch.object(ws, "now_iso", return_value="2026-12-10T12:00:00Z"):
            first = self.run_cmd(ws.cmd_digest, since="2000-01-01T00:00:00Z").strip()
            with open(first, "a") as f:
                f.write("merged marker\n")
            second = self.run_cmd(ws.cmd_digest, since="2000-01-01T00:00:00Z").strip()
        self.assertTrue(first.endswith("digest-2026-12-10-120000.md"))
        self.assertTrue(second.endswith("digest-2026-12-10-120000-2.md"))
        with open(first) as f:
            self.assertIn("merged marker", f.read())


COMPACT = ("This session is being continued from a previous conversation that ran out of context. "
           "<tools-used-before-summary>Bash, Edit, Glob, Grep, Read, Write</tools-used-before-summary>")


def line(uuid, text, **kw):
    """One user line of a transcript."""
    return dict(type="user", uuid=uuid, timestamp=ago(hours=1), cwd=os.path.join(BASE, "nowhere"),
                gitBranch="feat/x", message=dict(content=text), **kw)


class ForkKeyTests(Base):
    def parse(self, *lines):
        path = os.path.join(tempfile.mkdtemp(dir=BASE), uid(1) + ".jsonl")
        with open(path, "w") as f:
            f.write("".join(json.dumps(x) + "\n" for x in lines))
        return ws.describe(ws.parse_session(path))

    def test_forks_share_the_first_prompt_uuid(self):
        first = "Please investigate why the nightly export job drops rows"
        a = self.parse(line("u-1", first), line("u-2", "then fix it"))
        b = self.parse(line("u-1", first), line("u-3", "something else"))
        self.assertEqual((a["fork"], b["fork"]), ("u-1", "u-1"))
        self.assertEqual(a["owned_branches"], ["feat/x"])

    def test_same_text_in_unrelated_sessions_does_not_share_a_key(self):
        a = self.parse(line("u-1", "Run the daily triage for every repo please"))
        b = self.parse(line("u-9", "Run the daily triage for every repo please"))
        self.assertNotEqual(a["fork"], b["fork"])

    def test_compaction_summary_is_not_a_prompt(self):
        flags = dict(isCompactSummary=True, isVisibleInTranscriptOnly=True)
        a = self.parse(line("c-1", COMPACT, **flags), line("u-2", "Fix the auth timeout"))
        b = self.parse(line("c-2", COMPACT, **flags), line("u-3", "Bump node to 22"))
        fork_of_a = self.parse(line("c-1", COMPACT, **flags), line("u-2", "Fix the auth timeout"),
                               line("u-4", "now the tests"))
        self.assertEqual((a["fork"], b["fork"], fork_of_a["fork"]), ("c-1", "c-2", "c-1"))
        self.assertEqual((a["title"], b["title"]), ("Fix the auth timeout", "Bump node to 22"))
        self.assertEqual(fork_of_a["prompts"], 2)

    def test_cached_entry_from_an_older_format_is_refreshed(self):
        work = os.path.join(BASE, "work")
        os.makedirs(work, exist_ok=True)
        path = os.path.join(PROJECTS, "proj", uid(9) + ".jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.addCleanup(os.remove, path)
        with open(path, "w") as f:
            f.write(json.dumps(dict(type="user", uuid="u-9", timestamp=ago(hours=1), cwd=work,
                                    message=dict(content="Investigate the flaky upload test in CI please"))) + "\n")
        old = entry(9, mtime=os.stat(path).st_mtime_ns, start_dir=work, fork="0123456789ab")  # a text hash
        self.sessions([old], h="mergehost")
        (e,) = ws.scan_sessions(self.root, "mergehost")
        self.assertEqual((e["fork"], e["format"]), ("u-9", ws.CACHE_FORMAT))


class ProposalTests(Base):
    def test_fork_family_groups(self):
        self.sessions([entry(1, fork="f1", repo="a"), entry(2, fork="f1", repo="b"), entry(3, fork="f2")])
        (c,) = self.proposals()
        self.assertEqual([s["id"] for s in c["sessions"]], [uid(1), uid(2)])
        self.assertEqual(c["repos"], ["a", "b"])
        self.assertEqual(c["id"], "a/session-1")
        self.assertEqual(set(c["sessions"][0]), {"id", "title", "host", "end", "last_prompt", "outcome"})

    def test_branch_groups_within_a_repo_only(self):
        self.sessions([entry(1, repo="harmony", owned_branches=["feat/x"]),
                       entry(2, repo="harmony", owned_branches=["feat/x", "feat/z"]),
                       entry(3, repo="other", owned_branches=["feat/x"])])
        (c,) = self.proposals()
        self.assertEqual(c["id"], "harmony/feat-x")
        self.assertEqual(c["branches"], ["feat/x", "feat/z"])
        self.assertEqual(len(c["sessions"]), 2)

    def test_shared_branches_do_not_group(self):
        self.sessions([entry(1, repo="harmony", owned_branches=["main"]),
                       entry(2, repo="harmony", owned_branches=["main"])])
        self.assertEqual(self.proposals(), [])

    def test_shared_pr_groups_across_hosts(self):
        self.sessions([entry(1, pr_refs=["o/harmony#5"])])
        self.sessions([entry(2, host="desk", pr_refs=["o/harmony#5"])], h="desk")
        (c,) = self.proposals()
        self.assertEqual(c["prs"], ["o/harmony#5"])
        self.assertEqual({s["host"] for s in c["sessions"]}, {"laptop", "desk"})

    def test_single_session_needs_an_open_pr(self):
        self.sessions([entry(1, repo="harmony", pr_refs=["o/harmony#5"])])
        self.assertEqual(self.proposals(), [])  # gh failed: not open
        self.pr_state.return_value = dict(state="MERGED")
        self.assertEqual(self.proposals(), [])
        self.pr_state.return_value = dict(state="OPEN")
        (c,) = self.proposals()
        self.assertEqual(c["id"], "harmony/session-1")

    def test_window(self):
        self.sessions([entry(1, fork="f1"), entry(2, fork="f1", end=ago(days=20))])
        self.assertEqual(self.proposals(), [])
        self.assertEqual(len(self.proposals(days=30)), 1)

    def test_sessions_listed_in_a_dismissed_handoff_are_not_proposed(self):
        self.sessions([entry(1, fork="f1", repo="harmony"), entry(2, fork="f1", repo="harmony")])
        self.handoff("harmony/nope", status="dismissed", repos=["harmony"],
                     body=f"## Sessions\n\n- `{uid(1)}` (laptop, x)\n- `{uid(2)[:8]}` (laptop, x)\n")
        self.assertEqual(self.proposals(), [])

    def test_forks_of_a_listed_session_are_not_proposed_and_flag_it(self):
        self.handoff("ocs/cost-per-library", repos=["ocs"], updated="2026-01-01",
                     body=f"## Sessions\n\n- `{uid(30)}` (laptop, 2026-01-01T10:00Z): x\n")
        self.handoff("ocs/other", repos=["ocs"], updated="2026-01-01")
        self.sessions([entry(n, repo="ocs", owned_branches=["release/prod"], fork="u-cost", end=ago(hours=n))
                       for n in (1, 2, 30)])
        self.assertEqual(self.proposals(), [])
        self.run_cmd(ws.cmd_index)
        flags = ws.read_doc(os.path.join(self.root, "ocs", "cost-per-library.md"))[0]["flags"]
        self.assertIn("new-activity", flags)

    def test_dismissed_proposal_does_not_swallow_another_branch(self):
        self.handoff("demo/feat-a", status="proposed", repos=["demo"], branches=["feat-a"],
                     body=f"## Sessions\n\n- `{uid(1)}` (laptop, x)\n- `{uid(2)}` (laptop, x)\n")
        self.sessions([entry(1, repo="demo", owned_branches=["feat-a"]), entry(2, repo="demo", owned_branches=["feat-a"]),
                       entry(3, repo="demo", owned_branches=["feat-b"]), entry(4, repo="demo", owned_branches=["feat-b"])])
        for status in ("proposed", "dismissed"):
            with self.subTest(status=status):
                self.handoff("demo/feat-a", status=status, repos=["demo"], branches=["feat-a"],
                             body=f"## Sessions\n\n- `{uid(1)}` (laptop, x)\n- `{uid(2)}` (laptop, x)\n")
                (c,) = self.proposals()
                self.assertEqual((c["id"], [s["id"] for s in c["sessions"]]), ("demo/feat-b", [uid(3), uid(4)]))

    def test_quoted_id_in_evidence_does_not_move_a_session(self):
        self.handoff("ocs/zeta-costs", branches=["zeta"],
                     body=f"## Sessions\n\n- `{uid(30)}` (laptop, 2026-01-01T10:00Z): x\n")
        self.sessions([entry(30, repo="ocs", owned_branches=["zeta"]),
                       entry(1, repo="ocs", owned_branches=["batches"], last_prompt=f"Compare with session {uid(30)}"),
                       entry(2, repo="ocs", owned_branches=["batches"], last_prompt=f"See `{uid(30)[:8]}`")])
        out = self.run_cmd(ws.cmd_propose, days=14).split()
        self.assertEqual(out, [os.path.join(self.root, "ocs", "batches.md")])
        e = dict(entry(30, repo="ocs", owned_branches=["zeta"]))
        self.assertEqual(ws.assign(e, ws.workstreams(self.root))[:1], ("ocs/zeta-costs",))

    def test_stale_copy_from_a_renamed_host_is_not_proposed(self):
        self.handoff("harmony/uploader", prs=["acme/harmony#7"])
        self.sessions([entry(1, fork="u-x", end=ago(hours=5))], h="oldname")  # before the PR was mentioned
        self.sessions([entry(1, fork="u-x", end=ago(hours=1), pr_refs=["acme/harmony#7"]),
                       entry(2, fork="u-x", end=ago(hours=2))], h="newname")
        self.assertEqual(self.proposals(), [])

    def test_session_with_many_prs_does_not_group_by_pr(self):
        many = [f"o/r#{n}" for n in range(1, 6)]
        self.sessions([entry(1, repo="a", pr_refs=many), entry(2, repo="b", pr_refs=["o/r#3"])])
        self.assertEqual(self.proposals(), [])

    def test_moved_handoff_sessions_are_not_proposed_again(self):
        self.handoff("app/feature-y", moved_to="app:docs/feature-y.md", repos=["app"], branches=["feature-y"],
                     updated="2026-01-01", body="Moved to app:docs/feature-y.md.\n")
        self.sessions([entry(1, repo="app", owned_branches=["feature-y"], waiting=True),
                       entry(2, repo="app", owned_branches=["feature-y"])])
        self.assertEqual(self.proposals(), [])
        self.run_cmd(ws.cmd_index)
        flags = ws.read_doc(os.path.join(self.root, "app", "feature-y.md"))[0]["flags"]
        self.assertNotIn("new-activity", flags)
        self.assertNotIn("needs-input", flags)

    def test_dismissed_handoff_does_not_absorb_new_sessions(self):
        self.handoff("harmony/nope", status="dismissed", repos=["harmony"], branches=["feat/x"])
        self.sessions([entry(1, repo="harmony", owned_branches=["feat/x"]),
                       entry(2, repo="harmony", owned_branches=["feat/x"])])
        (c,) = self.proposals()
        self.assertEqual(c["id"], "harmony/feat-x")

    def test_existing_ids_get_a_suffix(self):
        self.handoff("harmony/feat-x", status="done")
        self.handoff("harmony/feat-x-2", status="done")
        self.sessions([entry(1, repo="harmony", owned_branches=["feat/x"]),
                       entry(2, repo="harmony", owned_branches=["feat/x"])])
        self.assertEqual(self.proposals()[0]["id"], "harmony/feat-x-3")

    def test_slug_from_most_recent_title(self):
        self.sessions([entry(1, fork="f1", title="Fix the Flaky Test!"), entry(2, fork="f1", title="older")])
        self.assertEqual(self.proposals()[0]["id"], "misc/fix-the-flaky-test")

    def test_old_cache_entries_without_fork_and_duplicate_hosts(self):
        old = [entry(1, repo="harmony", owned_branches=["feat/x"]), entry(2, repo="harmony", owned_branches=["feat/x"])]
        for e in old:
            del e["fork"]
        self.sessions(old)
        self.sessions([entry(3, fork="f9")], h="old-name")
        self.sessions([entry(3, fork="f9")], h="new-name")  # same session under a renamed host
        (c,) = self.proposals()
        self.assertEqual(c["id"], "harmony/feat-x")


class ProposeTests(Base):
    def setUp(self):
        super().setUp()
        self.sessions([entry(1, repo="harmony", owned_branches=["feat/x"], title="Newest\ntitle: here",
                             status="result", status_text="tests pass"),
                       entry(2, repo="harmony", owned_branches=["feat/x"], pr_refs=["o/harmony#5"])])

    def test_creates_each_proposal_once(self):
        out = self.run_cmd(ws.cmd_propose, days=14).split()
        self.assertEqual(out, [os.path.join(self.root, "harmony", "feat-x.md")])
        fm, body, problems = ws.read_doc(out[0])
        self.assertEqual(problems, [])
        self.assertEqual(fm["status"], "proposed")
        self.assertEqual(fm["title"], "Newest title: here")
        self.assertEqual((fm["repos"], fm["branches"], fm["prs"]), (["harmony"], ["feat/x"], ["o/harmony#5"]))
        self.assertEqual(fm["host"], "mergehost")
        self.assertIn("## Evidence", body)
        self.assertIn("- outcome: result: tests pass", body)
        self.assertIn("- last prompt: last prompt 2", body)
        folded = dict(ws.FOLDED_RE.findall(body))
        self.assertEqual(set(folded), {uid(1), uid(2)})
        self.assertTrue(all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\dZ", t) for t in folded.values()))
        self.assertEqual(self.run_cmd(ws.cmd_propose, days=14), "")
        self.assertEqual(len(glob.glob(os.path.join(self.root, "*", "*.md"))), 1)
        # The Sessions lines count as folded in, so index does not flag new activity.
        self.run_cmd(ws.cmd_index)
        self.assertNotIn("new-activity", ws.read_doc(out[0])[0]["flags"])

    def test_only_the_merge_host_proposes(self):
        os.environ["AGENT_THREADS_HOST"] = "laptop"
        with self.assertRaises(SystemExit):
            self.run_cmd(ws.cmd_propose, days=14)
        self.assertEqual(glob.glob(os.path.join(self.root, "*", "*.md")), [])

    def test_nobody_proposes_or_marks_merged_without_a_merge_host(self):
        os.remove(os.path.join(self.root, ".workstreams.conf"))
        with self.assertRaises(SystemExit):
            self.run_cmd(ws.cmd_propose, days=14)
        with self.assertRaises(SystemExit):
            self.run_cmd(ws.cmd_mark_merged, paths=[os.path.join(self.root, "hosts", "laptop", "digest-x.md")])
        self.assertEqual(glob.glob(os.path.join(self.root, "*", "*.md")), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "hosts", "merged.txt")))

    def test_unfilled_lists_proposals_with_an_empty_next(self):
        (path,) = self.run_cmd(ws.cmd_propose, days=14).split()
        self.handoff("a/open", next="")
        self.assertEqual(self.run_cmd(ws.cmd_unfilled).split(), [path])
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace('next: ""', "next: Decide whether to keep this", 1))
        self.assertEqual(self.run_cmd(ws.cmd_unfilled), "")


class HostTests(Base):
    def test_init_waits_for_the_conf_when_other_hosts_exist(self):
        os.remove(os.path.join(self.root, ".workstreams.conf"))
        os.makedirs(os.path.join(self.root, "hosts", "desk"))
        with self.assertRaises(SystemExit):
            self.run_cmd(ws.cmd_init, merge_host=None)
        self.assertFalse(os.path.exists(os.path.join(self.root, ".workstreams.conf")))
        self.run_cmd(ws.cmd_init, merge_host="desk")
        self.assertEqual(ws.merge_host(self.root), "desk")

    def test_init_on_the_first_host_names_itself(self):
        os.remove(os.path.join(self.root, ".workstreams.conf"))
        self.run_cmd(ws.cmd_init, merge_host=None)
        self.assertEqual(ws.merge_host(self.root), "mergehost")

    def test_a_second_machine_with_the_same_host_name_is_refused(self):
        with mock.patch.object(ws, "machine_id", return_value="aaaa"):
            ws.scan_sessions(self.root, "mergehost")
        with mock.patch.object(ws, "machine_id", return_value="bbbb"), self.assertRaises(SystemExit):
            ws.scan_sessions(self.root, "mergehost")
        with mock.patch.object(ws, "machine_id", return_value="bbbb"), self.assertRaises(SystemExit):
            self.run_cmd(ws.cmd_digest, since=None)
        with open(os.path.join(self.root, "hosts", "mergehost", ".machine")) as f:
            self.assertEqual(f.read().strip(), "aaaa")


class IndexTests(Base):
    def test_ordering_by_repo_and_flags(self):
        for status in ("dismissed", "done", "parked", "proposed", "open"):
            self.handoff(f"a/{status}", status=status, repos=[f"r-{status}"], updated="2000-01-01")
        self.run_cmd(ws.cmd_index)
        with open(os.path.join(self.root, "INDEX.md")) as f:
            text = f.read()
        rows = re.findall(r"^\| \[\[a/(\w+)\]\]", text, re.M)
        self.assertEqual(rows, ["open", "proposed", "parked", "done", "dismissed"])
        by_repo = text.split("## By repo")[1].split("## Workstreams")[0]
        self.assertEqual(re.findall(r"^- (r-\w+):", by_repo, re.M), ["r-open", "r-parked", "r-proposed"])
        flags = {s: ws.read_doc(os.path.join(self.root, "a", s + ".md"))[0]["flags"]
                 for s in ("open", "proposed", "parked", "dismissed")}
        self.assertEqual(flags, dict(open=["stale"], proposed=["stale"], parked=[], dismissed=[]))

    def test_dismissed_gets_no_flags_or_pr_checks(self):
        self.handoff("a/dis", status="dismissed", prs=["o/r#1"], body=f"## Sessions\n\n- `{uid(1)}` (laptop, 2000-01-01)\n")
        self.sessions([entry(1, waiting=True)])
        self.run_cmd(ws.cmd_index)
        self.assertEqual(ws.read_doc(os.path.join(self.root, "a", "dis.md"))[0]["flags"], [])
        self.pr_state.assert_not_called()

    def test_blank_or_list_header_values_do_not_crash(self):
        path = os.path.join(self.root, "a", "two.md")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            f.write("---\ntitle:\nstatus:\nupdated:\n---\n# body\n")
        with open(os.path.join(self.root, "a", "one.md"), "w") as f:
            f.write("---\ntitle: [one]\nstatus: [parked]\nupdated: 2026-12-01\n---\n# body\n")
        out = self.run_cmd(ws.cmd_list, json=False)
        self.assertRegex(out, r"a/two\s+open ")
        self.assertRegex(out, r"a/one\s+parked ")
        self.run_cmd(ws.cmd_index)
        with open(os.path.join(self.root, "INDEX.md")) as f:
            self.assertIn("| [[a/two]] | open |", f.read())

    def test_unchanged_handoffs_are_not_rewritten(self):
        self.handoff("a/one", repos=["r"], updated="2000-01-01")
        self.run_cmd(ws.cmd_index)
        path = os.path.join(self.root, "a", "one.md")
        os.utime(path, ns=(1, 1))
        self.run_cmd(ws.cmd_index)
        self.assertEqual(os.stat(path).st_mtime_ns, 1)
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:  # no longer stale, so the flags change and the file is written
            f.write(text.replace("updated: 2000-01-01", f"updated: {NOW.date().isoformat()}"))
        os.utime(path, ns=(1, 1))
        self.run_cmd(ws.cmd_index)
        self.assertNotEqual(os.stat(path).st_mtime_ns, 1)
        self.assertEqual(ws.read_doc(path)[0]["flags"], [])

    def test_index_keeps_other_header_lines_byte_for_byte(self):
        path = os.path.join(self.root, "a", "x.md")
        os.makedirs(os.path.dirname(path))
        head = ("title: x\nstatus: dismissed\n# keep this dismissed, it duplicates app/feature-x\nrepos:\n  - app\n"
                "flags:\n  - stale\nchecked: \"2026-12-10T19:10:19Z\"\nnext: \"a: b\"\n")
        with open(path, "w") as f:
            f.write(f"---\n{head}---\n# body\n")
        self.run_cmd(ws.cmd_index)
        with open(path) as f:
            text = f.read()
        self.assertEqual(text, "---\ntitle: x\nstatus: dismissed\n# keep this dismissed, it duplicates app/feature-x\n"
                               "repos:\n  - app\npr_summary: []\nflags: []\nnext: \"a: b\"\n---\n# body\n")


class NightlyTests(Base):
    """Runs scripts/nightly.sh with a fake `claude` that records its arguments and a fake `security`."""
    SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "nightly.sh")

    def setUp(self):
        super().setUp()
        self.bin = tempfile.mkdtemp(dir=BASE)
        self.calls = os.path.join(self.bin, "calls.jsonl")
        for name, text in (("claude", "#!/bin/bash\npython3 -I -c 'import json, os, sys; open(os.environ[\"FAKE_CALLS\"], "
                                      "\"a\").write(json.dumps(sys.argv[1:]) + \"\\n\")' \"$@\"\nexit \"${FAKE_EXIT:-0}\"\n"),
                           ("security", "#!/bin/bash\nexit 1\n")):
            with open(os.path.join(self.bin, name), "w") as f:
                f.write(text)
            os.chmod(os.path.join(self.bin, name), 0o755)
        self.sessions([entry(1, fork="u-1", repo="harmony"), entry(2, fork="u-1", repo="harmony")])

    def night(self, exit_code=0):
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"], FAKE_CALLS=self.calls,
                   FAKE_EXIT=str(exit_code), CLAUDE_BIN=os.path.join(self.bin, "claude"))
        r = subprocess.run(["bash", self.SCRIPT], env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = []
        if os.path.exists(self.calls):
            with open(self.calls) as f:
                calls = [json.loads(x) for x in f]
            os.remove(self.calls)
        return calls

    def test_failed_fill_is_retried_until_next_is_set(self):
        path = os.path.join(self.root, "harmony", "session-1.md")
        (first,) = self.night(exit_code=1)
        self.assertIn(path, first[1])
        (second,) = self.night()
        self.assertIn(path, second[1])
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace('next: ""', "next: Decide whether to keep this", 1))
        self.assertEqual(self.night(), [])

    def test_agent_can_only_edit_handoffs(self):
        (args,) = self.night()
        skill = os.path.realpath(os.path.join(os.path.dirname(self.SCRIPT), ".."))
        self.assertNotIn("--add-dir", args)
        allowed = args[args.index("--allowedTools") + 1:args.index("--disallowedTools")]
        denied = args[args.index("--disallowedTools") + 1:]
        self.assertEqual(allowed, ["Read", "Glob", "Grep", "Edit(./*/*.md)"])
        self.assertEqual(denied, ["Write", "Edit(./hosts/**)", f"Edit(/{skill}/**)"])
        self.assertTrue(f"Edit(/{skill}/**)".startswith("Edit(//"))


if __name__ == "__main__":
    unittest.main()
