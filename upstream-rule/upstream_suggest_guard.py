#!/usr/bin/env python3
"""Stop hook: the upstream rule on what a turn proposes (lesson: contain-it-on-our-side-before-going-upstream).

Blocks the stop once when this turn's closing text, a wrap_up ask or button, or an AskUserQuestion proposes
taking something upstream (a sentence with "upstream", an object such as PR, issue, fix or pin, and a cue
such as a question, "recommend", "send" or "open") and no go verdict from upstream_triage.py covers it
(a go for each other project's repository it names, or any go in the last few hours when it names none;
a hold never clears a proposal). It matches wording, so it can misfire; that is why it blocks once and never loops
(stop_hook_active). Fails open on any error.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import upstream_policy as policy  # noqa: E402

# the path this hook was started by (a symlink stays a symlink), so the message names a command that works
TRIAGE = pathlib.Path(__file__).absolute().parent / 'upstream_triage.py'


def is_real_user(entry):
    if entry.get('type') != 'user':
        return False
    content = (entry.get('message') or {}).get('content')
    if isinstance(content, str):
        return True
    if isinstance(content, list):
        return not any(isinstance(b, dict) and b.get('type') == 'tool_result' for b in content)
    return False


def turn_entries(path):
    entries = []
    with open(path, encoding='utf-8') as fh:
        for line in fh:
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue
    start = 0
    for i, e in enumerate(entries):
        if is_real_user(e):
            start = i + 1
    return entries[start:]


def turn_text(data):
    final_text = ''
    asks = []
    path = data.get('transcript_path')
    if path:
        for e in turn_entries(path):
            if e.get('type') != 'assistant':
                continue
            for b in (e.get('message') or {}).get('content') or []:
                if not isinstance(b, dict):
                    continue
                if b.get('type') == 'text' and b.get('text', '').strip():
                    final_text = b['text']
                elif b.get('type') == 'tool_use':
                    name = b.get('name', '')
                    inp = b.get('input') or {}
                    if name.endswith('wrap_up'):
                        asks.append(inp.get('ask') or '')
                        asks.extend(a.get('label', '') for a in inp.get('actions') or [] if isinstance(a, dict))
                    elif name == 'AskUserQuestion':
                        asks.append(json.dumps(inp))
    if data.get('last_assistant_message'):
        final_text = data['last_assistant_message']
    return final_text + '\n' + '\n'.join(asks)


def main():
    data = json.load(sys.stdin)
    if data.get('stop_hook_active'):
        return 0
    found = [f for f in policy.proposals(turn_text(data)) if not policy.proposal_cleared(f)]
    if not found:
        return 0
    print(json.dumps({
        'decision': 'block',
        'reason': (
            'Standing rule (contain-it-on-our-side-before-going-upstream): this turn proposes taking something '
            f'upstream ("{found[0][:160]}") and no go verdict covers it (a hold does not). Take a defect upstream only when (1) it '
            'occurred on real evidence or its trigger is something the app or OS writes on its own, and (2) our '
            'side cannot contain it to the affected record; or the owner asked in their own words; or a pin move '
            f'happening anyway needs it. Record the verdict with python3 {TRIAGE} '
            '<owner/repo> go|hold --why "..." and keep the proposal only on go; otherwise rewrite the closing '
            'message to keep it on our side. If the text only mentions upstream and proposes nothing, stop again.'
        ),
    }))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:  # pylint: disable=broad-exception-caught  # fail open: never wedge a session
        sys.exit(0)
