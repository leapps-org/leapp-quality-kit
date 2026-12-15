#!/usr/bin/env python3
"""Record a verdict against the merge bar for one review finding, or list a PR's findings and their verdicts.

    bar_triage.py <repo> <pr>                                      list findings, verdicts and the bar
    bar_triage.py <repo> <pr> <comment id> block --criterion N --natural yes --why "..."
    bar_triage.py <repo> <pr> <comment id> later --issue <issue URL> --why "..."
    bar_triage.py <repo> <pr> <comment id> decline --why "..."
    bar_triage.py <repo> <pr> <comment id> owner-fix --owner-said "<the owner's words>" --why "..."
    bar_triage.py <repo> <pr> --withheld <head sha>:<item> <verdict> ...   a finding the Mac report withheld

The comment id is the finding's first comment, the id a reply addresses (the list prints it). A finding the
Mac reviewer kept off the PR has no comment: name it by the head it was raised on and its number in the report's
withheld list. Its verdict lets a push to that head through like a posted finding's; it needs no reply.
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
import re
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
    for key, entry in sorted(ledger.items()):
        if key.startswith('withheld:'):
            _, head, item = key.split(':')
            print(f'- withheld item {item} on {head[:8]} at {entry.get("at")}: {entry["verdict"]}')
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
    parser.add_argument('--withheld', metavar='SHA:ITEM',
                        help='a finding the Mac report on that head withheld, by its number in the list')
    args = parser.parse_intermixed_args(argv)
    if args.withheld is not None:
        if args.verdict is not None:
            parser.error('with --withheld, give the verdict alone, no comment id')
        args.comment, args.verdict = None, args.comment
        if args.verdict not in bar.VERDICTS:
            parser.error(f'the verdict must be one of {", ".join(bar.VERDICTS)}')
    elif (args.comment is None) != (args.verdict is None):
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
    if args.withheld is not None:
        return record_withheld(repo, args, ledger)
    if args.comment is None:
        listing(repo, args.pr, threads, ledger)
        return 0
    thread = next((t for t in threads if bar.finding_id(t) == args.comment), None)
    if thread is None or not bar.is_finding(thread):
        print(f'REFUSED: comment {args.comment} is not the first comment of a review finding on {repo} #{args.pr}')
        return 1
    entry = {'verdict': args.verdict, 'why': args.why or '', 'thread': thread.get('id'), 'at': bar.where(thread),
             'recorded': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')}
    return record(repo, args, ledger, args.comment, entry)


def record_withheld(repo, args, ledger):
    head, _, item = args.withheld.partition(':')
    if not re.fullmatch(r'[0-9a-f]{40}', head) or not re.fullmatch(r'[0-9]{1,6}', item):
        print('REFUSED: --withheld takes the full head sha and the item number, as <sha>:<n>')
        return 1
    report = gate.mac_store(repo).parent / 'reports' / f'PR-{args.pr}-{head}.md'
    try:
        found = bar.withheld_findings(report.read_text(encoding='utf-8'))
    except OSError as error:
        print(f'COULD NOT CHECK {repo} #{args.pr}: the Mac report {report} could not be read ({type(error).__name__})')
        return 2
    if int(item) not in found:
        print(f'REFUSED: the Mac report on {head} withheld no finding numbered {item}')
        return 1
    entry = {'verdict': args.verdict, 'why': args.why or '', 'at': found[int(item)], 'withheld_from': str(report),
             'recorded': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')}
    return record(repo, args, ledger, bar.withheld_key(head, int(item)), entry)


def record(repo, args, ledger, key, entry):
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
    ledger[key] = entry
    try:
        bar.save(gate.ATTESTATIONS, repo, args.pr, ledger)
    except OSError as error:
        print(f'COULD NOT CHECK {repo} #{args.pr}: the ledger could not be written ({type(error).__name__})')
        return 2
    what = f'comment {key}' if args.withheld is None else f'withheld item {key.rsplit(":", 1)[1]} on {key.split(":")[1]}'
    print(f'RECORDED {args.verdict} for {what} at {entry["at"]} on {repo} #{args.pr}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
