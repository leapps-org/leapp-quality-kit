#!/usr/bin/env python3
"""Claude Code PreToolUse hook (Bash): the upstream rule (lesson: contain-it-on-our-side-before-going-upstream).

Refused without a recent "go" from upstream_triage.py for the target repository, when the target is outside
the owners in the kit config:
  - gh repo fork, gh pr create, gh issue create;
  - gh api POST to repos/<o>/<r>/pulls, /issues or /forks, and the same through curl to api.github.com;
  - gh api graphql createPullRequest or createIssue (the repository cannot be read from the command).
gh pr create or gh issue create with no --repo is resolved from the git remotes of the folder it runs in,
and from the parent of that repository when it is a fork; when that cannot be checked it is refused.

Refused without any verdict recorded in the last few hours, on any repository: text we publish with gh
(pr or issue create, comment, edit, review, or a gh api body field) that proposes taking something upstream.

Shell scripts the command runs by path (bash x.sh, ./x.sh) are read and checked too. A heredoc fed to
a program (python3, node, jq and the like) is that program's text and is not read as commands. What this
cannot see: a browser, another agent's tools, a script built at run time, gh called from a program, a push
to a fork made earlier.
Commands that touch none of the above are not looked at. Exit 0 always; a refusal is a JSON deny.
"""
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import upstream_policy as policy  # noqa: E402

# the path this hook was started by (a symlink stays a symlink), so the message names a command that works
TRIAGE = pathlib.Path(__file__).absolute().parent / 'upstream_triage.py'

RELEVANT = re.compile(r'\bgh\b|api\.github\.com|\.(?:sh|py|zsh|bash)\b')
GH = re.compile(r'(?<![\w./-])(?:\S*/)?gh\s+(pr|issue|repo|api)\b')
TEXT_SUBCOMMANDS = {('pr', 'create'), ('issue', 'create'), ('pr', 'comment'), ('issue', 'comment'),
                    ('pr', 'edit'), ('issue', 'edit'), ('pr', 'review'), ('issue', 'close'), ('pr', 'close'),
                    ('pr', 'merge')}
CREATE_PATH = re.compile(r'^/?repos/([^/\s]+)/([^/\s]+)/(pulls|issues|forks)/?$')
CURL = re.compile(r'api\.github\.com/repos/([^/\s"\']+)/([^/\s"\']+)/(pulls|issues|forks)(?![/\w])')
CURL_POST = re.compile(r'(?:-X|--request)\s*["\']?POST|\s(?:-d|--data(?:-raw|-binary)?|--json)\b')
GRAPHQL_CREATE = re.compile(r'\b(createPullRequest|createIssue)\b')
SCRIPT_RUN = re.compile(r'(?:^|[;&|(\s])(?:(?:\S*/)?(?:bash|sh|zsh)\s+(?:-\S+\s+)*'
                        r'|\./)([^\s;&|<>]+\.(?:sh|zsh|bash))\b')
# a heredoc fed to one of these is a program's text, not shell; its body is not read as commands
PROGRAM = re.compile(r'(?:^|[\s/])(?:python3?(?:\.\d+)?|node|ruby|perl|osascript|jq|sqlite3)\b[^\n]*?<<-?\s*'
                     r'(["\']?)([A-Za-z_][A-Za-z0-9_]*)\1')


def strip_program_heredocs(text):
    lines = text.split('\n')
    out = []
    end = None
    for line in lines:
        if end is not None:
            if line.lstrip('\t') == end:
                end = None
                out.append(line)
            continue
        out.append(line)
        m = PROGRAM.search(line)
        if m:
            end = m.group(2)
    return '\n'.join(out)
API_VALUE_OPTIONS = {'-X', '--method', '-f', '-F', '--field', '--raw-field', '-H', '--header', '--input', '--jq',
                     '-q', '-t', '--template', '--hostname', '--cache', '-p', '--preview'}
CD = re.compile(r'(?:^|[;&|\n]\s*)cd\s+("[^"]+"|\'[^\']+\'|[^\s;&|]+)')
GITHUB_URL = re.compile(r'github\.com[/:]([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]+?)(?:\.git)?/?$', re.I)
RULE = ('Upstream rule: contain it on our side first. A defect goes to another project only when (1) it occurred '
        'on real evidence or its trigger is something the app or OS writes on its own, and (2) our side cannot '
        'contain it to the affected record; or the owner asks in their own words; or a pin move happening anyway needs it.')


