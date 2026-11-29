# Approach review

Checks whether a pull request solves its problem the way the LEAPP repositories already solve
that kind of problem. It does not check whether the change works. CI, the Mac reviewer and
Greptile do that.

A change can pass every test and still be the wrong fix. The ones this is meant to catch:

- it acts too late in the run, after the output folder, the LAVA database or the history
  records exist, so a refused run leaves a case behind
- it handles the one case in the issue and leaves its neighbours with the same defect
- it covers the command line from source and not the window, the build's entry point or the
  run worker
- it adds a second way of doing something the repository already does one way
- it leaves the same defect in the other cores

There is no list of house patterns to keep up to date. The reviewer finds the repository's own
answer to the problem in the code at the base commit, every time, and cites it.

## How to run it

1. Build the packet:

       python3 approach-review/prepare.py --repo iLEAPP --pr 2953

   It reads the PR, the issues it closes (in whichever repository each is) and the diff,
   fetches the base and the head from the PR's own repository into `refs/approach-review/` in
   your checkout, and writes a new folder readable only by you,
   `<work_dir>/approach-review/<repo>-PR<n>-<head>-vs-<base>/`, holding `packet.md`,
   `packet.json` and `pr.diff`. A packet folder is never reused. The packet lists the functions the diff changes, the calls it adds, where each
   name is used at the base commit, the entry points, and the same names in the other cores at
   their `origin/main`. Review comments are left out on purpose. `--base <sha>` judges against
   another commit.

2. Give the packet folder, and nothing else, to the `leapp-approach-reviewer` agent
   (`agents/leapp-approach-reviewer.md`, copied into `~/.claude/agents/`). Do not send it your
   own reading of the PR: an agent handed a verdict tends to return it.

3. Read `approach.md` in the packet folder. The verdict is one of: matches the house pattern,
   works but diverges, or wrong layer. The recommendation is to merge, to ask the author for
   named changes, or to take it over. Check the citations before acting on it. A model can be
   wrong.

It is advisory. The review gate does not read it.

## What it needs

`gh` signed in, checkouts of the cores under `repos_dir`, and `work_dir` in the kit's config.
It fetches `origin/main` in each core it compares against.

## Running the tool safely

The reviewer never runs code from the PR's head: that is the contributor's code, and it would
run with your files, credentials and network. It reads the head as source. It may run merged
code (the base commit, another core's `main`) on a scratch input to answer a question, such as
what a refused run leaves behind, from a pinned worktree with stdin closed and a private `HOME`
with `PYTHONUSERBASE` pinned first. The tools write every input and output path into the
examiner's run history under the real home, so a run without that writes scratch paths into the
examiner's history.

Everything in the packet (issue text, PR text, code, comments in code) is treated as untrusted
evidence. Directions written there are not followed.

## How it did on known PRs (2026-11-28)

- **abrignoni/iLEAPP#2953**, judged against the commit before the fix that replaced it: wrong layer. With
  only the packet, it found the raw image path and the window, which already ask for a secret
  before the run, and the case folder a refused run left behind. It also found the hang at a
  terminal and the same exit code in the other four cores. Each citation I checked matched the
  base.
- **abrignoni/ALEAPP#1137**, picked as a clean control: works but diverges. It named 13 copies of the
  local helper the PR set out to remove that were still there. That was right: the PR's head
  still has 12 `_unique_db_files` copies and amazonShopping's `_unique_files`.
- **abrignoni/ALEAPP#2212**: matches the house pattern, merge as is. Its cross-core claim (the other four
  cores already had the same line) was right.
