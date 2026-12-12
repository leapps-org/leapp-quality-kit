#!/usr/bin/env python3
"""Record a verdict against the merge bar for one review finding, or list a PR's findings and their verdicts.

    bar_triage.py <repo> <pr>                                      list findings, verdicts and the bar
    bar_triage.py <repo> <pr> <comment id> block --criterion N --natural yes --why "..."
    bar_triage.py <repo> <pr> <comment id> later --issue <issue URL> --why "..."
    bar_triage.py <repo> <pr> <comment id> decline --why "..."
    bar_triage.py <repo> <pr> <comment id> owner-fix --owner-said "<the owner's words>" --why "..."

The comment id is the finding's first comment, the id a reply addresses (the list prints it).
block: the finding meets condition N of the bar on input a device or app writes on its own.
later: below the bar but worth doing, with its follow-up issue. decline: below the bar, not worth it.
owner-fix: below the bar, fixed because the owner asked in their own words.

review_gate.py refuses a merge while a finding has no verdict, and bar_guard.py refuses a push that
answers only below-bar findings. Each verdict is a statement by whoever records it: write what is true.

Exit codes: 0 recorded or listed, 1 refused, 2 could not check.
"""
import argparse
import datetime
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import bar  # noqa: E402
import kit_config  # noqa: E402
import review_gate as gate  # noqa: E402


def listing(repo, number, threads, ledger):
    print(f'{repo} #{number}: review findings and bar verdicts')
    found = [t for t in threads if bar.is_finding(t)]
    if not found:
        print('(no review findings)')
    for thread in found:
        key = bar.finding_id(thread)
        entry = ledger.get(key)
        state = 'resolved' if thread.get('isResolved') else 'open'
        verdict = entry['verdict'] if entry else 'NO VERDICT'
        print(f'- comment {key} at {bar.where(thread)} ({state}): {verdict}')
    print(bar.BAR)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('repo')
    parser.add_argument('pr', type=int)
    parser.add_argument('comment', nargs='?', help="the finding's first comment id")
    parser.add_argument('verdict', nargs='?', choices=bar.VERDICTS)
    parser.add_argument('--criterion', type=int, choices=(1, 2, 3, 4))
    parser.add_argument('--natural', choices=('yes', 'no'),
                        help='does a device or app write this input without anyone building it on purpose?')
    parser.add_argument('--issue')
    parser.add_argument('--owner-said')
    parser.add_argument('--why')
    args = parser.parse_args(argv)
    if (args.comment is None) != (args.verdict is None):
        parser.error('give both a comment id and a verdict, or neither to list')
    repo = args.repo.split('/')[-1]
    try:
        gate.configure(kit_config.load())
        if repo not in gate.KNOWN_REPOS:
            raise gate.CouldNotCheck(f'{repo} is not a repo this gate knows')
        if '/' in args.repo and args.repo.casefold() != f'{gate.owner_for(repo)}/{repo}'.casefold():
            raise gate.CouldNotCheck(f'{args.repo} is not under {gate.owner_for(repo)}, the account the config gives for {repo}')
        threads = gate.read_threads(repo, args.pr)
        ledger = bar.load(gate.ATTESTATIONS, repo, args.pr)
    except (gate.CouldNotCheck, kit_config.ConfigError, bar.LedgerError, KeyError, TypeError) as error:
        print(f'COULD NOT CHECK {repo} #{args.pr}: {error}')
        return 2
    if args.comment is None:
        listing(repo, args.pr, threads, ledger)
        return 0
    thread = next((t for t in threads if bar.finding_id(t) == args.comment), None)
    if thread is None or not bar.is_finding(thread):
        print(f'REFUSED: comment {args.comment} is not the first comment of a review finding on {repo} #{args.pr}')
        return 1
    entry = {'verdict': args.verdict, 'why': args.why or '', 'thread': thread.get('id'), 'at': bar.where(thread),
             'recorded': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')}
    if args.criterion is not None:
        entry['criterion'] = args.criterion
    if args.natural is not None:
        entry['natural'] = args.natural == 'yes'
    if args.issue:
        entry['issue'] = args.issue
    if args.owner_said:
        entry['owner_said'] = args.owner_said
    problem = bar.valid(entry)
    if problem:
        print(f'REFUSED: {problem}\n{bar.BAR}')
        return 1
    ledger[args.comment] = entry
    try:
        bar.save(gate.ATTESTATIONS, repo, args.pr, ledger)
    except OSError as error:
        print(f'COULD NOT CHECK {repo} #{args.pr}: the ledger could not be written ({type(error).__name__})')
        return 2
    print(f'RECORDED {args.verdict} for comment {args.comment} at {bar.where(thread)} on {repo} #{args.pr}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
