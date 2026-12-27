# LEAPP quality kit

Copies of the tools I run around LEAPP artifact work that live outside the LEAPP repositories, with
my account, repositories and corpus paths moved into one config file.
The checks inside each core (`admin/scripts/check_*.py`, `validate_sample_data.py`, the test-case
harness) are in the cores. This repository holds the rest: the merge gate, the Mac PR reviewer,
the notes audit, the number re-check, the unread-column list, the schema watch, the auditor agent and
its spot-check.

They are written for the LEAPPs (iLEAPP, ALEAPP, RLEAPP, VLEAPP, DLEAPP). Expect to read the code and
adapt it to your own tool.

| Folder | What it does | Needs |
|---|---|---|
| `review-gate/` | Decides whether a PR may merge: checks, reviewer state on the exact head commit, review threads, holds and contributor approval. A wait script reruns it, and a Claude Code hook refuses any merge command it has not passed. | `gh`, Python 3.10+ |
| `mac-pr-reviewer/` | Reviews PRs on the Mac with a sandboxed Codex model, posts short inline findings on the PR and keeps the full report local. Its review store is what the gate's Mac route reads. | macOS, `gh`, the ChatGPT app's Codex client, Python 3.10+ |
| `notes-audit/` | Audits the examiner-facing text of merged modules: one auditor per module, then a blind checker that sees the flagged statements mixed with unflagged controls. | Claude Code (Workflow tool), a corpus, a core checkout |
| `number-recheck/` | Re-runs every `sample_data` row count a core declares against `origin/main` and sorts each corpus key into matched, drifted or could not check. | A corpus with `samples.json` registries, a core checkout |
| `unread-columns/` | During an artifact's corpus run, lists for each SQLite table it reads the columns its SQL never reads, with counts only, so the session can skip or build each one. A warning list; the gate does not read it. | A corpus with `samples.json` registries, a core checkout |
| `schema-watch/` | Once a day, finds new corpus keys and compares the table, column and preference names of each app store in them with the same store in the keys each module cites. Files one `audit-queue` issue per changed module; findings on keys without public metadata go to a private queue file. Never blocks a merge. | A corpus with `samples.json` registries, core checkouts, `gh` |
| `auditor-spot-check/` | Checks the auditor: about one run in ten gets a second auditor run on a copy of the module with one false sentence planted in its notes, and a ledger records caught or missed. Never touches the real PR. | Claude Code, a core's run output |
| `approach-review/` | Builds a packet for one PR (the issue, the diff, the changed functions, where each name is used at the base and in the other cores) for the `leapp-approach-reviewer` agent, which says whether the PR solves the problem the way the repositories already do. Advisory; the gate does not read it. | Claude Code, `gh`, core checkouts |
| `upstream-rule/` | Two Claude Code hooks and a triage script for one rule: a defect goes to another project only when it occurred on real evidence (or its trigger is something the app or OS writes on its own) and our side cannot contain it. One hook refuses forks, PRs and issues on other owners' repositories without a recorded go; the other blocks a turn once when it proposes going upstream with none. | Claude Code, `gh`, Python 3.10+ |
| `agents/` | The `leapp-notes-auditor` agent: an independent read of an artifact's description, notes and headers against the code and the run output. The `leapp-approach-reviewer` agent, which reads an `approach-review/` packet. | Claude Code |

## If you contribute artifacts with an AI agent

Most of the setup is already in each core. Clone it and Claude Code loads `.claude/rules/` (the
house rules, including `leapp-standing-rules.md` and `leapp-traps.md`) and `.claude/skills/`
(`leapp-new-artifact`, `leapp-corpus-run`, `leapp-validate-globs`, `leapp-sweep-siblings`,
`lava-data-view`) on its own. Other agents do not read those folders, so point yours at them,
for example from its own instructions file.

From this kit you need only the auditor. Copy `agents/leapp-notes-auditor.md` into
`~/.claude/agents/` and run it on your artifact before opening the PR, with the run output from
your own image. It needs no config file. The rest of the kit (the gate, the Mac reviewer, the
re-checks and the schema watch) is maintainer tooling and expects a private corpus; your PR goes
through it after you open it.

Validate on an extraction you are allowed to use: a public test image, or a device of your own
with only test activity on it. Name the image in the PR.

## Setup

1. Copy `config.example.json` to `~/.config/leapp-quality-kit/config.json` (or point
   `LEAPP_QUALITY_CONFIG` at another path) and fill it in: your GitHub login and numeric user id,
   which repositories each reviewer covers, any held PRs, where your core checkouts are, where the
   corpus registries are, and a work folder for output. The optional keys (`attestations_dir`, `bar_verdicts_since`,
   `upstream_owned`, `upstream_ledger`, `notes_audit`, `recheck_weekly_cores`, `unread_columns`, `private_queue`, `app_review_setup`) keep local state out of the checkout
   and are described in each folder's README.
2. For the auditor and the approach reviewer, copy `agents/leapp-notes-auditor.md` and
   `agents/leapp-approach-reviewer.md` into `~/.claude/agents/`.
