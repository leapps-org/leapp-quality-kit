#!/usr/bin/env python3
"""Record whether a defect goes to another project's repository (lesson: contain-it-on-our-side-before-going-upstream).

    upstream_triage.py                       list recorded verdicts
    upstream_triage.py <owner/repo> go   --seen <corpus key or case, or none> --writer-produced yes|no
                                         --local-guard <"impossible: why" or what guards it on our side>
                                         --why "..." [--owner-said "<the owner's words>"] [--pin-move <our PR URL>]
    upstream_triage.py <owner/repo> hold --why "..." [--seen ...] [--writer-produced ...] [--local-guard ...]

go is recorded only when
  - --owner-said gives the owner's own words asking for it, or
  - --pin-move names a PR in one of our repositories that moves the pin anyway, or
  - (1) --seen names real evidence or --writer-produced is yes, and
    (2) --local-guard starts with "impossible:" (our side cannot contain it to the affected record).
hold records a decision to keep it on our side. Either verdict clears a proposal in text for a few hours;
only go lets upstream_guard.py through a fork, PR or issue on that repository.

Each verdict is a statement by whoever records it: write what is true. Exit: 0 recorded or listed, 1 refused.
"""
import argparse
import json
import re
import sys

import upstream_policy as policy

OWNED_PR = re.compile(r'github\.com/([^/\s]+)/[^/\s]+/pull/\d+', re.I)


def listing():
    rows = policy.load()
    if not rows:
        print('(no upstream verdicts recorded)')
    for r in rows:
        print(f"{r['at']}  {r['verdict']:4}  {r['repo']}  {r.get('why', '')}")
    return 0


def refuse(message):
    print(f'refused: {message}', file=sys.stderr)
    return 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        return listing()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('repo')
    p.add_argument('verdict', choices=('go', 'hold'))
    p.add_argument('--seen')
    p.add_argument('--writer-produced', choices=('yes', 'no'))
    p.add_argument('--local-guard')
    p.add_argument('--why', required=True)
    p.add_argument('--owner-said')
    p.add_argument('--pin-move')
    a = p.parse_args(argv)

    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+', a.repo):
        return refuse('repo must be owner/name')
    if policy.owned(a.repo.split('/')[0]):
        return refuse(f'{a.repo} is ours; the upstream rule covers other projects only')
    if not a.why.strip():
        return refuse('--why is empty')

    basis = None
    if a.verdict == 'go':
        if a.owner_said and a.owner_said.strip():
            basis = 'owner-said'
        elif a.pin_move:
            m = OWNED_PR.search(a.pin_move)
            if not (m and policy.owned(m.group(1))):
                return refuse('--pin-move must be a PR URL in one of our repositories')
            basis = 'pin-move'
        else:
            if not (a.seen and a.writer_produced and a.local_guard):
                return refuse('go needs --seen, --writer-produced and --local-guard '
                              '(or --owner-said, or --pin-move)')
            seen = a.seen.strip().lower() not in ('', 'none', 'no', 'n/a', 'not seen')
            if not (seen or a.writer_produced == 'yes'):
                return refuse('condition 1 fails: not seen on real evidence and the trigger is not something '
                              'the app or OS writes on its own. Guard it on our side and record hold.')
            if not a.local_guard.strip().lower().startswith('impossible:'):
                return refuse('condition 2 fails: our side can contain it. Guard it on our side and record hold.')
            basis = 'conditions'

    row = {'at': policy.now().isoformat(timespec='seconds'), 'repo': a.repo, 'verdict': a.verdict,
           'basis': basis, 'seen': a.seen, 'writer_produced': a.writer_produced, 'local_guard': a.local_guard,
           'owner_said': a.owner_said, 'pin_move': a.pin_move, 'why': a.why.strip()}
    policy.ledger_path().parent.mkdir(parents=True, exist_ok=True)
    with policy.ledger_path().open('a', encoding='utf-8') as fh:
        fh.write(json.dumps(row) + '\n')
    print(f"recorded {a.verdict} for {a.repo}" + (f' ({basis})' if basis else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
