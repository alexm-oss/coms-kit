#!/usr/bin/env python3
"""Stage a job for the COMS relay, or clear a finished job's approval.

  stage.py <job-id> <brief-file> [--sender HOLDER]
      Checks the id, the 16 KiB cap and the source filter, writes
      queue_dir/<job-id>/brief.txt and approval.json (an existing id is refused),
      then prints the exact approval card and the coms command that sends it.
      The sender defaults to $COMS_HOLDER and must be in allowed_senders.

  stage.py clear <job-id>
      Removes that job's approval.json only. The brief stays, so the id is never reused.

Staging alone runs nothing: the relay dispatches a job only after the sender's card
reaches the relay holder's coms inbox.
"""
import argparse
import json
import os
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relay  # noqa: E402


def fail(message):
    print("stage: " + message, file=sys.stderr)
    return 2


def stage(cfg, job, brief_file, sender):
    if not relay.JOB_RE.fullmatch(job) or job == "clear":
        return fail("job id must match ^[a-z0-9-]{1,64}$ (and not be 'clear')")
    if sender not in cfg["allowed_senders"]:
        return fail("sender %r is not in allowed_senders; pass --sender or set COMS_HOLDER" % sender)
    try:
        findings, normalize = relay.load_filter(cfg)
    except (relay.ConfigError, OSError, SyntaxError, KeyError) as exc:
        return fail(str(exc))
    try:
        with open(brief_file, "rb") as fh:
            raw = fh.read(relay.MAX_BRIEF + 1)
        relay.check_brief(raw, findings, normalize)
    except OSError as exc:
        return fail("cannot read brief: %s" % exc)
    except relay.Refused as exc:
        return fail("brief refused: %s" % exc)
    queue = relay.private_dir(cfg["queue_dir"])
    folder = os.path.join(queue, job)
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        return fail("job %s already exists; use a new id" % job)
    card = relay.card_text(job)
    relay.write_private(os.path.join(folder, "brief.txt"), raw)
    spec = {"job": job, "sender": sender, "brief_sha256": relay.sha(raw), "card_sha256": relay.sha(card.encode())}
    relay.write_private(os.path.join(folder, "approval.json"), json.dumps(spec, indent=1, sort_keys=True))
    print("Staged job %s. Nothing runs until %s sends this exact card to %s:\n" % (job, sender, cfg["relay_holder"]))
    print(card + "\n")
    print("Command (as COMS_HOLDER=%s):\n" % sender)
    print("coms msg %s %s" % (shlex.quote(cfg["relay_holder"]), "'" + card + "'"))
    return 0


def clear(cfg, job):
    if not relay.JOB_RE.fullmatch(job):
        return fail("job id must match ^[a-z0-9-]{1,64}$")
    path = os.path.join(cfg["queue_dir"], job, "approval.json")
    try:
        os.remove(path)
    except FileNotFoundError:
        return fail("job %s has no approval to clear" % job)
    print("Cleared the approval for job %s. Its brief stays; the id cannot be staged again." % job)
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description="Stage or clear a COMS relay job")
    parser.add_argument("--config", help="config file (default: $COMS_RELAY_CONFIG or %s)" % relay.DEFAULT_CONFIG)
    if argv[:1] == ["clear"]:
        parser.add_argument("action")
        parser.add_argument("job")
    else:
        parser.add_argument("job")
        parser.add_argument("brief_file")
        parser.add_argument("--sender", default=os.environ.get("COMS_HOLDER", "").strip())
    args = parser.parse_args(argv)
    try:
        cfg = relay.load_config(args.config)
    except relay.ConfigError as exc:
        return fail(str(exc))
    if argv[:1] == ["clear"]:
        return clear(cfg, args.job)
    return stage(cfg, args.job, args.brief_file, args.sender)


if __name__ == "__main__":
    sys.exit(main())
