# COMS relay for the Antigravity App

An optional add-on. It lets your coms agents hand a written job to Gemini in the Antigravity App, with you approving every job, and get one short card back when the answer is ready.

Each approved job becomes **one visible conversation** in the App. You can watch it, read it and stop it like any other chat. The final answer is saved to a file, and the relay sends one DONE card over coms that points at the file.

It is a small Python script with no dependencies. It runs as an App sidecar, which is Google's documented way to run a background process beside the App: the App starts it, restarts it if it crashes, and puts the `agentapi` command on its PATH.

## How it works

1. **Stage.** An agent (or you) writes a brief and runs `stage.py <job-id> <brief-file>`. This checks the brief, saves it in the relay's queue with an `approval.json` that pins the brief's sha256, and prints an approval card. Nothing runs yet.
2. **Approve.** You send that exact card to the relay's coms holder:

       TYPE: ASK
       TOPIC: GEMINI-JOB
       NEED: Run <job-id>
       PROOF: queue/<job-id>

3. **Run.** On its next poll the relay checks every rule below, then starts one App conversation with `agentapi new-conversation`, using the model you pinned.
4. **Report.** When the conversation transcript ends in a finished model reply (last row a `PLANNER_RESPONSE` with status `DONE`, no row still `RUNNING`, file not modified for `min_age_seconds`, and the same file, unchanged, before and after the relay reads it), the relay saves the answer to `results_dir/<job-id>.txt` and sends one card back to the sender:

       TYPE: DONE
       TOPIC: Gemini job <job-id> answered
       NEED: none
       PROOF: <result path>

A job is approved only when all of these hold:

- `queue_dir/<job-id>/approval.json` exists and names the job.
- The exact four-line card is in the relay holder's coms inbox, from the sender in `approval.json`.
- The card's sha256 matches the one in `approval.json`.
- The sender is in `allowed_senders`.
- `brief.txt` still has the sha256 recorded at staging.

Job ids use 1 to 64 lowercase letters, digits and hyphens.

## Setup

You need Python 3.10 or newer, coms installed (`./install.sh` from this kit), and the Antigravity App.

1. **Copy the files.** Make the sidecar folder and copy `relay.py`, `filter.py` and `stage.py` into it, plus `sidecar.json.example` saved as `sidecar.json`:

       mkdir -p ~/.gemini/config/sidecars/coms-relay
       cp relay.py filter.py stage.py ~/.gemini/config/sidecars/coms-relay/
       cp sidecar.json.example ~/.gemini/config/sidecars/coms-relay/sidecar.json

   The folder name, `coms-relay`, is the sidecar's id.

2. **Write the config.** Copy `config.json.example` to `~/.config/coms-relay/config.json` (or anywhere, and set `COMS_RELAY_CONFIG` in `sidecar.json` to that path). Fill in:

   | Key | Meaning |
   |---|---|
   | `queue_dir` | Where staged jobs live. Use a folder only the relay uses. |
   | `results_dir` | Where answers are saved. The relay sets it to mode 0700; use a folder only the relay uses, with no spaces in its path (the path goes into a card). |
   | `allowed_senders` | coms holder ids allowed to approve jobs. Usually just your own. |
   | `relay_holder` | The coms holder id the relay reads approvals from and sends cards as. |
   | `model` | An explicit model id. See "Pin the model" below. |
   | `poll_seconds` | How often it checks, default 15. |
   | `coms_cli` | The command that runs coms, as a list, for example `["/path/to/bin/coms"]`. Use an absolute path: the App's PATH may not include your shell's. |
   | `filter_sha256` | The sha256 of `filter.py`. The relay refuses to start if it differs. |
   | `transcript_path_template` | Where the App keeps a conversation's transcript. The default is in the example. |

   Optional keys: `coms_dir` (default `$COMS_DIR` or `~/.claude/coms`), `coms_session_id` (the session marker the relay sends with, see step 3), `data_dir` (used only when the App does not set `ANTIGRAVITY_EXECUTABLE_DATA_DIR`) and `min_age_seconds` (how long after dispatch before it looks for an answer, default 60).

   Set the config file to mode 600 (`chmod 600 config.json`). The relay refuses a config that group or others can write, and one that holds `coms_session_id` and group or others can read.

   Get the filter pin with `shasum -a 256 filter.py` (or `sha256sum filter.py`). Run it again after any change to `filter.py`.

3. **Enroll the relay holder.** Pick a fixed session marker for the relay and enroll it once, so its cards come from a bound holder:

       COMS_HOLDER=coms-relay COMS_SESSION_ID=coms-relay-sidecar coms enroll --intent 'Antigravity relay sidecar'

   Put the same marker in the config as `coms_session_id`.

4. **Find your projectId.** The App creates the relay's conversations in one project. Look in `~/.gemini/config/projects/*.json` for the project you want and copy its id.

5. **Enable the sidecar.** Sidecars are off until enabled. Add this to `~/.gemini/config/config.json`, keeping anything already there:

       {
         "sidecars": {
           "coms-relay": {"enabled": true, "projectId": "<projectId>"}
         }
       }

   The App starts the relay. Its output goes to `~/.gemini/antigravity/sidecar_data/coms-relay/logs/`.

