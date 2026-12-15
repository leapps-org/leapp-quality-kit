"""The merge bar for review findings, and the ledger of verdicts recorded against it.

A review finding blocks a merge only above the bar. bar_triage.py records one verdict per finding,
review_gate.py refuses a merge while a finding has none, and bar_guard.py refuses a push or a thread
reply that has not been through it. The ledger lives in the configured attestations folder, outside
the repository and outside a deployed release, so it survives a refresh and a session's compaction.
"""
import datetime
import json
import os
import re
import tempfile

BAR = (
    'A review finding blocks only if (1) unchanged evidence gives wrong or missing output in a normal ingest, '
    're-run or relink, (2) one bad read loses a file with no record, (3) damaged evidence is presented as good, '
    'or (4) it can delete the only good copy, write outside the case or output folder, modify evidence, or put a '
    'false statement in a report or status. Input that only someone building it on purpose would produce is not '
    'a normal ingest. Below the bar: reply with no push, linking a follow-up issue if it is worth doing later.')

# Greptile posts from its own app; the Mac reviewer posts from the owner's account with this footer.
REVIEWER_MARK = '_Automated review by OpenAI Codex._'
VERDICTS = ('block', 'later', 'decline', 'owner-fix')
ISSUE_URL = re.compile(r'^https://github\.com/[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+/issues/\d+$')


class LedgerError(Exception):
    """A verdict that does not meet the rules for its kind, or a ledger that cannot be read."""


def is_finding(thread):
    """A thread a review bot opened. Threads people open need no verdict."""
    comments = (thread.get('comments') or {}).get('nodes') or []
    if not comments:
        return False
    first = comments[0]
    login = ((first.get('author') or {}).get('login') or '').lower()
    return 'greptile' in login or REVIEWER_MARK in (first.get('body') or '')


def finding_id(thread):
    """The first comment's REST id: what a reply addresses and what bar_triage.py takes."""
    comments = (thread.get('comments') or {}).get('nodes') or []
    value = comments[0].get('databaseId') if comments else None
    return str(value) if value is not None else None


def opened_at(thread):
    comments = (thread.get('comments') or {}).get('nodes') or []
    stamp = comments[0].get('createdAt') if comments else None
    return parse_time(stamp) if stamp else None


def raised_on(thread):
    """The commit the finding was raised on."""
    comments = (thread.get('comments') or {}).get('nodes') or []
    commit = (comments[0].get('originalCommit') or {}) if comments else {}
    return commit.get('oid')


def parse_time(text):
    value = datetime.datetime.fromisoformat(str(text).replace('Z', '+00:00'))
    if value.tzinfo is None:
        raise ValueError(f'{text} has no time zone')
    return value


def ledger_path(folder, repo, number):
    return folder / 'verdicts' / f'{repo}-{number}.json'


def load(folder, repo, number):
    path = ledger_path(folder, repo, number)
    try:
        text = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise LedgerError(f'the verdict ledger {path} could not be read ({type(error).__name__})') from error
    try:
        data = json.loads(text)
    except ValueError as error:
        raise LedgerError(f'the verdict ledger {path} is not valid JSON') from error
    if not isinstance(data, dict):
        raise LedgerError(f'the verdict ledger {path} is not a JSON object')
    return {key: value for key, value in data.items() if isinstance(value, dict) and valid(value) is None}


def save(folder, repo, number, ledger):
    path = ledger_path(folder, repo, number)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # A new, owner-only file each time (mkstemp creates it exclusively, 0600), never a fixed name a link could take.
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix='.ledger-', suffix='.tmp')
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as out:
            out.write(json.dumps(ledger, indent=1, sort_keys=True))
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def valid(entry):
    """None when the verdict meets the rules for its kind, else the reason it does not."""
    verdict = entry.get('verdict')
    why = str(entry.get('why') or '').strip()
    if verdict not in VERDICTS:
        return f'the verdict must be one of {", ".join(VERDICTS)}'
    if not why:
        return 'every verdict needs --why'
    if verdict == 'block':
        if entry.get('criterion') not in (1, 2, 3, 4):
            return 'a block names the bar condition it meets with --criterion 1, 2, 3 or 4'
        if entry.get('natural') is not True:
            return ('a block needs input a device or app writes without anyone building it on purpose '
                    '(--natural yes). Crafted input is below the bar: use later or decline')
    if verdict == 'later' and not ISSUE_URL.match(str(entry.get('issue') or '')):
        return 'a later verdict links its follow-up issue with --issue https://github.com/<owner>/<repo>/issues/<n>'
    if verdict == 'owner-fix' and not str(entry.get('owner_said') or '').strip():
        return 'an owner-fix verdict quotes the owner\'s own words asking for the fix with --owner-said'
    return None


def allows_push(entry):
    return entry.get('verdict') in ('block', 'owner-fix')


def missing(threads, ledger, since=None):
    """Findings opened at or after since that have no valid verdict."""
    out = []
    for thread in threads:
        if not is_finding(thread):
            continue
        when = opened_at(thread)
        if since is not None and (when is None or when < since):
            continue
        if finding_id(thread) not in ledger:
            out.append(thread)
    return out


WITHHELD_HEADING = '## Findings withheld from the PR, to judge here'
WITHHELD_ITEM = re.compile(r'^(\d+)\. `([^`]+)`')


def withheld_key(head, number):
    """The ledger key of item number in the withheld list of the Mac report on head."""
    return f'withheld:{head}:{number}'


def withheld_findings(report_text):
    """{number: 'path:line'} for the findings a Mac report kept off the PR, to be judged in the session."""
    out, inside = {}, False
    for line in report_text.splitlines():
        if line.startswith('## '):
            inside = line.strip() == WITHHELD_HEADING
            continue
        match = WITHHELD_ITEM.match(line) if inside else None
        if match:
            out[int(match.group(1))] = match.group(2)
    return out


def where(thread):
    return f"{thread.get('path')}:{thread.get('line') or thread.get('originalLine') or '?'}"


def push_problem(threads, ledger, head, repo, number):
    """Why a push to a PR whose head is head may not go ahead, or None.

    Only findings raised on the head being replaced count: they are what a push would answer.
    A push that answers none of them (no finding on this head) is not this guard's business."""
    # Resolved ones count too: a finding declined and resolved is still not a reason to push.
    on_head = [t for t in threads if is_finding(t) and raised_on(t) == head]
    if not on_head:
        return None
    unrecorded = [t for t in on_head if finding_id(t) not in ledger]
    if unrecorded:
        listed = ', '.join(f'{where(t)} (comment {finding_id(t)})' for t in unrecorded)
        return (f'{repo} #{number} has review findings on its head with no bar verdict: {listed}. Record one for each '
                f'with bar_triage.py {repo} {number} <comment id> <verdict> before pushing.\n{BAR}')
    # A finding the Mac reviewer kept off the PR can still be above the bar; its verdict is keyed to this head.
    withheld = [entry for key, entry in ledger.items() if key.startswith(withheld_key(head, ''))]
    if not any(allows_push(ledger[finding_id(t)]) for t in on_head) and not any(map(allows_push, withheld)):
        return (f'Every finding on {repo} #{number}\'s head is recorded as below the bar, so the answer is a reply, '
                'not a push. If the owner asked for this fix in their own words, record it as owner-fix with '
                f'--owner-said. If the push answers a finding the Mac report withheld, record that one with '
                f'--withheld {head}:<item>.\n{BAR}')
    return None
