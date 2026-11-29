"""Build the packet the leapp-approach-reviewer agent reads for one pull request.

The question the packet serves is not "does the change work" but "is this how the repositories
already solve this kind of problem". So besides the diff it gathers, pinned to commits:

- the PR's title and body, and the body of every issue it closes (the problem as reported)
- the base commit, and the head fetched to refs/approach-review/pr-<n> in the local checkout
- the functions the diff changes, and the names the added lines call
- where each of those names is used at the base commit, and in the other cores at origin/main
- the entry points present at the base commit (command line, window, build entry point, worker)

Review comments and other people's verdicts are left out on purpose: the reviewer must reach its
own reading from the code.

  python3 prepare.py --repo iLEAPP --pr 2953
  python3 prepare.py --repo iLEAPP --pr 2953 --base a4b1465d

The packet goes to <work_dir>/approach-review/<repo>-PR<n>-<head 7>/. Nothing is written inside a
checkout except the fetched head ref. Prints the packet path.
"""
import argparse
import builtins
import ast
import json
import keyword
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
CLOSING = re.compile(r'(?i)\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?)\s*:?\s+#(\d+)\b')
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


def run(args, cwd=None, check=True):
    done = subprocess.run(args, cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)
    if check and done.returncode:
        raise SystemExit(f'{" ".join(map(str, args))} failed ({done.returncode}): {done.stderr.strip()[:400]}')
    return done


def linked_issues(body, closing_refs=()):
    """Issue numbers the PR closes: GitHub's own list, plus "Fixes #n" forms in the body."""
    numbers = {int(ref) for ref in closing_refs}
    numbers.update(int(found) for found in CLOSING.findall(body or ''))
    return sorted(numbers)


def changed_lines(patch):
    """{path: {'added': {new line numbers}, 'removed': {old line numbers}, 'added_text': [lines]}}."""
    files, current, old, new = {}, None, 0, 0
    for line in patch.splitlines():
        if line.startswith('+++ '):
            name = line[4:].strip()
            current = None if name == '/dev/null' else name[2:] if name.startswith('b/') else name
            if current is not None:
                files.setdefault(current, {'added': set(), 'removed': set(), 'added_text': []})
            continue
        if line.startswith('--- ') or line.startswith('diff --git'):
            continue
        hunk = HUNK.match(line)
        if hunk:
            old, new = int(hunk.group(1)), int(hunk.group(3))
            continue
        if current is None:
            continue
        entry = files[current]
        if line.startswith('+'):
            entry['added'].add(new)
            entry['added_text'].append(line[1:])
            new += 1
        elif line.startswith('-'):
            entry['removed'].add(old)
            old += 1
        elif not line.startswith('\\'):
            old += 1
            new += 1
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
    done = run(['git', '-C', str(checkout), 'grep', '-n', '-w', '-I', '-F', name, rev, '--', '*.py'], check=False)
    hits = [line.split(':', 1)[1] for line in done.stdout.splitlines() if ':' in line]
    return {'count': len(hits), 'shown': hits[:limit]}


def entry_points(checkout, rev):
    done = run(['git', '-C', str(checkout), 'ls-tree', '-r', '--name-only', rev])
    paths = done.stdout.splitlines()
    return [path for path in paths if any(Path(path).match(pattern) for pattern in ENTRY_PATTERNS)
            and path.count('/') <= 2]


def owner_of(config, repo):
    return (config.get('repo_owners') or {}).get(repo) or kit_config.need(config, 'github_owner')


def gh_json(args):
    return json.loads(run(['gh', *args]).stdout)


