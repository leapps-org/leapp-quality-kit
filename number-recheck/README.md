# Number re-check

Re-checks every `sample_data` row count a LEAPP core declares, against `origin/main`.

`recheck.py` wraps the core's own `admin/scripts/validate_sample_data.py --run KEY`, which parses
one corpus key end to end, refuses a count from a run that did not finish, caught a database error
or had a capability disabled, and compares each artifact's LAVA row count with its `sample_data`.
The wrapper adds:

- a clean detached worktree of `origin/main`, so the counts describe main and not a checkout
  someone is editing;
- every key the core cites, resolved to the `samples.json` that registers it, through the corpus
  roots catalog named by `corpus_roots` in the kit's config;
- several keys at once, each with its own HOME, TMPDIR and log;
- one report grouped by module, with each key matched, drifted or could not check. A key that could
  not be checked is never counted as a pass.

It edits no module. It files issues only when asked.

    python3 number-recheck/recheck.py --core ALEAPP [--keys k1 k2] [--jobs 6] [--out DIR] [--file-issues [--dry-run]]

The core checkout is read from `<repos_dir>/<core>`. Output goes to
`<work_dir>/number-recheck/<core> <stamp>/`: `report.md`, `results.json`, and per key
`keys/<key>/validate.log` plus the tool's own run log in `keys/<key>/tmp/`.

## Corpus roots catalog

`corpus_roots` points at a JSON file that lists where the registries are:

```json
{
  "version": 2,
  "roots": [
    {"path": "/path/to/corpus", "registry_pattern": "*/samples.json", "exclude_top_level": ["Vehicles"]},
    {"path": "/path/to/corpus/Vehicles", "registries": ["samples.json"]}
  ]
}
```

Each registry is `{"version": 1, "samples": {"<key>": {"match": {"zip": "<file relative to the registry>", "sha256": "..."}, ...}}}`.

## Reader versions

A core can pin a reader to one git commit (ALEAPP does, in `requirements-msl-lock.txt`). Before the run
the check compares those commits with the ones installed for the Python that runs it. When any differ,
a different count or an error in a module that imports one of those readers is listed in the report
under "Reader versions that differ" and never filed. A key
with no other difference is then "could not check", not matched. To check those modules, run the core's
`admin/scripts/install_requirements.py` with that Python, then run the keys again.

## Prove it can fail before you trust it

Run it once on two keys you know match. Then, in a throwaway worktree, raise one declared count
and call `recheck.check_key` on that tree. On ALEAPP (26 November 2026) a count raised from 1 to 8
came back as status "drifted", declared 8, actual 1, with no run errors. A missing optional
dependency (`sqlcipher3`) made two keys "could not check" before it was installed, which is the
other outcome you want to see once.

## Issue filing

`--file-issues` files one `audit-queue` issue in `<github_owner>/<core>` per module with drift on a
trusted key, and lists any unconfirmed drift for that module beside it. Drift on untrusted keys alone
files nothing. Each issue body ends with a hidden marker `<!-- number-recheck module=NAME -->`, and a
module with an open issue carrying its marker is skipped, so repeated runs do not file duplicates.
`--dry-run` prints what would be filed. A count declared for a run with an input the unattended run
does not have is listed under "needs an input" and never filed. The check reads that from the
`sample_data` value only: "with the ... key", "encrypted iTunes backup", "credential supplied", a
tool option ("with --keychain"), "run -t raw on <file>", "run as raw input" or "run on ... alone". A
condition stated only in the notes is not seen, so put it in the value.

## The tool run log

The validator leaves the tool's own run log in each key's `tmp` folder, and the re-check reads it per
artifact (the "artifact started", "artifact completed" and "artifact failed after" lines every core
prints):

- An artifact that raised, or whose block never ended, on a key it declares a count for makes the key
  "drifted" and is filed with its module, even when the declared count was 0. A `ModuleNotFoundError`
  or `ImportError` is this Mac's environment, so that key becomes "could not check" instead.
- A declared 0 from an artifact that logged "No file found" still matches, but is counted per module
  in the report, because it checks nothing. A drift to 0 says so when the artifact logged it.
- A key with no tool log is listed, so the two checks above are never read as passed for it.
- The validator distrusts a whole key when any artifact caught a database error ("no such column" and
  the like). The re-check pins each caught line on the artifact whose block printed it, using the
  validator's own `CAUGHT_ERROR_RE` read from the tree, and then distrusts only those artifacts: they
  are listed in the report and the rest of the key is checked. If a reported line is not found in
  exactly one block, the key stays "could not check".

A key one registry holds is not reported as "not in the registry" by the run of a key from another.

## Weekly run

`weekly.sh` runs every core in `recheck_weekly_cores` with `--file-issues`, using the `python`
interpreter from the config, and logs to `<work_dir>/number-recheck/weekly.log`. A missing corpus
roots catalog is logged as "could not check" and exits 2. It uses `caffeinate`, so it is written for
macOS; start it from a launch agent or cron entry.

Since 2026-11-29 it runs weekly on ALEAPP, iLEAPP, RLEAPP and DLEAPP.
