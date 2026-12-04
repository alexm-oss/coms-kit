"""The Antigravity relay add-on: approval rules, source filter, fail-closed state and reporting."""
import fcntl
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELAY_DIR = ROOT / "integrations" / "antigravity-relay"
RELAY = RELAY_DIR / "relay.py"
STAGE = RELAY_DIR / "stage.py"
SENDER = "owner-window"
HOLDER = "coms-relay"

FAKE_AGENTAPI = """#!{python}
import json, os, sys
d = os.environ["FAKE_AGENTAPI_DIR"]
with open(os.path.join(d, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
def setting(name, default):
    try:
        with open(os.path.join(d, name)) as fh:
            return fh.read().strip()
    except OSError:
        return default
cmd = sys.argv[1]
if cmd == "new-conversation":
    mode = setting("mode", "ok")
    if mode == "fail":
        sys.stderr.write("synthetic failure\\n")
        sys.exit(1)
    if mode == "no-id":
        print(json.dumps({{"result": {{"ok": True}}}}))
        sys.exit(0)
    print(json.dumps({{"result": {{"conversation": {{"conversationId": setting("conv", "conv-1")}}}}}}))
else:
    sys.exit(2)
"""


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def card(job):
    return "TYPE: ASK\nTOPIC: GEMINI-JOB\nNEED: Run %s\nPROOF: queue/%s" % (job, job)


class RelayTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="coms-relay-")
        self.addCleanup(sandbox.cleanup)
        self.home = Path(os.path.realpath(sandbox.name))
        self.bin = self.home / "bin"
        self.fake = self.home / "fake"
        self.data = self.home / "sidecar-data"
        self.coms = self.home / "coms"
        self.queue = self.home / "queue"
        self.results = self.home / "results"
        for path in (self.bin, self.fake):
            path.mkdir()
        agentapi = self.bin / "agentapi"
        agentapi.write_text(FAKE_AGENTAPI.format(python=sys.executable))
        agentapi.chmod(0o755)
        self.config_path = self.home / "config.json"
        self.config = {
            "queue_dir": str(self.queue),
            "results_dir": str(self.results),
            "allowed_senders": [SENDER],
            "relay_holder": HOLDER,
            "model": "example-model-1",
            "poll_seconds": 1,
            "min_age_seconds": 0,
            "coms_cli": [sys.executable, "-m", "coms.cli"],
            "coms_dir": str(self.coms),
            "filter_sha256": hashlib.sha256((RELAY_DIR / "filter.py").read_bytes()).hexdigest(),
        }
        self.write_config()
        self.env = {
            "PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""),
            "HOME": str(self.home),
            "PYTHONPATH": str(ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
            "COMS_RELAY_CONFIG": str(self.config_path),
            "ANTIGRAVITY_EXECUTABLE_DATA_DIR": str(self.data),
            "FAKE_AGENTAPI_DIR": str(self.fake),
        }

    # -- helpers ---------------------------------------------------------------

    def write_config(self, **changes):
        self.config.update(changes)
        self.config_path.write_text(json.dumps(self.config))
        os.chmod(self.config_path, 0o600)

    def run_py(self, script, *args):
        return subprocess.run([sys.executable, str(script), *map(str, args)], env=self.env,
                              capture_output=True, text=True, timeout=60)

    def relay(self):
        return self.run_py(RELAY, "--once")

    def stage(self, job, text, *extra):
        brief = self.home / ("brief-" + job + ".txt")
        brief.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
        return self.run_py(STAGE, job, brief, "--sender", SENDER, *extra)

    def mail(self, sender, text):
        inbox = self.coms / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        with open(inbox / (HOLDER + ".jsonl"), "a") as fh:
            fh.write(json.dumps({"from": sender, "ts": 1.0, "text": text}) + "\n")

    def approve(self, job, text="Summarize the trade-offs of two caching designs."):
        out = self.stage(job, text)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.mail(SENDER, card(job))

    def manual_approval(self, job, raw):
        """Bypass stage.py to prove the relay applies its own checks."""
        folder = self.queue / job
        folder.mkdir(parents=True)
        (folder / "brief.txt").write_bytes(raw)
        spec = {"job": job, "sender": SENDER, "brief_sha256": hashlib.sha256(raw).hexdigest(),
                "card_sha256": hashlib.sha256(card(job).encode()).hexdigest()}
        (folder / "approval.json").write_text(json.dumps(spec))
        self.mail(SENDER, card(job))

    def calls(self, kind="new-conversation"):
        try:
            lines = (self.fake / "calls.jsonl").read_text().splitlines()
        except OSError:
            return []
        return [json.loads(line) for line in lines if json.loads(line)[0] == kind]

    def state(self):
        return json.loads((self.data / "state.json").read_text())

    def set_fake(self, name, value):
        (self.fake / name).write_text(value)

    def transcript(self, conv="conv-1", answer="Final answer text.", extra=None, last_status="DONE"):
        logs = self.home / ".gemini/antigravity/brain" / conv / ".system_generated/logs"
        logs.mkdir(parents=True, exist_ok=True)
        rows = [{"type": "USER_INPUT", "content": "brief", "status": "DONE"},
                {"type": "PLANNER_RESPONSE", "content": "thinking", "model": "example-model-1", "status": "DONE"}]
        rows += extra or []
        rows.append({"type": "PLANNER_RESPONSE", "content": answer, "model": "example-model-1", "status": last_status})
        (logs / "transcript_full.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    def sender_inbox(self):
        try:
            lines = (self.coms / "inbox" / (SENDER + ".jsonl")).read_text().splitlines()
        except OSError:
            return []
        return [json.loads(line) for line in lines]

    # -- the whole path --------------------------------------------------------

    def test_approved_job_runs_once_and_reports_one_card(self):
        out = self.stage("job-one", "Compare two queue designs.")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(card("job-one"), out.stdout)
        self.assertIn("coms msg coms-relay '" + card("job-one") + "'", out.stdout)
        self.assertEqual(self.relay().returncode, 0)
        self.assertEqual(self.calls(), [], "staging alone must not dispatch")
        self.mail(SENDER, card("job-one"))
        out = self.relay()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        calls = self.calls()
        self.assertEqual(len(calls), 1)
        self.assertIn("--model=example-model-1", calls[0])
        prompt = calls[0][-1]
        for phrase in ("yourself, in this visible chat", "no subagents, workflows, browser or remote control",
                       "Do not open the relay's queue, data or coms folders", "no credentials and no customer data",
                       "observed", "unverified", "Make no decisions for the owner", "Compare two queue designs."):
            self.assertIn(phrase, prompt)
        self.assertEqual(self.state()["job-one"]["status"], "dispatched")
        self.transcript(extra=[{"type": "GENERIC", "status": "RUNNING"}])
        self.relay()  # a tool step is still running: nothing saved yet
        self.assertEqual(self.state()["job-one"]["status"], "dispatched")
        self.transcript()
        out = self.relay()
        rec = self.state()["job-one"]
        self.assertEqual(rec["status"], "reported", out.stdout)
        result = Path(rec["result"])
        self.assertIn("Final answer text.", result.read_text())
        self.assertEqual(stat.S_IMODE(result.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.results.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.data.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.data / "state.json").stat().st_mode), 0o600)
        cards = self.sender_inbox()
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["from"], HOLDER)
        self.assertEqual(cards[0]["text"],
                         "TYPE: DONE\nTOPIC: Gemini job job-one answered\nNEED: none\nPROOF: %s" % result)
        self.relay()
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(len(self.sender_inbox()), 1)

    # -- approval rules --------------------------------------------------------

    def test_card_from_the_wrong_sender_does_not_approve(self):
        self.stage("job-a", "Brief.")
        self.mail("someone-else", card("job-a"))
        self.relay()
        self.assertEqual(self.calls(), [])

    def test_sender_outside_allowed_senders_does_not_approve(self):
        self.approve("job-b")
        self.write_config(allowed_senders=["another-owner"])
        self.relay()
        self.assertEqual(self.calls(), [])

    def test_wrong_card_hash_or_text_does_not_approve(self):
        self.stage("job-c", "Brief.")
        spec_path = self.queue / "job-c" / "approval.json"
        spec = json.loads(spec_path.read_text())
        spec["card_sha256"] = "0" * 64
        spec_path.write_text(json.dumps(spec))
        self.mail(SENDER, card("job-c"))
        self.stage("job-d", "Brief.")
        self.mail(SENDER, card("job-d") + "\nplease")
        self.mail(SENDER, card("job-x").replace("job-x", "job-d", 1))
        self.relay()
        self.assertEqual(self.calls(), [])

    def test_tampered_brief_does_not_approve(self):
        self.approve("job-e", "Original brief.")
        (self.queue / "job-e" / "brief.txt").write_text("Different brief.")
        self.relay()
        self.assertEqual(self.calls(), [])

    def test_missing_approval_file_does_not_approve(self):
        self.approve("job-f")
        (self.queue / "job-f" / "approval.json").unlink()
        self.relay()
        self.assertEqual(self.calls(), [])

    # -- source filter and size cap --------------------------------------------

    def test_stage_refuses_credentials_raw_and_after_normalization(self):
        secrets = {
            "job-key": "-----BEGIN RSA " + "PRIVATE KEY-----\nabc\n",
            "job-cloud": "key " + "AKIA" + "ABCDEFGHIJKLMNOP",
            "job-pass": "pass" + "word=" + "correct-horse",
            "job-url": "https://" + "user:" + "hunter2" + "@db.example.com/x",
            "job-bearer": "Authorization: Bearer " + "a" * 24,
            "job-escaped": "pass" + "word&#61;correct-horse",
            "job-percent": "pass" + "word%3Dcorrect-horse",
            "job-wide": "\uff50\uff41\uff53\uff53\uff57\uff4f\uff52\uff44=correct-horse",
            "job-mail": "write to a@example.com and b@example.org",
            "job-phone": "call " + "+1 555 010 " + "0101 or " + "+1 555 010 " + "0102",
        }
        for job, text in secrets.items():
            out = self.stage(job, text)
            self.assertEqual(out.returncode, 2, job)
            self.assertIn("brief refused", out.stderr, job)
            self.assertFalse((self.queue / job).exists(), job)
        self.assertIn("normalized", self.stage("job-escaped-2", "pass" + "word&#61;correct-horse").stderr)
        ok = self.stage("job-ok", "One contact, a@example.com, and one call at +1 555 010 " + "0101.")
        self.assertEqual(ok.returncode, 0, ok.stderr)

    def test_relay_refuses_filtered_or_oversized_briefs_staged_by_hand(self):
        self.manual_approval("job-raw", ("token: x\napi_key=" + "z" * 20).encode())
        self.manual_approval("job-norm", ("pass" + "word&#x3d;correct-horse").encode())
        self.manual_approval("job-big", b"a" * (16 * 1024 + 1))
        self.relay()
        self.assertEqual(self.calls(), [])
        state = self.state()
        self.assertIn("raw", state["job-raw"]["error"])
        self.assertIn("normalized", state["job-norm"]["error"])
        self.assertIn("16 KiB", state["job-big"]["error"])
        for job in ("job-raw", "job-norm", "job-big"):
            self.assertEqual(state[job]["status"], "refused")

    def test_stage_enforces_size_id_and_reuse(self):
        self.assertEqual(self.stage("job-big", "a" * (16 * 1024 + 1)).returncode, 2)
        self.assertEqual(self.stage("Bad_Id", "Brief.").returncode, 2)
        self.assertEqual(self.stage("clear", "Brief.").returncode, 2)
        self.assertEqual(self.stage("job-g", "Brief.").returncode, 0)
        self.assertIn("already exists", self.stage("job-g", "Brief.").stderr)
        out = self.run_py(STAGE, "job-h", self.home / "brief-job-g.txt", "--sender", "not-allowed")
        self.assertIn("not in allowed_senders", out.stderr)

    def test_filter_functions(self):
        flt = load(RELAY_DIR / "filter.py", "relay_filter_under_test")
        self.assertEqual(flt.findings("Plain text with a date 2026-01-02 and v1.2.3."), [])
        self.assertEqual(flt.normalize("a&amp;b\u200bc\r\nd"), "a&bc\nd")
        self.assertTrue(flt.findings(flt.normalize("pass\u200bword=abcdef")))

    # -- fail closed, single instance, no double dispatch ----------------------

    def test_unparseable_state_fails_closed(self):
        self.approve("job-i")
        self.data.mkdir(parents=True)
        (self.data / "state.json").write_text("{not json")
        out = self.relay()
        self.assertEqual(out.returncode, 2)
        self.assertIn("failing closed", out.stdout)
        self.assertEqual(self.calls(), [])

    def test_lock_held_exits(self):
        self.approve("job-j")
        self.data.mkdir(parents=True)
        with open(self.data / "relay.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            out = self.relay()
        self.assertEqual(out.returncode, 3)
        self.assertEqual(self.calls(), [])

    def test_no_second_dispatch_across_restarts(self):
        self.approve("job-k")
        for _ in range(3):
            self.assertEqual(self.relay().returncode, 0)
        self.assertEqual(len(self.calls()), 1)

    def test_interrupted_dispatch_becomes_uncertain(self):
        self.approve("job-l")
        self.data.mkdir(parents=True)
        (self.data / "state.json").write_text(json.dumps({"job-l": {"status": "dispatching", "at": 1}}))
        self.relay()
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.state()["job-l"]["status"], "uncertain")

    def test_uncertain_dispatch_is_never_retried(self):
        self.approve("job-m")
        self.approve("job-n")
        self.set_fake("mode", "fail")
        self.relay()
        self.set_fake("mode", "ok")
        self.relay()
        self.relay()
        self.assertEqual(len(self.calls()), 2)
        state = self.state()
        self.assertEqual(state["job-m"]["status"], "uncertain")
        self.assertEqual(state["job-n"]["status"], "uncertain")

    def test_response_without_conversation_id_is_uncertain(self):
        self.approve("job-o")
        self.set_fake("mode", "no-id")
        self.relay()
        self.relay()
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.state()["job-o"]["status"], "uncertain")

    def test_nested_conversation_id(self):
        relay = load(RELAY, "relay_under_test")
        self.assertEqual(relay.conversation_id({"a": [{"b": {"conversationId": "c-9"}}]}), "c-9")
        self.assertIsNone(relay.conversation_id({"a": [1, "x", {"b": None}]}))

    # -- when a run counts as finished ----------------------------------------

    def test_unfinished_transcripts_are_not_saved(self):
        self.approve("job-s")
        self.relay()
        cases = {
            "reply not DONE": dict(last_status="PENDING"),
            "tool step running": dict(extra=[{"type": "GENERIC", "status": "RUNNING"}]),
            "tool step after reply": dict(extra=None),
        }
        for name, kwargs in cases.items():
            self.transcript(**kwargs)
            if name == "tool step after reply":
                path = self.home / ".gemini/antigravity/brain/conv-1/.system_generated/logs/transcript_full.jsonl"
                with open(path, "a") as fh:
                    fh.write(json.dumps({"type": "GENERIC", "status": "DONE", "content": "later step"}) + "\n")
            self.relay()
            self.assertEqual(self.state()["job-s"]["status"], "dispatched", name)
            self.assertEqual(self.sender_inbox(), [], name)
        self.transcript()
        self.relay()
        self.assertEqual(self.state()["job-s"]["status"], "reported")

    def test_transcript_still_being_written_is_not_saved(self):
        self.approve("job-t")
        self.relay()
        state = self.state()
        state["job-t"]["at"] = 1  # dispatched long ago, so only the file's own age can hold it back
        (self.data / "state.json").write_text(json.dumps(state))
        self.write_config(min_age_seconds=3600)
        self.transcript()
        self.relay()
        self.assertEqual(self.state()["job-t"]["status"], "dispatched")
        path = self.home / ".gemini/antigravity/brain/conv-1/.system_generated/logs/transcript_full.jsonl"
        os.utime(path, (1, 1))  # quiet since long ago
        self.relay()
        self.assertEqual(self.state()["job-t"]["status"], "reported")

    # -- hardening: directories, config file, conversation ids -----------------

    def test_symlinked_job_folder_is_never_approved(self):
        self.approve("job-u")
        real = self.queue / "job-u"
        moved = self.queue / "job-u-real"
        real.rename(moved)
        os.symlink(moved, real)
        self.relay()
        self.assertEqual(self.calls(), [])

    def test_group_writable_queue_or_job_folder_is_never_approved(self):
        self.approve("job-v")
        os.chmod(self.queue / "job-v", 0o770)
        self.relay()
        self.assertEqual(self.calls(), [])
        os.chmod(self.queue / "job-v", 0o700)
        os.chmod(self.queue, 0o777)
        self.relay()
        self.assertEqual(self.calls(), [])
        os.chmod(self.queue, 0o700)
        self.relay()
        self.assertEqual(len(self.calls()), 1)

    def test_config_file_permissions_are_enforced(self):
        self.stage("job-w", "Brief.")
        os.chmod(self.config_path, 0o660)
        out = self.relay()
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("chmod 600", out.stdout + out.stderr)
        self.write_config(coms_session_id="marker-1")
        os.chmod(self.config_path, 0o644)
        out = self.relay()
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("coms_session_id", out.stdout + out.stderr)
        os.chmod(self.config_path, 0o600)
        self.assertEqual(self.relay().returncode, 0)

    def test_conversation_ids_must_start_with_a_letter_or_digit(self):
        relay = load(RELAY, "relay_conv")
        for bad in ("..", ".hidden", "-x", "", "a/b", "x" * 129):
            self.assertIsNone(relay.CONVERSATION_RE.fullmatch(bad), bad)
        for good in ("conv-1", "example-conversation-0001", "A.b_c-1"):
            self.assertIsNotNone(relay.CONVERSATION_RE.fullmatch(good), good)

    # -- nothing private in the prompt, state or logs ---------------------------

    def test_prompt_names_no_real_folders(self):
        self.approve("job-x")
        self.relay()
        prompt = self.calls()[0][-1]
        for folder in (self.queue, self.data, self.coms, self.home):
            self.assertNotIn(str(folder), prompt)
        self.assertIn("Do not open the relay's queue, data or coms folders.", prompt)

    def test_failure_text_is_not_stored_or_logged(self):
        self.approve("job-y")
        self.set_fake("mode", "fail")
        out = self.relay()
        rec = self.state()["job-y"]
        self.assertEqual(rec["status"], "uncertain")
        self.assertEqual(rec["error"], "agentapi exit 1")
        self.assertNotIn("synthetic failure", json.dumps(self.state()) + out.stdout + out.stderr)

    def test_timeout_error_never_carries_the_command_line(self):
        relay = load(RELAY, "relay_timeout")
        def boom(*a, **k):
            raise subprocess.TimeoutExpired(cmd=["agentapi", "new-conversation", "SECRET PROMPT"], timeout=1)
        original = relay.subprocess.run
        relay.subprocess.run = boom
        try:
            with self.assertRaises(RuntimeError) as ctx:
                relay.agentapi(["new-conversation", "SECRET PROMPT"])
        finally:
            relay.subprocess.run = original
        self.assertNotIn("SECRET", relay.reason(ctx.exception))
        self.assertEqual(relay.reason(OSError("/private/path/x")), "OSError")

    def test_transcript_that_changes_while_read_is_not_taken(self):
        relay = load(RELAY, "relay_race")
        self.transcript()
        cfg = {"transcript_path_template": str(self.home / ".gemini/antigravity/brain/{conversation_id}/.system_generated/logs/transcript_full.jsonl"),
               "min_age_seconds": 0}
        self.assertEqual(relay.final_answer(cfg, "conv-1")[0], "Final answer text.")
        real = os.fstat
        seen = []
        def flaky(fd):
            info = real(fd)
            seen.append(fd)
            if len(seen) % 2 == 0:  # the second look, after the read, finds the file grown
                return os.stat_result((info.st_mode, info.st_ino, info.st_dev, info.st_nlink, info.st_uid,
                                       info.st_gid, info.st_size + 7, info.st_atime, info.st_mtime, info.st_ctime))
            return info
        relay.os.fstat = flaky
        try:
            self.assertEqual(relay.final_answer(cfg, "conv-1"), (None, None))
        finally:
            relay.os.fstat = real

    def test_transcript_replaced_by_another_file_is_not_taken(self):
        relay = load(RELAY, "relay_swap")
        self.transcript()
        path = self.home / ".gemini/antigravity/brain/conv-1/.system_generated/logs/transcript_full.jsonl"
        cfg = {"transcript_path_template": str(self.home / ".gemini/antigravity/brain/{conversation_id}/.system_generated/logs/transcript_full.jsonl"),
               "min_age_seconds": 0}
        real = os.stat
        def swapped(p, *a, **k):
            info = real(p, *a, **k)
            if str(p) == str(path):
                return os.stat_result((info.st_mode, info.st_ino + 1, info.st_dev, info.st_nlink, info.st_uid,
                                       info.st_gid, info.st_size, info.st_atime, info.st_mtime, info.st_ctime))
            return info
        relay.os.stat = swapped
        try:
            self.assertEqual(relay.final_answer(cfg, "conv-1"), (None, None))
        finally:
            relay.os.stat = real

    def test_refused_log_line_has_no_local_path(self):
        import contextlib, io
        relay = load(RELAY, "relay_log")
        cfg = {"queue_dir": str(self.queue), "data_dir": str(self.data)}
        self.queue.mkdir(parents=True)
        self.data.mkdir(parents=True)
        state = {}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            relay.dispatch(cfg, state, "job-z", {"brief_sha256": "x"}, [], lambda text: text)
        self.assertEqual(state["job-z"]["status"], "refused")
        self.assertIn("job-z refused", out.getvalue())
        self.assertNotIn(str(self.queue), out.getvalue())
        self.assertNotIn(str(self.queue), json.dumps(state))

    # -- revocation and the filter pin -----------------------------------------

    def test_cleared_approval_saves_answer_without_a_card(self):
        self.approve("job-p")
        self.relay()
        out = self.run_py(STAGE, "clear", "job-p")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.transcript()
        self.relay()
        rec = self.state()["job-p"]
        self.assertEqual(rec["status"], "answered-revoked")
        self.assertTrue(Path(rec["result"]).exists())
        self.assertEqual(self.sender_inbox(), [])
        self.assertTrue((self.queue / "job-p" / "brief.txt").exists())

    def test_changed_brief_after_dispatch_revokes_the_card(self):
        self.approve("job-q", "First version.")
        self.relay()
        (self.queue / "job-q" / "brief.txt").write_text("Second version.")
        self.transcript()
        self.relay()
        self.assertEqual(self.state()["job-q"]["status"], "answered-revoked")
        self.assertEqual(self.sender_inbox(), [])

    def test_filter_pin_mismatch_refuses_to_run(self):
        self.approve("job-r")
        self.write_config(filter_sha256="f" * 64)
        out = self.relay()
        self.assertEqual(out.returncode, 4)
        self.assertIn("does not match filter_sha256", out.stdout)
        self.assertEqual(self.calls(), [])
        self.assertNotEqual(self.stage("job-s", "Brief.").returncode, 0)


if __name__ == "__main__":
    unittest.main()
