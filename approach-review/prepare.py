"""Build the packet the leapp-approach-reviewer agent reads for one pull request.

The question the packet serves is not "does the change work" but "is this how the repositories
already solve this kind of problem". So besides the diff it gathers, pinned to commits:

- the PR's title and body, and the body of every issue it closes (the problem as reported)
- the base commit, and the head commit, fetched from the PR's own repository (refs under
  refs/approach-review/ in the local checkout)
- the functions the diff changes, and the names the added lines call
- where each of those names is used at the base commit, and in the other cores at origin/main
- the entry points present at the base commit (command line, window, build entry point, worker)

Review comments and other people's verdicts are left out on purpose: the reviewer must reach its
own reading from the code.

  python3 prepare.py --repo iLEAPP --pr 2953
  python3 prepare.py --repo iLEAPP --pr 2953 --base a4b1465d

The packet goes to a new, owner-only folder <work_dir>/approach-review/<repo>-PR<n>-<head 7>-vs-<base 7>/
(with a -2, -3 suffix when that exists). Nothing is written inside a checkout except fetched refs
under refs/approach-review/. Prints the packet path.
"""
import argparse
import builtins
import ast
import json
import keyword
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import kit_config  # noqa: E402

CORES = ('iLEAPP', 'ALEAPP', 'RLEAPP', 'VLEAPP', 'DLEAPP')
# Paths that start a run, one way or another. A fix that covers one of them and not the others is
# the commonest way a change works in a test and not in a release.
ENTRY_PATTERNS = ('*leapp.py', '*leappGUI.py', 'packaging/entrypoint.py', 'leapp_functions/app/run_worker.py')
CLOSING = re.compile(r'(?i)\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?)\s*:?\s+'
                     r'(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+)\b')
HUNK = re.compile(r'^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')
# Calls too common to say anything about a design: builtins and the most generic methods.
COMMON = set(dir(builtins)) | set(keyword.kwlist) | {
    'append', 'extend', 'get', 'items', 'keys', 'values', 'join', 'split', 'strip', 'format',
    'startswith', 'endswith', 'replace', 'lower', 'upper', 'read', 'write', 'open', 'close',
    'exists', 'isdir', 'isfile', 'assertEqual', 'assertIn', 'assertNotIn', 'assertTrue',
    'assertFalse', 'assertNotEqual', 'assertIsNone', 'setUp', 'tearDown', 'mkdir', 'cleanup',
    'write_bytes', 'write_text', 'read_text', 'read_bytes', 'resolve', 'dumps', 'loads', 'print'}
MAX_NAMES = 30
MAX_HITS = 15


def run(args, cwd=None, check=True, text=True):
    done = subprocess.run(args, cwd=cwd, capture_output=True, text=text, stdin=subprocess.DEVNULL, check=False)
    if check and done.returncode:
        raise SystemExit(f'{" ".join(map(str, args))} failed ({done.returncode}): {done.stderr.strip()[:400]}')
    return done


def linked_issues(slug, body, closing_refs=()):
    """The issues the PR closes, as sorted (owner/repo, number) pairs: GitHub's own list, which
    names each issue's repository, plus "Fixes #n" and "Fixes owner/repo#n" in the body. A bare
    number is the PR's own repository."""
    found = set()
    for ref in closing_refs:
        repo = ref.get('repository') or {}
        owner = (repo.get('owner') or {}).get('login')
        name = repo.get('name')
        found.add((f'{owner}/{name}' if owner and name else slug, int(ref['number'])))
    for repo, number in CLOSING.findall(body or ''):
        found.add((repo or slug, int(number)))
    return sorted(found)


def changed_lines(patch):
    """{path: {'added': {new line numbers}, 'removed': {old line numbers}}} from a unified diff.

    A deleted file is kept under its old path, with its removed lines. A renamed file is kept
    under its new path, with 'old_path' naming the path its removed lines are read at. Headers are read only
    between hunks, and each hunk ends when its line counts are used up, so an added line that
    starts with "++" or a removed one that starts with "--" is read as content."""
    files, old_path, current = {}, None, None
    old = new = old_left = new_left = 0
    # split('\n') only: splitlines() also breaks at a form feed or a Unicode line separator
    # inside a source line, which would use up the hunk's line counts
    for line in patch.split('\n'):
        if old_left > 0 or new_left > 0:
            if line.startswith('\\'):
                continue
            entry = files[current]
            if line.startswith('+'):
                entry['added'].add(new)
                new += 1
                new_left -= 1
            elif line.startswith('-'):
                entry['removed'].add(old)
                old += 1
                old_left -= 1
            else:
                old += 1
                new += 1
                old_left -= 1
                new_left -= 1
            continue
        if line.startswith('diff --git'):
            old_path = current = None
        elif line.startswith('--- '):
            name = line[4:].strip()
            old_path = None if name == '/dev/null' else name[2:] if name.startswith('a/') else name
        elif line.startswith('+++ '):
            name = line[4:].strip()
            current = old_path if name == '/dev/null' else name[2:] if name.startswith('b/') else name
            if current is not None:
                entry = files.setdefault(current, {'added': set(), 'removed': set()})
                if old_path and old_path != current:
                    entry['old_path'] = old_path
        else:
            hunk = HUNK.match(line)
            if hunk and current is not None:
                old, new = int(hunk.group(1)), int(hunk.group(3))
                old_left = int(hunk.group(2)) if hunk.group(2) is not None else 1
                new_left = int(hunk.group(4)) if hunk.group(4) is not None else 1
    return files


