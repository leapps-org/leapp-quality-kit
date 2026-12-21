# Upstream rule

One rule, enforced by two Claude Code hooks:

> Contain it on our side first. A defect goes to another project (a fix, an issue, a PR, a pin move)
> only when (1) it occurred on real evidence, or its trigger is something the app or OS writes on its
> own, and (2) our side cannot contain it to the affected record. The exceptions: the owner asks in
> their own words, or a pin move that is happening anyway needs the fix. Otherwise guard it on our side,
> write the upstream defect and its fix into our own issue or PR, and stop.

A value built by hand, fuzzed or damaged does not meet (1). "Cannot contain it" means the data is lost
inside the library before our code sees it, or any guard of ours would also drop good rows.

## Recording a decision

    python3 upstream-rule/upstream_triage.py                       list the verdicts
    python3 upstream-rule/upstream_triage.py <owner/repo> go \
        --seen <corpus key or case, or none> --writer-produced yes|no \
        --local-guard "impossible: <why>" --why "..."
    python3 upstream-rule/upstream_triage.py <owner/repo> go --owner-said "<the owner's words>" --why "..."
    python3 upstream-rule/upstream_triage.py <owner/repo> go --pin-move <our PR URL> --why "..."
    python3 upstream-rule/upstream_triage.py <owner/repo> hold --why "..."

It refuses go unless (1) and (2) hold, or the owner said so, or `--pin-move` names a PR in one of our
repositories. A hold records the decision to keep it on our side. Each verdict is a statement by
whoever records it: write what is true.

## The hooks

`upstream_guard.py` (PreToolUse, matcher `Bash`):

- Refuses `gh repo fork`, `gh pr create`, `gh issue create`, gh api or curl POSTs to `pulls`, `issues`
  or `forks`, and gh api graphql `createPullRequest` or `createIssue` on any repository whose owner is
  not ours, unless that repository has a go from the last 14 days.
- With no `--repo`, it picks the target the way gh does: the `gh repo set-default` remote, else the
  first of `upstream`, `github`, `origin`, then the rest; then that repository's parent when it is a
  fork. When it cannot tell, it refuses and asks for `--repo`. A repository given in a variable is
  resolved from a plain assignment or a `for` loop in the same command; otherwise it is refused.
- Refuses text we publish with gh that proposes going upstream (pr and issue create, comment, edit,
  review, close `--comment`, pr merge `--body`, gh api `body` and `title` fields), on any repository,
  unless a verdict of either kind was recorded in the last 6 hours. For a body read from stdin it reads
  the heredoc or the `<` file in the command; it cannot see what another program pipes in.
- Reads shell scripts the command runs by path. A heredoc fed to a program (python3, node, jq and the
  like) is that program's text and is not read as commands.
- Without a readable config it refuses commands that reach GitHub and lets every other command run.

`upstream_suggest_guard.py` (Stop): blocks a turn once when its closing text, a wrap_up question or
button, or an AskUserQuestion proposes going upstream and no go covers it: a go for each other
project's repository the sentence names, or any go in the last 6 hours when it names none. A hold never
clears a proposal. It matches wording, so it can misfire, and it blocks once and never loops.

Neither can see a browser, another agent's tools, gh called from inside a program, or a script built at
run time.

## Config

Ours are `github_owner`, every owner in `repo_owners`, and the optional `upstream_owned` list. The
ledger is `~/.config/leapp-quality-kit/upstream_verdicts.jsonl`, or `upstream_ledger` when set.

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 /path/to/leapp-quality-kit/upstream-rule/upstream_guard.py"}]}
    ],
    "Stop": [
      {"hooks": [{"type": "command", "command": "python3 /path/to/leapp-quality-kit/upstream-rule/upstream_suggest_guard.py"}]}
    ]
  }
}
```

Tests: `python3 -m unittest discover -s upstream-rule`.
