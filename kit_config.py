"""Load the kit's settings: one JSON file shared by every tool in this repository.

The file is found at $LEAPP_QUALITY_CONFIG, or else ~/.config/leapp-quality-kit/config.json.
Copy config.example.json there and fill it in. Nothing in this repository hardcodes an account,
a corpus path or a repository list.
"""
import json
import os
from pathlib import Path

DEFAULT = Path.home() / '.config' / 'leapp-quality-kit' / 'config.json'


class ConfigError(Exception):
    """The config file is missing or lacks a setting a tool needs."""


def path_of():
    return Path(os.environ.get('LEAPP_QUALITY_CONFIG') or DEFAULT).expanduser()


def load():
    where = path_of()
    try:
        data = json.loads(where.read_text(encoding='utf-8'))
    except OSError as error:
        raise ConfigError(f'no config at {where}; copy config.example.json there') from error
    except ValueError as error:
        raise ConfigError(f'{where} is not valid JSON') from error
    if not isinstance(data, dict):
        raise ConfigError(f'{where} must hold a JSON object')
    return data


def need(data, name):
    if name not in data or data[name] in (None, '', [], {}):
        raise ConfigError(f'set "{name}" in {path_of()}')
    return data[name]


def expand(text):
    return Path(os.path.expandvars(str(text))).expanduser()


NOTES_AUDIT_DEFAULTS = {
    'input_dir': '{work_dir}/notes-audit-input',
    'findings_dir': '{work_dir}/notes-audit-findings/{date} round {round} ({core})',
    'ledger': '{kit}/notes-audit/audited.json',
}


def notes_audit(data):
    """The notes audit's folders from the optional "notes_audit" block, with defaults under work_dir.

    Returns input_dir and ledger as paths, findings_dir as a template with {date}, {round} and
    {core}, and findings_marker: the fixed text of the findings folder that the leak check looks for
    and that a round folder must stay out of.
    """
    block = data.get('notes_audit') or {}
    if not isinstance(block, dict):
        raise ConfigError(f'"notes_audit" must be an object in {path_of()}')
    fill = {'work_dir': str(expand(need(data, 'work_dir'))), 'kit': str(Path(__file__).resolve().parent)}
    text = {name: str(block.get(name) or default) for name, default in NOTES_AUDIT_DEFAULTS.items()}
    for name in ('input_dir', 'ledger', 'findings_dir'):
        for key, value in fill.items():
            text[name] = text[name].replace('{' + key + '}', value)
    fixed = str(expand(text['findings_dir'].split('{', 1)[0]))
    marker = next((part.strip() for part in reversed(Path(fixed).parts) if part.strip()), '')
    if len(marker) < 4:
        raise ConfigError(f'"notes_audit.findings_dir" needs a fixed folder name before its first field in {path_of()}')
    input_dir = expand(text['input_dir'])
    # The marker is searched for in every blind checker's reads, so it must not also name a folder the
    # round lives under (for example "Downloads" when the findings template starts with a date).
    if marker.lower() in str(input_dir).lower():
        raise ConfigError(f'"notes_audit.findings_dir" folder name "{marker}" also appears in the input folder '
                          f'{input_dir}; give the findings folder its own fixed name in {path_of()}')
    return {'input_dir': input_dir, 'ledger': expand(text['ledger']),
            'findings_dir': text['findings_dir'], 'findings_marker': marker}


def notes_audit_leak(data):
    """Reads that would let a blind checker see the audit, the kit, transcripts, a local core checkout
    or the repo's history. Used by score.py on tool calls and by prepare.py on the round folder."""
    import re
    paths = notes_audit(data)
    words = paths['findings_marker'].split()
    # "LEAPP review" also as LEAPP\ review, LEAPP\ \ review, or a glob that starts with its first word.
    # Not preceded by a letter or digit, so a report-folder glob such as ALEAPP* is not read as LEAPP*.
    marker = r'(?<![A-Za-z0-9])' + r'(?:\\?\s+)'.join(re.escape(word) for word in words)
    glob = (r'(?<![A-Za-z0-9])' + re.escape(words[0]) + r'[*?\[]|') if len(words) > 1 else ''
    repos_dir = data.get('repos_dir')
    checkout = (re.escape(expand(repos_dir).name) + r'/[A-Za-z]*LEAPP|') if repos_dir else ''
    owner = re.escape(str(need(data, 'github_owner')))
    # A core repository under the owner (its PRs, issues and history can hold an earlier audit). The owner's
    # other public repositories, such as an app's own source, are what an auditor is meant to read.
    core = owner + r'/[A-Za-z]*LEAPP(?![A-Za-z0-9_-])'
    # The ledger by its configured file name too, in case it is not called audited.json.
    ledger = re.escape(paths['ledger'].name) + '|'
    return re.compile(r'Findings\.md|results\.json|args\.json|round\.json|audited\.json|' + ledger + r'leapp-quality-kit|'
                      r'leapp-notes-audit(?!-input)|leapp-review-gate|' + marker + '|' + glob + checkout +
                      r'journal\.jsonl|\.claude/projects/[^ ]*/(subagents|[0-9a-f-]{36}\.jsonl)|/[A-Za-z]*LEAPP/(\.git|scripts|admin)|'
                      r'github\.com/' + core + r'|githubusercontent\.com/' + core + r'|repos/' + core + r'|'
                      r'gh pr|gh api|gh issue', re.I)


def unread_columns(data):
    """The unread-column list's settings from the optional "unread_columns" block.

    Returns out_dir as a path, by default <work_dir>/unread-columns."""
    block = data.get('unread_columns') or {}
    if not isinstance(block, dict):
        raise ConfigError(f'"unread_columns" must be an object in {path_of()}')
    text = str(block.get('out_dir') or '{work_dir}/unread-columns')
    text = text.replace('{work_dir}', str(expand(need(data, 'work_dir'))))
    return {'out_dir': expand(text)}


SPOT_CHECK_DEFAULTS = {
    'every': 10,
    'copies_dir': '{work_dir}/leapp-audit-input',
    'keys_dir': '{work_dir}/auditor-spot-check/keys',
    'ledger': '{work_dir}/auditor-spot-check/ledger.jsonl',
}


def spot_check(data):
    """The auditor spot-check's settings from the optional "spot_check" block, with defaults under work_dir.

    every: about one auditor run in this many is spot-checked. copies_dir: where the module copies the
    auditor reads are made. keys_dir: the answer keys (which sentence was planted). ledger: one JSON line
    per scored run. The answer keys and the ledger must stay outside the copies folder, which the auditor reads.
    """
    block = data.get('spot_check') or {}
    if not isinstance(block, dict):
        raise ConfigError(f'"spot_check" must be an object in {path_of()}')
    work_dir = str(expand(need(data, 'work_dir')))
    paths = {}
    for name in ('copies_dir', 'keys_dir', 'ledger'):
        text = str(block.get(name) or SPOT_CHECK_DEFAULTS[name]).replace('{work_dir}', work_dir)
        paths[name] = expand(text)
    every = block.get('every', SPOT_CHECK_DEFAULTS['every'])
    if isinstance(every, bool) or not isinstance(every, int) or every < 1:
        raise ConfigError(f'"spot_check.every" must be a whole number of 1 or more in {path_of()}')
    copies = paths['copies_dir'].resolve()
    for name in ('keys_dir', 'ledger'):
        where = paths[name].resolve()
        if where == copies or copies in where.parents or where in copies.parents:
            raise ConfigError(f'"spot_check.{name}" must sit outside "spot_check.copies_dir" in {path_of()}, '
                              'because the auditor reads the copies folder')
    return {'every': every, **paths}