def deny(reason):
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                              'permissionDecisionReason': reason}}))


def segment(text, start):
    """From start to the next unquoted command separator."""
    quote = None
    i = start
    while i < len(text):
        c = text[i]
        if quote:
            if c == '\\' and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in '"\'':
            quote = c
        elif c == '\\' and text[i + 1:i + 2] == '\n':
            i += 2
            continue
        elif c in ';\n' or (c in '&|' and text[i + 1:i + 2] in '&|') or c == '|':
            break
        i += 1
    return text[start:i]


def tokens(seg):
    try:
        return shlex.split(seg, comments=False)
    except ValueError:
        return seg.split()


def option(toks, *names):
    """Value of the last option among names, in --name value, --name=value or -n value form."""
    value = None
    for i, t in enumerate(toks):
        for n in names:
            if t == n and i + 1 < len(toks):
                value = toks[i + 1]
            elif n.startswith('--') and t.startswith(n + '='):
                value = t[len(n) + 1:]
    return value


def fields(toks):
    """gh api -f/-F/--field/--raw-field key=value pairs."""
    out = []
    for i, t in enumerate(toks):
        if t in ('-f', '-F', '--field', '--raw-field') and i + 1 < len(toks):
            out.append(toks[i + 1])
        elif t.startswith(('--field=', '--raw-field=')):
            out.append(t.split('=', 1)[1])
    return out


def api_path(args):
    skip = False
    for t in args:
        if skip:
            skip = False
            continue
        if t in API_VALUE_OPTIONS:
            skip = True
            continue
        if not t.startswith('-'):
            return t
    return ''


HEREDOC = re.compile(r'<<-?\s*(["\']?)([A-Za-z_][A-Za-z0-9_]*)\1')
INPUT_FILE = re.compile(r'(?<![<\d])<\s*([^\s<>;&|()]+)')


def stdin_text(text, start, seg, cwd):
    """What the gh call at start reads on stdin, as far as the command shows it: the rest of its line, with
    a heredoc on that line, and a file given with <. The output of another program is not known here."""
    first = text.rfind('\n', 0, start) + 1
    end = text.find('\n', start + len(seg))
    end = len(text) if end < 0 else end
    got = [text[first:end]]
    for m in HEREDOC.finditer(text[first:end]):
        for line in text[end + 1:].split('\n'):
            if line.strip() == m.group(2):
                break
            got.append(line)
    for m in INPUT_FILE.finditer(seg):
        got.append(read_file(m.group(1).strip('"\''), cwd) or '')
    return '\n'.join(got)


def read_file(name, cwd):
    p = pathlib.Path(name).expanduser()
    if not p.is_absolute():
        p = pathlib.Path(cwd) / p
    try:
        if p.is_file() and p.stat().st_size < 2_000_000:
            return p.read_text(encoding='utf-8', errors='replace')
    except OSError:
        pass
    return None


