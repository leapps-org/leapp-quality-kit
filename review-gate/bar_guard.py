#!/usr/bin/env python3
"""Claude Code PreToolUse hook: a push or a thread reply on a covered PR goes through the merge bar first.

- A git push to a covered PR's branch, the contributor's fork included, is refused while a review finding
  raised on the PR's head has no bar verdict, and when every finding on the head is recorded as below the
  bar: the answer to those is a reply, not a push.
- A reply to a finding (gh api .../pulls/<n>/comments/<id>/replies) or resolving its thread
  (resolveReviewThread) is refused while that finding has no verdict.

Verdicts are recorded with bar_triage.py. Commands that do neither are not touched, and nothing here
reads the session's context: the rule is in this file and the ledger is on disk.
"""
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
try:
    import bar  # noqa: E402
    import kit_config  # noqa: E402
    import merge_guard as mg  # noqa: E402
    import review_gate as gate  # noqa: E402
    IMPORT_ERROR = None
except Exception as error:  # pylint: disable=broad-exception-caught
    IMPORT_ERROR = error

TRIGGERS = ('push', '/replies', 'resolvereviewthread')
PUSH = re.compile(r'(?:^\s*|[;&|(\n]\s*|\b(?:then|do|else)\s+|\$\(\s*)(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*'
                  r'(?:\S*/)?git\s+((?:-C\s+\S+\s+|-c\s+\S+\s+)*)push\b([^\n;&|)]*)', re.M)
REPLY = re.compile(r'repos/([^/\s"\']+)/([^/\s"\']+)/pulls/(\d+)/comments/(\d+)/replies')
RESOLVE = re.compile(r'resolveReviewThread\s*\(\s*input\s*:\s*\{\s*threadId\s*:\s*\\?"([^"\\\s]+)\\?"')
THREAD_VAR = re.compile(r'-[fF]\s+["\']?threadId=([A-Za-z0-9_-]+)')
GITHUB = re.compile(r'github\.com[/:]([A-Za-z0-9][A-Za-z0-9._-]*)/([A-Za-z0-9._-]+?)(?:\.git)?/?$', re.I)
VALUE_OPTIONS = {'-o', '--push-option', '--repo', '--receive-pack', '--exec'}
NODE_QUERY = '''query($id:ID!){node(id:$id){... on PullRequestReviewThread{pullRequest{number
repository{name owner{login}}}}}}'''


def deny(reason):
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                              'permissionDecisionReason': reason}}))
    return 0