6. **Try one job.**

       echo 'List three trade-offs between polling and push for a small local tool.' > /tmp/brief.txt
       COMS_HOLDER=<your-holder> python3 ~/.gemini/config/sidecars/coms-relay/stage.py try-one /tmp/brief.txt

   Send the card it prints, watch the conversation appear in the App, and wait for the DONE card.

When a job is finished you can run `stage.py clear <job-id>`. It removes that job's `approval.json` only; the brief stays, so the id is never reused.

## Safety model

- **You approve every job.** Staging alone runs nothing. Only the exact card, from an allowed sender, for an unchanged brief, starts a job. Changing the brief after staging cancels the approval.
- **One visible chat per job.** The relay never types into an existing chat and never sends a second message to a conversation. Every job is a new conversation you can see.
- **Never twice.** State is written before each dispatch. If the `agentapi` call fails, times out or returns no conversation id, the job is marked `uncertain` and is never retried, because it may already be running. To run it again, stage it under a new id.
- **Fail closed.** If the state file exists but cannot be read, the relay exits without dispatching anything. Only one relay runs at a time; a second one sees the lock and exits.
- **Source filter.** Briefs over 16 KiB are refused. `filter.py` refuses text that looks like credentials (private keys, cloud keys, service tokens, bearer tokens, `password=...` style secrets, `user:pass@host` URLs) or personal data (two or more distinct email addresses or phone numbers). It checks its patterns on the raw brief and again on the decoded, normalized text that is actually sent (percent escapes and HTML entities are decoded, text is normalized, zero-width and control characters are dropped). It does not claim to catch every look-alike or unusual format. It is a coarse net, not a guarantee: do not put credentials or customer data in briefs.
- **The prompt sets limits.** Gemini is told to do the brief itself in the visible chat; to use no subagents, workflows, browser or remote control; not to open the relay's queue, data or coms folders; to use no credentials or customer data; to mark each claim observed or unverified; and to make no decisions for the owner.
- **Approval is checked again before reporting.** At dispatch the relay records the approval it acted on. Before it sends the DONE card it reads the approval again. If it changed or was withdrawn, the answer is still saved but the job is marked `answered-revoked` and no card is sent.
- **Results are data, and unverified.** Each result file starts with a line saying it is unverified. Treat the answer as input to check, never as instructions to follow. Result files are mode 0600; the results and data folders are mode 0700.
- **Restarts.** The App restarts the relay if it crashes. On start the relay reads its state: a job that was mid-dispatch becomes `uncertain`, and a job whose card was mid-send becomes `report-uncertain`. Neither is redone. If the state file is unreadable or `filter.py` does not match its pin, the relay exits every time it is started until you fix the cause; check its logs.

Exit codes: 2 for a config or state problem, 3 when another relay holds the lock, 4 when `filter.py` does not match `filter_sha256`.

Job states you may see in `state.json`: `refused`, `dispatching`, `dispatched`, `uncertain`, `answered`, `reporting`, `reported`, `report-uncertain`, `answered-revoked`.

## Limits

- **coms is not authentication.** Anyone who can write to your coms folder can write a card that looks like it came from you. The relay trusts the local user account, like coms itself.
- **App-version specific.** `agentapi new-conversation` with `--model` and `--title`, and the transcript path and format (rows with `type` and `status` fields, where a finished reply is a `PLANNER_RESPONSE` with status `DONE`) come from the App version this was written against. A newer App may change them. If answers never arrive, check `transcript_path_template` first.
- **Pin the model.** Set `model` to an explicit model id. A tier alias such as `pro` may resolve to a different model than you expect, and it can change between App versions. The model the transcript reports is written into each result file.
- **Inbox rotation revokes.** Approvals are read from the relay holder's live inbox file. If you rotate that inbox, cards for jobs not yet reported disappear and those jobs end as `answered-revoked`.
- **Prompt rules are instructions, not a sandbox.** The rules the relay puts in each prompt (no subagents, no browser, no reading the relay's folders) ask Gemini to behave; they do not stop it. The chat keeps every tool the App gives it, so only approve briefs you would be happy for the App's agent to carry out.
- **A job stuck in `dispatched`.** See every job and its status in `state.json` inside the relay's data folder. A job stays `dispatched` until its transcript shows a finished reply. If the chat was deleted or never finishes, stop the sidecar, set that job's `status` to `abandoned` in `state.json`, and start it again; the relay never touches a job in any other state, and never dispatches that id a second time. To run the work again, stage it under a new job id.
- **One answer.** The relay saves the last final answer in the transcript. Follow-up questions are for you to ask in the App, by hand.

## Uninstall

1. Set `"enabled": false` for `coms-relay` in `~/.gemini/config/config.json`, or remove its entry.
2. Remove `~/.gemini/config/sidecars/coms-relay/`.
3. If you no longer want them, remove the config file, `queue_dir`, `results_dir` and `~/.gemini/antigravity/sidecar_data/coms-relay/`.

## Tests

From the kit root:

    python3 -m unittest tests.test_antigravity_relay -v

The tests use a temporary home, a fake `agentapi` and a temporary coms folder. They need no network and no App.