def enclosing_functions(source, lines):
    """Qualified names of the functions whose body holds any of the given line numbers, innermost."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    found = []

    def walk(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f'{prefix}{child.name}'
                span = set(range(child.lineno, (child.end_lineno or child.lineno) + 1))
                inner_before = len(found)
                walk(child, name + '.')
                if span & lines and len(found) == inner_before and not isinstance(child, ast.ClassDef):
                    found.append(name)
            else:
                walk(child, prefix)

    walk(tree, '')
    return sorted(set(found))


def called_names(source, lines):
    """Names of the functions called on the given lines, from the file's syntax tree, so words in
    strings and comments are not taken for calls. ``mod.fn()`` gives ``fn``; ``sys.exit()`` gives
    ``sys.exit``, since the bare attribute is too common to search for."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    names = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or node.lineno not in lines:
            continue
        func = node.func
        if isinstance(func, ast.Name):
            name = func.id
        elif isinstance(func, ast.Attribute):
            owner = func.value.id if isinstance(func.value, ast.Name) else ''
            name = f'{owner}.{func.attr}' if owner and len(func.attr) <= 5 else func.attr
        else:
            continue
        bare = name.rsplit('.', 1)[-1]
        if (name not in COMMON or '.' in name) and bare not in COMMON - {'exit'} and not bare.startswith('_') \
                and name not in names:
            names.append(name)
    return names


def is_test(path):
    parts = Path(path).parts
    return 'test' in parts or 'tests' in parts or Path(path).name.startswith('test_')


def grep(checkout, rev, name, limit=MAX_HITS):
    """Where name is used at rev. git grep exits 1 for no match; any other failure is recorded as
    a failed search, never as zero matches, so the reviewer cannot read it as an absence."""
    done = run(['git', '-C', str(checkout), 'grep', '-n', '-w', '-I', '-F', name, rev, '--', '*.py'], check=False)
    if done.returncode not in (0, 1):
        return {'count': None, 'shown': [], 'error': (done.stderr.strip() or f'exit {done.returncode}')[:300]}
    hits = [line.split(':', 1)[1] for line in done.stdout.splitlines() if ':' in line]
    return {'count': len(hits), 'shown': hits[:limit]}


def fetch(checkout, slug, refspecs):
    """Fetch from the repository the PR metadata came from, not from whatever the checkout's origin
    names, which may be a fork or a mirror."""
    run(['git', '-C', str(checkout), 'fetch', '-q', f'https://github.com/{slug}.git', *refspecs])


def entry_points(checkout, rev):
    done = run(['git', '-C', str(checkout), 'ls-tree', '-r', '--name-only', rev])
    paths = done.stdout.splitlines()
    return [path for path in paths if any(Path(path).match(pattern) for pattern in ENTRY_PATTERNS)
            and path.count('/') <= 2]


def owner_of(config, repo):
    return (config.get('repo_owners') or {}).get(repo) or kit_config.need(config, 'github_owner')


def gh_json(args):
    return json.loads(run(['gh', *args]).stdout)


def changed_files(checkout, merge_base, head):
    """The files of the same comparison as the patch, not GitHub's list, which uses the PR's own
    base. NUL-separated, so a name git would quote comes back as it is."""
    listed = run(['git', '-C', str(checkout), 'diff', '--name-only', '-z', merge_base, head], text=False).stdout
    return [name for name in listed.decode('utf-8', 'replace').split('\0') if name]


def source_at(checkout, rev, path, lines, unread):
    """The file at rev, read only when the diff changed lines on that side. A failed read is
    recorded in unread, so it is not taken for an empty file."""
    if not lines:
        return ''
    done = run(['git', '-C', str(checkout), 'show', f'{rev}:{path}'], check=False)
    if done.returncode:
        unread.append({'path': path, 'rev': rev, 'error': (done.stderr.strip() or f'exit {done.returncode}')[:200]})
        return ''
    return done.stdout


