"""Decide the order of a round's corpus runs and, with --split, which drive each one reads from.

    python3 plan_run.py <round folder> [--split]

Prints one line per key, tab separated: key, image path, drive ("main" or "mirror"). Tar images
come first, then the rest, each largest first: a LEAPP finds files in a tar by reading through the
archive, and in a zip from its central directory, so the tar runs are the ones that wait on the disk
and that run alone at the end when started last.

With --split, every second key in that order reads from a mirror of the corpus (the "corpus_mirrors"
setting: a list of {"source": ..., "mirror": ...} folders). A key reads from the mirror only when the
mirror holds the same relative path with the same size, and a modified time within one second, as
the corpus file; otherwise it reads from the corpus. The second of slack is because some backup copies
store their modified time in whole seconds only. Reading the same disk from many runs at once makes its head jump
between them, and a second disk takes half of those reads.

A key the registry does not resolve gets drive "unresolved" and the path "-", so the runner reports
it and still runs the others. Exits 1 with a FAIL line when the round or the registry cannot be read.
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import kit_config  # noqa: E402  pylint: disable=wrong-import-position


TAR_TYPES = ('.tar', '.tar.gz', '.tgz')


def fail(message):
    print(f'FAIL {message}')
    sys.exit(1)


def mirrors(data):
    """The corpus_mirrors setting as (source, mirror) path pairs; empty when unset."""
    value = data.get('corpus_mirrors') or []
    if not isinstance(value, list):
        raise kit_config.ConfigError(f'"corpus_mirrors" must be a list in {kit_config.path_of()}')
    pairs = []
    for item in value:
        if not isinstance(item, dict) or not item.get('source') or not item.get('mirror'):
            raise kit_config.ConfigError(f'each "corpus_mirrors" entry needs "source" and "mirror" in {kit_config.path_of()}')
        pairs.append((kit_config.expand(item['source']), kit_config.expand(item['mirror'])))
    return pairs


def mirror_copy(image, pairs):
    """The first mirror copy of image with the same size and a modified time within a second, else None."""
    for source, mirror in pairs:
        try:
            rel = image.relative_to(source)
        except ValueError:
            continue
        copy = mirror / rel
        try:
            a, b = image.stat(), copy.stat()
        except OSError:
            continue
        if a.st_size == b.st_size and abs(a.st_mtime - b.st_mtime) < 1:
            return copy
    return None


def plan(round_dir, split, pairs):
    try:
        rnd = json.loads((round_dir / 'round.json').read_text(encoding='utf-8'))
        keys = [k.strip() for k in (round_dir / 'keys.txt').read_text(encoding='utf-8').splitlines() if k.strip()]
    except (OSError, ValueError) as error:
        fail(f'not a prepared round folder: {round_dir} ({type(error).__name__})')
    registry = Path(rnd['registry'])
    try:
        samples = json.loads(registry.read_text(encoding='utf-8'))['samples']
    except (OSError, ValueError, KeyError) as error:
        fail(f'registry {registry} ({type(error).__name__})')
    rows = []
    for key in keys:
        try:
            image = registry.parent / samples[key]['match']['zip']
        except (KeyError, TypeError):
            rows.append((-2, key, None))  # run_corpus.sh reports this key and runs the rest
            continue
        try:
            size = image.stat().st_size
        except OSError:
            size = -1  # run_corpus.sh reports the missing image for this key
        rows.append((size, key, image))
    rows.sort(key=lambda r: (not str(r[2]).endswith(TAR_TYPES), -r[0], r[1]))
    out = []
    for n, (_, key, image) in enumerate(rows):
        if image is None:
            out.append((key, '-', 'unresolved'))
            continue
        copy = mirror_copy(image, pairs) if split and n % 2 == 1 else None
        out.append((key, copy or image, 'mirror' if copy else 'main'))
    return out


def main(argv):
    args = [a for a in argv if a != '--split']
    if len(args) != 1:
        print(__doc__.strip().splitlines()[2].strip())
        return 2
    split = '--split' in argv
    pairs = []
    if split:
        try:
            pairs = mirrors(kit_config.load())
        except kit_config.ConfigError as error:
            fail(str(error))
        if not pairs:
            fail(f'--split needs "corpus_mirrors" in {kit_config.path_of()}')
    for key, image, drive in plan(Path(args[0]), split, pairs):
        print(f'{key}\t{os.fspath(image)}\t{drive}')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
