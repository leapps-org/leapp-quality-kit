"""Shared pieces of the upstream rule (lesson: contain-it-on-our-side-before-going-upstream).

A defect goes upstream only when (1) it occurred on real evidence or its trigger is something the app
or OS writes on its own, and (2) our side cannot contain it to the affected record. Exceptions: the owner
asks in their own words, or a pin move that is happening anyway needs the fix.

upstream_triage.py records a verdict per upstream repository in LEDGER. upstream_guard.py (PreToolUse)
refuses outward steps on repositories outside OWNED without a recent "go", and refuses a proposal to go
upstream in text we publish without a recent verdict. upstream_suggest_guard.py (Stop) blocks once when
a closing message proposes going upstream without a recent verdict.
"""
import datetime
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import kit_config  # noqa: E402

OWNED = None   # set of GitHub owners that are ours; read from the kit's config when None
LEDGER = None  # path of the verdict ledger; read from the kit's config when None
DEFAULT_LEDGER = '~/.config/leapp-quality-kit/upstream_verdicts.jsonl'
GO_DAYS = 14          # a "go" covers outward steps on that repository for this long
SUGGEST_HOURS = 6     # any verdict this recent clears a proposal in text

UPSTREAM = re.compile(r'\bupstream\b', re.I)
OBJECT = re.compile(r'\b(?:PRs?|pull requests?|issues?|patch(?:es)?|fix(?:es)?|report|pin(?: move)?|one-liner)\b', re.I)
CUE = re.compile(r"\?|\brecommend|\bsuggest|\bshould (?:I|we)\b|\bwant me\b|\bshall (?:I|we)\b|\bI can\b|"
                 r"\bI'll\b|\bI will\b|\bwe could\b|\bnext step|\bto do\b|\bto-do\b|\bTODO\b|"
                 r"\b(?:send|sending|open|opening|file|filing|submit|submitting|raise|raising|report|reporting|"
                 r"propose|proposing)\b(?=[ \t]+\w)", re.I)
SENTENCE = re.compile(r'(?<=[.!?])\s+|\n+')


def owned_owners():
    """github_owner, every owner in repo_owners, and the optional upstream_owned list, from the kit's config."""
    global OWNED  # pylint: disable=global-statement
    if OWNED is None:
        data = kit_config.load()
        owners = {kit_config.need(data, 'github_owner')}
        owners.update((data.get('repo_owners') or {}).values())
        owners.update(data.get('upstream_owned') or [])
        OWNED = frozenset(o.lower() for o in owners if isinstance(o, str) and o)
    return OWNED


def ledger_path():
    global LEDGER  # pylint: disable=global-statement
    if LEDGER is None:
        LEDGER = kit_config.expand(kit_config.load().get('upstream_ledger') or DEFAULT_LEDGER)
    return pathlib.Path(LEDGER)


def owned(owner):
    return (owner or '').lower() in owned_owners()


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def load(ledger=None):
    path = pathlib.Path(ledger) if ledger else ledger_path()
    rows = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            row = json.loads(line)
            row['_at'] = datetime.datetime.fromisoformat(row['at'])
            rows.append(row)
        except (ValueError, KeyError, TypeError):
            continue
    return rows


def latest(ledger=None):
    """The last verdict recorded for each repository: a later hold takes back an earlier go."""
    last = {}
    for r in sorted(load(ledger), key=lambda row: row['_at']):
        last[r.get('repo', '').lower()] = r
    return last


def has_go(repo, ledger=None, days=GO_DAYS):
    cutoff = now() - datetime.timedelta(days=days)
    r = latest(ledger).get(repo.lower())
    return bool(r) and r.get('verdict') == 'go' and r['_at'] >= cutoff


def has_recent_verdict(ledger=None, hours=SUGGEST_HOURS):
    cutoff = now() - datetime.timedelta(hours=hours)
    return any(r['_at'] >= cutoff for r in load(ledger))


REPO_NAME = re.compile(r'\b([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]*[A-Za-z0-9_])')


def proposal_cleared(sentence, ledger=None):
    """A proposal to go upstream is cleared only by a go: for every other project's repository the sentence
    names, a go within GO_DAYS; when it names none, any go within SUGGEST_HOURS. A hold never clears it, and
    a hold recorded after a go takes the go back."""
    named = [f'{o}/{r}' for o, r in REPO_NAME.findall(sentence) if not owned(o) and not o.isdigit()]
    if named:
        return all(has_go(repo, ledger) for repo in named)
    cutoff = now() - datetime.timedelta(hours=SUGGEST_HOURS)
    return any(r.get('verdict') == 'go' and r['_at'] >= cutoff for r in latest(ledger).values())


def proposals(text):
    """Sentences that propose taking something upstream: 'upstream', an object (PR, issue, fix, pin) and a cue."""
    found = []
    for sentence in SENTENCE.split(text or ''):
        if UPSTREAM.search(sentence) and OBJECT.search(sentence) and CUE.search(sentence):
            found.append(sentence.strip())
    return found