def build(config, repo, number, base=None):
    repos = kit_config.expand(kit_config.need(config, 'repos_dir'))
    checkout = repos / repo
    if not (checkout / '.git').exists():
        raise SystemExit(f'no checkout of {repo} at {checkout}')
    slug = f'{owner_of(config, repo)}/{repo}'
    pr = gh_json(['pr', 'view', str(number), '--repo', slug, '--json',
                  'number,title,body,author,baseRefName,headRefOid,baseRefOid,files,closingIssuesReferences,url'])
    issues = []
    for issue_slug, issue_number in linked_issues(slug, pr.get('body'), pr.get('closingIssuesReferences') or []):
        done = run(['gh', 'issue', 'view', str(issue_number), '--repo', issue_slug, '--json', 'number,title,body,url'],
                   check=False)
        if done.returncode:
            issues.append({'repo': issue_slug, 'number': issue_number, 'title': '(could not be read)', 'body': '',
                           'error': (done.stderr.strip() or f'exit {done.returncode}')[:300]})
            continue
        issue = json.loads(done.stdout)
        issue['repo'] = issue_slug
        issues.append(issue)

    fetch(checkout, slug, [f'+refs/heads/{pr["baseRefName"]}:refs/approach-review/base-{number}',
                           f'+pull/{number}/head:refs/approach-review/pr-{number}'])
    head = run(['git', '-C', str(checkout), 'rev-parse', f'refs/approach-review/pr-{number}']).stdout.strip()
    if head != pr['headRefOid']:
        raise SystemExit(f'fetched head {head[:12]} is not the PR head {pr["headRefOid"][:12]}; rerun')
    base = run(['git', '-C', str(checkout), 'rev-parse', '--verify', f'{base or pr["baseRefOid"]}^{{commit}}']).stdout.strip()
    # Only merged code may be run by the reviewer, so say whether the base is on the PR's base branch.
    base_merged = run(['git', '-C', str(checkout), 'merge-base', '--is-ancestor', base,
                       f'refs/approach-review/base-{number}'], check=False).returncode == 0
    merge_base = run(['git', '-C', str(checkout), 'merge-base', base, head]).stdout.strip()
    # Bytes, decoded here: text mode would also turn a lone carriage return into a line break
    patch = run(['git', '-C', str(checkout), 'diff', merge_base, head], text=False).stdout.decode('utf-8', 'replace')
    files = changed_files(checkout, merge_base, head)

    changes = changed_lines(patch)
    functions, names, unread = {}, [], []
    for path, entry in changes.items():
        if not path.endswith('.py'):
            continue
        at_head = source_at(checkout, head, path, entry['added'], unread)
        at_base = source_at(checkout, merge_base, entry.get('old_path', path), entry['removed'], unread)
        functions[path] = sorted(set(enclosing_functions(at_head, entry['added']))
                                 | set(enclosing_functions(at_base, entry['removed'])))
        if is_test(path):
            continue
        for name in functions[path]:
            short = name.rsplit('.', 1)[-1]
            if short not in names:
                names.append(short)
        for name in called_names(at_head, entry['added']):
            if name not in names:
                names.append(name)
    names = names[:MAX_NAMES]

    here = {name: grep(checkout, base, name) for name in names}
    siblings = {}
    for core in CORES:
        other = repos / core
        if core == repo:
            continue
        if not (other / '.git').exists():
            siblings[core] = {'unavailable': f'no checkout at {other}'}
            continue
        done = run(['git', '-C', str(other), 'fetch', '-q', f'https://github.com/{owner_of(config, core)}/{core}.git',
                    '+refs/heads/main:refs/approach-review/main'], check=False)
        if done.returncode:
            siblings[core] = {'unavailable': f'fetch failed: {done.stderr.strip()[:200]}'}
            continue
        rev = run(['git', '-C', str(other), 'rev-parse', 'refs/approach-review/main']).stdout.strip()
        siblings[core] = {'rev': rev, 'entry_points': entry_points(other, rev),
                          'names': {name: grep(other, rev, name, limit=8) for name in names}}

    return {'repo': repo, 'slug': slug, 'checkout': str(checkout), 'pr': {
                'number': pr['number'], 'url': pr['url'], 'title': pr['title'], 'body': pr.get('body') or '',
                'author': (pr.get('author') or {}).get('login'), 'files': files},
            'issues': issues, 'base': base, 'base_merged': base_merged, 'merge_base': merge_base, 'head': head,
            'head_ref': f'refs/approach-review/pr-{number}',
            'entry_points': entry_points(checkout, base), 'changed_functions': functions, 'unread': unread,
            'names': names, 'uses_at_base': here, 'siblings': siblings}, patch