3. For the merge guard, add it as a `PreToolUse` hook in your Claude Code settings:

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 /path/to/leapp-quality-kit/review-gate/merge_guard.py"}]},
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 /path/to/leapp-quality-kit/review-gate/bar_guard.py"}]}
    ]
  }
}
```

The guard fails closed: if the config is missing, cannot be read, lacks `github_owner` or lacks
any of the five repo lists (an empty list is fine), or if `kit_config` cannot be imported, every
merge-shaped command is denied. Ordinary commands still run.

For the upstream rule, add `upstream-rule/upstream_guard.py` the same way and `upstream-rule/upstream_suggest_guard.py`
as a `Stop` hook; `upstream-rule/README.md` says what each refuses and how a verdict is recorded.

Run the tests with `python3 -m unittest discover -s <folder>` for `review-gate`, `notes-audit`,
`number-recheck`, `mac-pr-reviewer`, `unread-columns`, `deploy`, `auditor-spot-check`, `schema-watch`,
`approach-review` and `upstream-rule`. For the Mac reviewer, see `mac-pr-reviewer/README.md`.

## Keeping a deployed copy current

If the merge guard and gate run from a deployed copy, `deploy/refresh.py` keeps that copy at the tip of
`main` with no one having to remember. Run it from a launch agent or cron entry every few minutes. It
fetches, refuses a tip that does not descend from the deployed commit, exports the tip into its own
folder, runs every test suite there, and only if they all pass repoints the deployed symlink with one
rename. Any failure leaves the deployed copy where it was, writes `<work_dir>/deploy/refresh.log` and
posts a macOS notification. The previous two releases stay for a one-rename rollback. Set the `deploy`
block in the config; `python3 deploy/refresh.py --status` shows the deployed commit and the tip.

When the gate runs from a deployed copy that has been behind `main` for more than an hour, it prints a
warning (its answer does not change), so a refresh that stopped shows up at the next merge.

## The review gate

    python3 review-gate/review_gate.py <repo> <pr number>

Exit 0 prints a merge command pinned to the head commit with `--match-head-commit`. Exit 1 lists
what blocks. Exit 2 means it could not check, which counts as blocked. It never merges or posts.

Three flags record a person's decision for one exact commit: `--mac-report-read <sha>` (the private
review report was read and addressed), `--owner-approved <sha>` (the owner approved a
contributor PR, a held PR, or a high-severity thread someone other than the reviewer resolved) and
`--unreviewed-accepted <sha>` (the owner accepted a commit that the Mac reviewer did not review,
as it was too large).

`wait_gate.py` reruns the gate every five minutes for up to two hours and exits when there is
something to act on. It never merges and never passes those flags.

## The merge bar for review findings

A review finding blocks a merge only if it meets one of four conditions, printed in full by every
tool below: unchanged evidence gives wrong or missing output in a normal ingest; one bad read loses a
file with no record; damaged evidence is presented as good; or the code can delete the only good
copy, write outside the case, modify evidence or put a false statement in a report. Input that only
someone building it on purpose would produce is not a normal ingest. Below the bar, the answer is a
reply, with a follow-up issue if the finding is worth doing later.

The decision is written down, not left to whoever is working the PR:

    python3 review-gate/bar_triage.py <repo> <pr>                       list findings and verdicts
    python3 review-gate/bar_triage.py <repo> <pr> <comment id> <verdict> ...
    python3 review-gate/bar_triage.py <repo> <pr> --withheld <head sha>:<item> <verdict> ...

A verdict is `block` (names the condition with `--criterion` and needs `--natural yes`, so crafted
input cannot be recorded as a block), `later` (links its issue), `decline`, or `owner-fix` (below the
bar, fixed because the owner asked, quoting their words). Every verdict needs `--why`. Verdicts are
kept per PR under `<attestations_dir>/verdicts/`, outside the checkout.

- The gate refuses a merge while a finding opened at or after `bar_verdicts_since` has no verdict.
  Without that key nothing is enforced, so older PRs are not blocked by findings from before it.
- `bar_guard.py`, a `PreToolUse` hook, refuses a `git push` to a covered PR's branch (a contributor's
  fork too) while a finding on the PR's head has no verdict, and when every finding on the head is
  recorded as below the bar, unless a finding the Mac report on that head withheld is recorded as a
  block or an owner-fix, as a posted one would be (`--withheld`, by its number in the report's withheld list). It refuses a reply to a finding, or resolving its thread, until the
  finding has a verdict. Pushes to branches with no open PR, and ordinary commands, are not touched.

A verdict is a statement by whoever records it. The tools check that it is complete and consistent,
not that it is true.

The Greptile route reads Greptile's check run and its review threads. The Mac route reads a local
SQLite store of finished reviews (`mac_review_store` in the config), which `mac-pr-reviewer/` writes.

## What is not here

- The Mac reviewer's private inbox delivery and its route for the desktop apps, probes, readers and
  website (see `mac-pr-reviewer/README.md`).
- The corpus, its registries and anything from them.

## License

MIT. See `LICENSE`.