def git(directory, *args):
    done = subprocess.run(['git', '-C', directory or '.', *args], stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=10, check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def covered(name):
    """The covered repo's spelling for a name, whoever owns the copy (a fork carries the same name)."""
    return {repo.lower(): repo for repo in gate.KNOWN_REPOS}.get(name.lower())


def push_targets(options, rest, directory):
    """(fork owner, repo name, branch) for each branch the push updates. None for an unreadable push."""
    try:
        tokens = shlex.split(rest)
    except ValueError:
        return None
    workdir = directory
    found = re.search(r'-C\s+(\S+)', options or '')
    if found:
        path = os.path.expanduser(found[1].strip('"\''))
        workdir = path if os.path.isabs(path) else os.path.join(directory or '.', path)
    positional, skip, deleting = [], False, False
    for token in tokens:
        if skip:
            skip = False
        elif token in VALUE_OPTIONS:
            skip = True
        elif token in ('-d', '--delete'):
            deleting = True
        elif token in ('--all', '--mirror', '--tags'):
            return None
        elif not token.startswith('-'):
            positional.append(token)
    if deleting:
        return []
    # With no refspec, git picks the destination from its push configuration; @{push} is that answer.
    pushed = git(workdir, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{push}') if len(positional) < 2 else None
    push_remote, _, push_branch = (pushed or '').partition('/')
    remote = positional[0] if positional else (push_remote or 'origin')
    url = remote if GITHUB.search(remote) else git(workdir, 'remote', 'get-url', remote)
    if '$' in remote or url is None:
        return None
    match = GITHUB.search(url)
    if not match or covered(match[2]) is None:
        return []
    if positional[1:]:
        specs = positional[1:]
    elif push_branch and push_remote == remote:
        specs = [f'HEAD:{push_branch}']
    else:
        specs = [git(workdir, 'branch', '--show-current') or '']
    targets = []
    for spec in specs:
        spec = spec.lstrip('+')
        if '$' in spec or not spec:
            return None
        source, _, dest = spec.partition(':')
        if _ and not source:
            continue  # :branch deletes it
        branch = dest or source
        if branch == 'HEAD':
            branch = git(workdir, 'branch', '--show-current') or ''
        branch = branch.removeprefix('refs/heads/')
        if not branch or branch.startswith('refs/'):
            continue
        targets.append((match[1], covered(match[2]), branch))
    return targets


def open_prs(fork_owner, repo, branch):
    """Every open PR whose head is that branch: one branch can be the head of PRs into several bases."""
    owner = gate.owner_for(repo)
    head = urllib.parse.quote(f'{fork_owner}:{branch}', safe='')
    return gate.gh('api', f'repos/{owner}/{repo}/pulls?state=open&per_page=100&head={head}')


def check_push(options, rest, directory):
    targets = push_targets(options, rest, directory)
    if targets is None:
        return None if not (mentions_covered(rest) or origin_covered(options, directory)) else (
            'This push could not be read, so the bar guard cannot tell which PR it updates. Name the remote and '
            'the branch literally.')
    for fork_owner, repo, branch in targets:
        for pr in open_prs(fork_owner, repo, branch):
            number, head = pr['number'], pr['head']['sha']
            threads = gate.read_threads(repo, number)
            problem = bar.push_problem(threads, bar.load(gate.ATTESTATIONS, repo, number), head, repo, number)
            if problem:
                return problem
    return None


def origin_covered(options, directory):
    found = re.search(r'-C\s+(\S+)', options or '')
    workdir = os.path.expanduser(found[1].strip('"\'')) if found else directory
    url = git(workdir, 'remote', 'get-url', 'origin') or ''
    match = GITHUB.search(url)
    return bool(match and covered(match[2]))


def mentions_covered(text):
    lowered = text.lower()
    return any(f'/{repo.lower()}' in lowered for repo in gate.KNOWN_REPOS)


def finding_problem(repo, number, test):
    threads = gate.read_threads(repo, number)
    thread = next((t for t in threads if test(t)), None)
    if thread is None or not bar.is_finding(thread):
        return None
    if bar.finding_id(thread) in bar.load(gate.ATTESTATIONS, repo, number):
        return None
    return (f'The finding at {bar.where(thread)} on {repo} #{number} has no bar verdict. Record one first: '
            f'bar_triage.py {repo} {number} {bar.finding_id(thread)} <verdict> ...\n{bar.BAR}')


def check_reply(match):
    repo = covered(match[2])
    if repo is None or match[1].lower() != gate.owner_for(repo).lower():
        return None
    comment = match[4]
    return finding_problem(repo, int(match[3]), lambda t: any(
        str(c.get('databaseId')) == comment for c in (t.get('comments') or {}).get('nodes') or []))


def check_resolve(thread_id):
    data = gate.gh('api', 'graphql', '-f', f'query={NODE_QUERY}', '-F', f'id={thread_id}')
    node = ((data.get('data') or {}).get('node') or {}).get('pullRequest')
    if not node:
        return None
    repo = covered(node['repository']['name'])
    if repo is None or node['repository']['owner']['login'].lower() != gate.owner_for(repo).lower():
        return None
    return finding_problem(repo, node['number'], lambda t: t.get('id') == thread_id)


def check_text(text, directory):
    for match in PUSH.finditer(text):
        problem = check_push(match.group(1), match.group(2), directory)
        if problem:
            return problem
    for match in REPLY.finditer(text):
        problem = check_reply(match)
        if problem:
            return problem
    resolving = 'resolvereviewthread' in text.lower()
    ids = (set(RESOLVE.findall(text)) | set(THREAD_VAR.findall(text))) if resolving else set()
    if resolving and not ids:
        return ('This resolveReviewThread call does not name its thread literally, so the bar guard cannot check '
                'it. Put the thread id in the mutation or pass it as -f threadId=<id>.')
    for thread_id in ids:
        problem = check_resolve(thread_id)
        if problem:
            return problem
    return None


def check_command(command, cwd):
    joined = command.replace('\\\n', ' ')
    directory = mg.directory_for(joined, cwd)
    problem = check_text(joined, directory)
    if problem:
        return problem
    for script in {m.group(1) for m in mg.SCRIPT.finditer(joined)}:
        text = mg.script_text(script, cwd).replace('\\\n', ' ')
        if text and any(word in text.lower() for word in TRIGGERS):
            problem = check_text(text, directory)
            if problem:
                return problem
    return None


def script_has_trigger(command, cwd):
    """Whether a script the command runs pushes, replies or resolves, so a failed check there also denies."""
    try:
        joined = command.replace('\\\n', ' ')
        return any(any(word in mg.script_text(m.group(1), cwd).lower() for word in TRIGGERS)
                   for m in mg.SCRIPT.finditer(joined))
    except Exception:  # pylint: disable=broad-exception-caught
        return True


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    if payload.get('tool_name') != 'Bash':
        return 0
    command = str((payload.get('tool_input') or {}).get('command', ''))
    lowered = command.lower()
    may_matter = any(word in lowered for word in TRIGGERS) or ('.py' in lowered or '.sh' in lowered)
    if not may_matter:
        return 0
    if IMPORT_ERROR is not None:
        if any(word in lowered for word in TRIGGERS):
            return deny(f'The bar guard could not load ({type(IMPORT_ERROR).__name__}), so pushes and review '
                        'replies are blocked until the kit is fixed.')
        return 0
    try:
        gate.configure(kit_config.load())
        mg.configure(kit_config.load())
        problem = check_command(command, payload.get('cwd'))
    except (gate.CouldNotCheck, bar.LedgerError, kit_config.ConfigError, OSError, subprocess.SubprocessError,
            KeyError, TypeError, ValueError) as error:
        if any(word in lowered for word in TRIGGERS) or script_has_trigger(command, payload.get('cwd')):
            return deny(f'The bar guard could not check this command ({type(error).__name__}: {error}). '
                        'Retry; if it keeps failing, ask the owner.')
        return 0
    return deny(problem) if problem else 0


if __name__ == '__main__':
    sys.exit(main())