def remotes(directory):
    try:
        out = subprocess.run(['git', '-C', directory, 'remote', '-v'], capture_output=True, text=True,
                             timeout=10, stdin=subprocess.DEVNULL, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            m = GITHUB_URL.search(parts[1])
            if m:
                found.append((parts[0], f'{m.group(1)}/{m.group(2)}'))
    return found


def fork_parent(repo):
    try:
        r = subprocess.run(['gh', 'api', f'repos/{repo}', '--jq', '.parent.full_name // ""'], capture_output=True,
                           text=True, timeout=20, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.strip()


REMOTE_RANK = {'upstream': 0, 'github': 1, 'origin': 2}


def resolved_remote(directory):
    """The remote gh set-default chose (remote.<name>.gh-resolved), if any."""
    try:
        out = subprocess.run(['git', '-C', directory, 'config', '--get-regexp', r'^remote\..*\.gh-resolved$'],
                             capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        key, _, value = line.partition(' ')
        name = key[len('remote.'):-len('.gh-resolved')]
        return name, value.strip()
    return None


def implicit_target(directory):
    """(repo, problem) for gh pr/issue create with no --repo, the way gh picks it: the set-default remote,
    else the first of upstream, github, origin, then the rest; and that repository's parent when it is a fork."""
    found = remotes(directory)
    if found is None:
        return None, 'could not read the git remotes'
    if not found:
        return None, f'{directory} has no GitHub remote'
    chosen = resolved_remote(directory)
    if chosen:
        name, value = chosen
        if '/' in value:
            return value, None
        repo = next((r for n, r in found if n == name), None)
        if repo:
            return repo, None
    found = sorted(found, key=lambda nr: (REMOTE_RANK.get(nr[0], 9), nr[0]))
    repo = found[0][1]
    parent = fork_parent(repo)
    if parent is None:
        return None, f'could not check whether {repo} is a fork'
    if parent:
        return parent, None
    return repo, None


VAR = re.compile(r'^\$\{?([A-Za-z_][A-Za-z0-9_]*)(\[[^\]]*\])?\}?$')


def resolve_variable(target, text):
    """Values a $VAR repository can take, from VAR=..., for VAR in ..., or VAR=( [k]=... ) in the same text.
    None when it cannot be resolved."""
    m = VAR.match(target.strip('"\''))
    if not m:
        return None
    name, indexed = m.group(1), m.group(2)
    values = []
    if indexed:
        for arr in re.finditer(rf'\b{name}=\(([^)]*)\)', text):
            values += [v.strip('"\'') for v in re.findall(r'\[[^\]]*\]=(\S+)', arr.group(1))]
            values += [v.strip('"\'') for v in arr.group(1).split() if not v.startswith('[')]
    else:
        values += [v.strip('"\'') for v in re.findall(rf'(?:^|[\s;&|(]){name}=("[^"]*"|\'[^\']*\'|[^\s;&|)]+)', text)]
        for loop in re.finditer(rf'\bfor\s+{name}\s+in\s+([^;\n]+)', text):
            values += [v.strip('"\'') for v in loop.group(1).split()]
    values = [v for v in values if v]
    if not values or any('$' in v for v in values):
        return None
    return values


def expand(path, text):
    """A cd target with $VAR or ${VAR} replaced by its plain assignment in the same text, when there is one."""
    def sub(m):
        values = resolve_variable(m.group(0), text)
        return values[-1] if values else m.group(0)
    return os.path.expanduser(re.sub(r'\$\{?[A-Za-z_][A-Za-z0-9_]*\}?', sub, path))


def targets(target, text):
    """(list of owner/name, problem)."""
    owner = target.strip('"\'').split('/')[0] if '/' in target else ''
    if '$' not in target or (owner and '$' not in owner):
        return [target.strip('"\'')], None
    values = resolve_variable(target, text)
    if values is None:
        return [], (f'the repository is given as {target}, which this guard cannot resolve from the command. '
                    f'Name it literally, or set it with a plain VAR=owner/name in the same command.')
    return values, None


def needs_go(repo, what):
    if policy.owned(repo.split('/')[0]) or policy.has_go(repo):
        return None
    return (f'{what} on {repo}, which is not one of our repositories, has no "go" verdict. {RULE} '
            f'Record the decision first: python3 {TRIAGE} {repo} go|hold --why "..." '
            f'(go also needs --seen, --writer-produced and --local-guard "impossible: ...", or --owner-said, '
            f'or --pin-move). If our side can contain it, record hold and do not go upstream.')


def text_problem(text, where):
    found = policy.proposals(text)
    if not found or policy.has_recent_verdict():
        return None
    return (f'{where} proposes taking something upstream ("{found[0][:160]}") and no upstream verdict was recorded '
            f'in the last {policy.SUGGEST_HOURS} hours. {RULE} Record it with {TRIAGE} '
            f'<owner/repo> go|hold --why "...", or take the proposal out of the text.')


def check(text, cwd, depth=0):
    if not RELEVANT.search(text):
        return None
    text = strip_program_heredocs(text)
    for m in GH.finditer(text):
        seg = segment(text, m.start())
        toks = tokens(seg)
        try:
            k = next(i for i, t in enumerate(toks) if t == 'gh' or t.endswith('/gh'))
        except StopIteration:
            continue
        rest = toks[k + 1:]
        if len(rest) < 1:
            continue
        group = rest[0]
        sub = rest[1] if len(rest) > 1 else ''
        before = text[:m.start()]
        cds = CD.findall(before)
        here = expand(cds[-1].strip('"\''), before) if cds else cwd
        if not os.path.isabs(here):
            here = os.path.join(cwd, here)

        if group == 'repo' and sub == 'fork':
            target = next((t for t in rest[2:] if not t.startswith('-')), None)
            if target:
                gm = GITHUB_URL.search(target)
                target = f'{gm.group(1)}/{gm.group(2)}' if gm else target
            else:
                target, problem = implicit_target(here)
                if problem:
                    return f'gh repo fork with no repository named: {problem}. Name the repository.'
            repos, problem = targets(target, text)
            if problem:
                return problem
            for repo in repos:
                problem = needs_go(repo, 'A fork') if '/' in repo else None
                if problem:
                    return problem

        if group in ('pr', 'issue') and sub == 'create':
            target = option(rest, '--repo', '-R')
            if not target:
                target, problem = implicit_target(here)
                if problem:
                    return f'gh {group} create with no --repo: {problem}. Pass --repo owner/name.'
            repos, problem = targets(target, text)
            if problem:
                return problem
            for repo in repos:
                problem = needs_go(repo, f'A new {"PR" if group == "pr" else "issue"}')
                if problem:
                    return problem

        if (group, sub) in TEXT_SUBCOMMANDS:
            body = '\n'.join(v for v in (option(rest, '--body', '-b'), option(rest, '--comment', '-c')) if v)
            body_file = option(rest, '--body-file', '-F')
            if body_file == '-':
                body += '\n' + stdin_text(text, m.start(), seg, here)
            elif body_file:
                body += '\n' + (read_file(body_file, here) or '')
            title = option(rest, '--title', '-t') or ''
            problem = text_problem(title + '\n' + body, f'gh {group} {sub}')
            if problem:
                return problem

        if group == 'api':
            path = api_path(rest[1:])
            kv = fields(rest)
            method = (option(rest, '-X', '--method') or ('POST' if kv or option(rest, '--input') else 'GET')).upper()
            pm = CREATE_PATH.match(path)
            if pm and method == 'POST':
                problem = needs_go(f'{pm.group(1)}/{pm.group(2)}', f'A POST to {pm.group(3)}')
                if problem:
                    return problem
            if path == 'graphql' and GRAPHQL_CREATE.search(seg):
                return (f'gh api graphql {GRAPHQL_CREATE.search(seg).group(1)}: the repository cannot be read from '
                        f'the command. Use gh pr create or gh issue create with --repo. {RULE}')
            texts = []
            for pair in kv:
                key, _, value = pair.partition('=')
                if key in ('body', 'title'):
                    texts.append(read_file(value[1:], here) or '' if value.startswith('@') else value)
            problem = text_problem('\n'.join(texts), f'gh api {path}')
            if problem:
                return problem

    for m in CURL.finditer(text):
        seg_start = text.rfind('\n', 0, m.start()) + 1
        seg = segment(text, seg_start)
        if 'curl' in seg and CURL_POST.search(seg):
            problem = needs_go(f'{m.group(1)}/{m.group(2)}', f'A POST to {m.group(3)}')
            if problem:
                return problem

    if depth < 2:
        for m in SCRIPT_RUN.finditer(text):
            body = read_file(m.group(1), cwd)
            if body:
                problem = check(body, cwd, depth + 1)
                if problem:
                    return f'{m.group(1)}: {problem}'
    return None


def main():
    data = json.load(sys.stdin)
    if data.get('tool_name') != 'Bash':
        return 0
    command = (data.get('tool_input') or {}).get('command') or ''
    if not RELEVANT.search(command):
        return 0
    try:
        problem = check(command, data.get('cwd') or os.getcwd())
    except Exception as error:  # pylint: disable=broad-exception-caught
        # fail closed only where the command itself reaches GitHub; a broken guard must not stop other work
        problem = None
        if GH.search(command) or CURL.search(command):
            problem = f'upstream_guard could not check this command ({type(error).__name__}: {error}). {RULE}'
    if problem:
        deny(problem)
    return 0


if __name__ == '__main__':
    sys.exit(main())