def markdown(packet):
    pr = packet['pr']
    out = [f"# Approach review packet: {packet['slug']} PR {pr['number']}", '',
           f"- PR: {pr['url']} by {pr['author']}",
           f"- Checkout: `{packet['checkout']}`",
           f"- Base (judge against this): `{packet['base']}`; merge base `{packet['merge_base']}`",
           ('- The base is on the PR\'s base branch (merged code)' if packet.get('base_merged') else
            '- The base is NOT on the PR\'s base branch: treat it as unmerged, source only, never run it'),
           f"- Head (read it by this full commit ID, not by the ref): `{packet['head']}`",
           f"- Fetched to `{packet['head_ref']}`, which a later preparation of the same PR moves",
           f"- Diff: `pr.diff` beside this file", '',
           '## The problem as reported', '']
    if not packet['issues']:
        out += ['No linked issue. The PR body is the only statement of the problem.', '']
    for issue in packet['issues']:
        out += [f"### Issue {issue.get('repo', packet['slug'])}#{issue['number']}: {issue['title']}", '',
                (f"Could not be read: {issue['error']}" if issue.get('error') else issue.get('body') or '(empty)'), '']
    out += ['## The PR as its author describes it', '', f"**{pr['title']}**", '', pr['body'] or '(empty)', '',
            '## Files changed', ''] + [f'- `{path}`' for path in pr['files']]
    out += ['', '## Functions the diff changes', '']
    for path, names in packet['changed_functions'].items():
        out.append(f"- `{path}`: {', '.join(f'`{n}`' for n in names) or '(module level)'}")
    for missing in packet.get('unread', []):
        out.append(f"- `{missing['path']}` at `{missing['rev']}`: NOT READ ({missing['error']}). "
                   'The functions and names listed for it are incomplete.')
    out += ['', f"## Entry points at the base ({packet['repo']})", ''] + [f'- `{p}`' for p in packet['entry_points']]
    out += ['', '## Where each name is used at the base', '',
            'Changed functions first, then the calls on added lines (test files left out). '
            '`git grep -w -F`, Python files only, tests included.', '']
    for name in packet['names']:
        found = packet['uses_at_base'][name]
        if found['count'] is None:
            out += [f"### `{name}`: SEARCH FAILED, not a count: {found['error']}", '']
            continue
        out.append(f"### `{name}`: {found['count']} hits")
        out += [f'    {hit}' for hit in found['shown']] + ['']
    out += ['## The same names in the other cores (origin/main)', '']
    for core, data in packet['siblings'].items():
        if 'unavailable' in data:
            out += [f"### {core}: NOT CHECKED ({data['unavailable']}). Absence of hits here is not evidence.", '']
            continue
        out += [f"### {core} at `{data['rev']}`", '',
                'Entry points: ' + (', '.join(f'`{p}`' for p in data['entry_points']) or 'none'), '']
        for name, found in data['names'].items():
            if found['count'] is None:
                out.append(f"- `{name}`: SEARCH FAILED, not a count: {found['error']}")
            elif found['count']:
                out.append(f"- `{name}`: {found['count']} hits")
                out += [f'      {hit}' for hit in found['shown']]
        out.append('')
    return '\n'.join(out) + '\n'


def new_folder(parent, name):
    """A folder of its own for this packet, readable only by its owner. A packet folder is never
    reused, so an earlier approach.md cannot sit beside new evidence."""
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(parent, 0o700)
    for attempt in range(1, 100):
        folder = parent / (name if attempt == 1 else f'{name}-{attempt}')
        try:
            folder.mkdir(mode=0o700)
        except FileExistsError:
            continue
        os.chmod(folder, 0o700)
        if folder.stat().st_mode & 0o077:
            raise SystemExit(f'{folder} is readable by others; not writing the packet there')
        return folder
    raise SystemExit(f'too many packets named {name} in {parent}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--repo', required=True, help='repository name, e.g. iLEAPP')
    parser.add_argument('--pr', required=True, type=int)
    parser.add_argument('--base', help='commit to judge against (default: the PR base)')
    args = parser.parse_args(argv)
    config = kit_config.load()
    packet, patch = build(config, args.repo, args.pr, args.base)
    folder = new_folder(kit_config.expand(kit_config.need(config, 'work_dir')) / 'approach-review',
                        f"{args.repo}-PR{args.pr}-{packet['head'][:7]}-vs-{packet['base'][:7]}")
    (folder / 'pr.diff').write_text(patch, encoding='utf-8')
    (folder / 'packet.json').write_text(json.dumps(packet, indent=1), encoding='utf-8')
    (folder / 'packet.md').write_text(markdown(packet), encoding='utf-8')
    print(folder)


if __name__ == '__main__':
    main()