def build(config, repo, number, base=None):
    repos = kit_config.expand(kit_config.need(config, 'repos_dir'))
    checkout = repos / repo
    if not (checkout / '.git').exists():
        raise SystemExit(f'no checkout of {repo} at {checkout}')
    slug = f'{owner_of(config, repo)}/{repo}'
    pr = gh_json(['pr', 'view', str(number), '--repo', slug, '--json',
                  'number,title,body,author,baseRefName,headRefOid,baseRefOid,files,closingIssuesReferences,url'])
    issues = []
    refs = [ref['number'] for ref in pr.get('closingIssuesReferences') or []]
    for issue_number in linked_issues(pr.get('body'), refs):
        issue = gh_json(['issue', 'view', str(issue_number), '--repo', slug, '--json', 'number,title,body,url'])
        issues.append(issue)

    run(['git', '-C', str(checkout), 'fetch', '-q', 'origin', pr['baseRefName'],
         f'+pull/{number}/head:refs/approach-review/pr-{number}'])
    head = run(['git', '-C', str(checkout), 'rev-parse', f'refs/approach-review/pr-{number}']).stdout.strip()
    if head != pr['headRefOid']:
        raise SystemExit(f'fetched head {head[:12]} is not the PR head {pr["headRefOid"][:12]}; rerun')
    base = run(['git', '-C', str(checkout), 'rev-parse', base or pr['baseRefOid']]).stdout.strip()
    merge_base = run(['git', '-C', str(checkout), 'merge-base', base, head]).stdout.strip()
    patch = run(['git', '-C', str(checkout), 'diff', merge_base, head]).stdout

    changes = changed_lines(patch)
    functions, names = {}, []
    for path, entry in changes.items():
        if not path.endswith('.py'):
            continue
        at_head = run(['git', '-C', str(checkout), 'show', f'{head}:{path}'], check=False).stdout
        at_base = run(['git', '-C', str(checkout), 'show', f'{merge_base}:{path}'], check=False).stdout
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
        if core == repo or not (other / '.git').exists():
            continue
        run(['git', '-C', str(other), 'fetch', '-q', 'origin', 'main'])
        rev = run(['git', '-C', str(other), 'rev-parse', 'origin/main']).stdout.strip()
        siblings[core] = {'rev': rev, 'entry_points': entry_points(other, rev),
                          'names': {name: grep(other, rev, name, limit=8) for name in names}}

    return {'repo': repo, 'slug': slug, 'checkout': str(checkout), 'pr': {
                'number': pr['number'], 'url': pr['url'], 'title': pr['title'], 'body': pr.get('body') or '',
                'author': (pr.get('author') or {}).get('login'), 'files': [f['path'] for f in pr['files']]},
            'issues': issues, 'base': base, 'merge_base': merge_base, 'head': head,
            'head_ref': f'refs/approach-review/pr-{number}',
            'entry_points': entry_points(checkout, base), 'changed_functions': functions,
            'names': names, 'uses_at_base': here, 'siblings': siblings}, patch


def markdown(packet):
    pr = packet['pr']
    out = [f"# Approach review packet: {packet['slug']} PR {pr['number']}", '',
           f"- PR: {pr['url']} by {pr['author']}",
           f"- Checkout: `{packet['checkout']}`",
           f"- Base (judge against this): `{packet['base']}`; merge base `{packet['merge_base']}`",
           f"- Head: `{packet['head']}`, fetched to `{packet['head_ref']}`",
           f"- Diff: `pr.diff` beside this file", '',
           '## The problem as reported', '']
    if not packet['issues']:
        out += ['No linked issue. The PR body is the only statement of the problem.', '']
    for issue in packet['issues']:
        out += [f"### Issue {issue['number']}: {issue['title']}", '', issue.get('body') or '(empty)', '']
    out += ['## The PR as its author describes it', '', f"**{pr['title']}**", '', pr['body'] or '(empty)', '',
            '## Files changed', ''] + [f'- `{path}`' for path in pr['files']]
    out += ['', '## Functions the diff changes', '']
    for path, names in packet['changed_functions'].items():
        out.append(f"- `{path}`: {', '.join(f'`{n}`' for n in names) or '(module level)'}")
    out += ['', f"## Entry points at the base ({packet['repo']})", ''] + [f'- `{p}`' for p in packet['entry_points']]
    out += ['', '## Where each name is used at the base', '',
            'Changed functions first, then the calls on added lines (test files left out). '
            '`git grep -w -F`, Python files only, tests included.', '']
    for name in packet['names']:
        found = packet['uses_at_base'][name]
        out.append(f"### `{name}`: {found['count']} hits")
        out += [f'    {hit}' for hit in found['shown']] + ['']
    out += ['## The same names in the other cores (origin/main)', '']
    for core, data in packet['siblings'].items():
        out += [f"### {core} at `{data['rev']}`", '',
                'Entry points: ' + (', '.join(f'`{p}`' for p in data['entry_points']) or 'none'), '']
        for name, found in data['names'].items():
            if found['count']:
                out.append(f"- `{name}`: {found['count']} hits")
                out += [f'      {hit}' for hit in found['shown']]
        out.append('')
    return '\n'.join(out) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--repo', required=True, help='repository name, e.g. iLEAPP')
    parser.add_argument('--pr', required=True, type=int)
    parser.add_argument('--base', help='commit to judge against (default: the PR base)')
    args = parser.parse_args(argv)
    config = kit_config.load()
    packet, patch = build(config, args.repo, args.pr, args.base)
    folder = (kit_config.expand(kit_config.need(config, 'work_dir')) / 'approach-review'
              / f"{args.repo}-PR{args.pr}-{packet['head'][:7]}")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'pr.diff').write_text(patch, encoding='utf-8')
    (folder / 'packet.json').write_text(json.dumps(packet, indent=1), encoding='utf-8')
    (folder / 'packet.md').write_text(markdown(packet), encoding='utf-8')
    print(folder)


if __name__ == '__main__':
    main()
