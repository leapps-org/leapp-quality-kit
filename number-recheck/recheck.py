#!/usr/bin/env python3
"""Re-check every sample_data row count a LEAPP core declares, against main.

This is a thin wrapper over the core's own admin/scripts/validate_sample_data.py --run KEY,
which parses one corpus key end to end, refuses a count from a run that did not finish or
that caught a database error, and compares each artifact's LAVA row count with its
sample_data. This script adds what that check does not do on its own:

- a clean detached worktree of origin/main, so the counts describe main and not a checkout
  someone is editing;
- every key the core cites, each resolved to the samples.json that registers it;
- several keys at once, each with its own HOME, temp folder and log;
- one report grouped by module, with every key sorted into matched, drifted or could not
  check. A key that could not be checked is never counted as a pass.

It never edits a module and, by default, never files an issue.

Usage:
    recheck.py --core ALEAPP [--keys k1 k2] [--jobs 6] [--out DIR]
"""
import argparse
import ast
import concurrent.futures
import datetime
import functools
import importlib.metadata
import json
import os
import re

import site
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import kit_config  # noqa: E402

# Set from the kit's config file in main(): where the core checkouts are, and the corpus roots catalog.
GITHUB = None
CORPUS_ROOTS = None
MISMATCH_RE = re.compile(r"ERROR\s+(?P<module>[^:\s]+):(?P<artifact>\S+) declares (?P<declared>\d+) "
                         r"row\(s\) for '(?P<key>[^']+)' but the run's LAVA output holds (?P<actual>\d+)")
SUMMARY_RE = re.compile(r"(\d+) error\(s\), (\d+) warning\(s\)")
NOT_REGISTERED_RE = re.compile(r"corpus '(?P<key>[^']+)' is cited by \d+ artifact\(s\) but is not in the registry")


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False, **kw)


def registries():
    """Every samples.json the corpus roots name, in a fixed order."""
    roots = json.loads(CORPUS_ROOTS.read_text(encoding="utf-8"))
    found = []
    for root in roots["roots"]:
        base = Path(root["path"])
        if "registries" in root:
            found += [base / r for r in root["registries"]]
        else:
            skip = set(root.get("exclude_top_level", []))
            found += [p for p in sorted(base.glob(root.get("registry_pattern", "*/samples.json")))
                      if p.parent.name not in skip]
    return [p for p in found if p.is_file()]


def target(reg, entry):
    """The file an entry points at, resolved, so two registries naming one file agree."""
    rel = (entry.get("match") or {}).get("zip")
    return (reg.parent / rel).resolve() if rel else None


def key_registry():
    """Corpus key to the registry that holds it. A key in two registries keeps the first."""
    out, entries, dupes = {}, {}, []
    for reg in registries():
        for key, entry in json.loads(reg.read_text(encoding="utf-8")).get("samples", {}).items():
            if key in out:
                # A unified registry repeats its collections' entries; only a different entry matters.
                if target(reg, entry) != target(out[key], entries[key]):
                    dupes.append((key, str(reg)))
            else:
                out[key], entries[key] = reg, entry
    return out, dupes


def cited_keys(tree):
    """Every corpus key the core's artifacts cite in sample_data, with how many artifacts cite it."""
    counts = {}
    for path in sorted((tree / "scripts" / "artifacts").glob("*.py")):
        try:
            module = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in module.body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "__artifacts_v2__":
                try:
                    block = ast.literal_eval(node.value)
                except ValueError:
                    continue
                for info in block.values():
                    for key in (info.get("sample_data") or {}) if isinstance(info, dict) else ():
                        counts[key] = counts.get(key, 0) + 1
    return counts


# A count measured with an input the unattended run does not have: "with the recovery key", an
# encrypted iTunes backup read with its password, "credential supplied", a tool option such as
# "with --keychain", a different input named as "run -t raw on <file>" or "run as raw input", or part
# of the image, as "run on the diagnostic files alone".
NEEDS_INPUT_RE = re.compile(r"\bwith (?:the|a|an) [^|]*\bkey\b|\bencrypted iTunes backup\b"
                            r"|\bcredential supplied\b|\bwith --[a-z][\w-]*|\brun -t \w+ on\b"
                            r"|\brun as raw input\b|\brun on [^|]*\balone\b", re.I)
# The validator's own row-count read (validate_sample_data.py ROW_COUNT_RE, first match wins).
ROW_COUNT_RE = re.compile(r"(\d[\d,]*)\s+rows?\b", re.I)


@functools.lru_cache(maxsize=None)
def sample_values(tree):
    """(module file, artifact key, corpus key, value) for every sample_data value the core declares.
    Read once per tree; the tree is a detached worktree nobody edits during the run."""
    out = []
    for path in sorted((tree / "scripts" / "artifacts").glob("*.py")):
        try:
            module = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in module.body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "__artifacts_v2__":
                try:
                    block = ast.literal_eval(node.value)
                except ValueError:
                    continue
                for art, info in block.items():
                    for key, value in ((info.get("sample_data") or {}) if isinstance(info, dict) else {}).items():
                        out.append((path.name, art, key, str(value)))
    return tuple(out)


def conditional_counts(tree):
    """(module file, artifact key, corpus key) for every sample_data value declared for a run with an
    input the unattended run does not have, such as "with the recovery key"."""
    return {(m, a, k) for m, a, k, v in sample_values(tree) if NEEDS_INPUT_RE.search(v)}


def declared_counts(tree, key):
    """artifact key -> (module file, declared row count) for one corpus key, read as the validator reads it."""
    out = {}
    for module, art, k, value in sample_values(tree):
        match = ROW_COUNT_RE.search(value) if k == key else None
        if match:
            out[art] = (module, int(match.group(1).replace(",", "")))
    return out


# A git dependency a core pins to one commit: "name @ git+https://...@<40 hex>".
GIT_PIN_RE = re.compile(r"^\s*(?P<name>[A-Za-z0-9][\w.-]*)\s*@\s*git\+\S+@(?P<commit>[0-9a-f]{40})\b", re.M)


def import_name(name):
    return name.lower().replace("-", "_").replace(".", "_")


def git_pins(tree):
    """import name -> commit, for every git dependency the core's requirements files pin."""
    pins = {}
    for path in sorted(Path(tree).glob("requirements*.txt")):
        for m in GIT_PIN_RE.finditer(path.read_text(encoding="utf-8")):
            pins[import_name(m.group("name"))] = m.group("commit")
    return pins


def installed_commit(name):
    """The commit pip recorded for an installed git dependency, or None when it is not installed or
    was not installed from git. The run uses this same Python and user base."""
    try:
        text = importlib.metadata.distribution(name).read_text("direct_url.json")
        return json.loads(text or "{}").get("vcs_info", {}).get("commit_id")
    except (importlib.metadata.PackageNotFoundError, ValueError):
        return None


def stale_pins(tree):
    """import name -> (pinned commit, installed commit or None) where the two differ."""
    pairs = {name: (commit, installed_commit(name)) for name, commit in git_pins(tree).items()}
    return {name: pair for name, pair in pairs.items() if pair[0] != pair[1]}


def imports_of(path):
    """Every module name a file imports, at the top or inside a function, and by import_module('x')."""
    try:
        parsed = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return set()
    names = set()
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
        elif (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
              and isinstance(node.args[0].value, str)
              and getattr(node.func, "attr", getattr(node.func, "id", "")) in ("import_module", "__import__")):
            names.add(node.args[0].value)
    return names


def modules_using(tree, packages):
    """Artifact files that import one of the packages, directly or through the core's own code."""
    tree = Path(tree)
    artifacts = sorted((tree / "scripts" / "artifacts").glob("*.py"))
    imports, todo = {}, list(artifacts)
    while todo:
        path = todo.pop()
        if path not in imports:
            names = imports_of(path)
            own = {p for p in (tree / (name.replace(".", "/") + ".py") for name in names) if p.is_file()}
            imports[path] = (any(name.split(".")[0] in packages for name in names), own)
            todo.extend(own)
    using = {path for path, (direct, _) in imports.items() if direct}
    grew = True
    while grew:     # until no more files are added, so an import cycle cannot hide one
        more = {path for path, (_, own) in imports.items() if path not in using and own & using}
        using |= more
        grew = bool(more)
    return {p.name for p in artifacts if p in using}


# The per-artifact lines every core's main script logs (aleapp.py, ileapp.py, rleapp.py, vleapp.py,
# dleapp.py): "[n/N] name [module] artifact started at ...", or "[-] name [module] ..." for the
# unnumbered ones, then "name [module] artifact completed in ..." or "... artifact failed after ...".
STARTED_RE = re.compile(r"^\[(?:\d+/\d+|-)\] (?P<art>\S+) \[(?P<module>[^\]]+)\] artifact started at ")
ENDED_RE = re.compile(r"^(?P<art>\S+) \[(?P<module>[^\]]+)\] artifact (?P<how>completed in|failed after) ")
EXCEPTION_RE = re.compile(r"^(?P<name>[A-Za-z_][\w.]*(?:Error|Exception|Interrupt))(?::|$)")
ENVIRONMENT_ERRORS = ("ModuleNotFoundError", "ImportError")


def parse_tool_log(text):
    """artifact key -> {"module", "failed", "no_file", "error"} from a tool run log. An artifact whose
    block never ends is recorded as failed."""
    out, current = {}, None
    for line in text.splitlines():
        started = STARTED_RE.match(line)
        if started:
            current = started.group("art")
            out[current] = {"module": started.group("module"), "failed": True, "no_file": False, "error": None}
            continue
        if current is None:
            continue
        ended = ENDED_RE.match(line)
        if ended and ended.group("art") == current:
            out[current]["failed"] = ended.group("how") == "failed after"
            current = None
            continue
        if line.strip() == "No file found":
            out[current]["no_file"] = True
        exception = EXCEPTION_RE.match(line.strip())
        if exception:
            out[current]["error"] = line.strip()[:300]
    return out


def tool_log_findings(tree, key, blocks):
    """Crashes and hollow zeros among the artifacts that declare a count for this key, from
    parse_tool_log's blocks. Returns (crashes, hollow, environment), each a list of dicts."""
    crashes, hollow, environment = [], [], []
    conditional = conditional_counts(tree)
    for art, (module, declared) in sorted(declared_counts(tree, key).items()):
        block = blocks.get(art)
        # A count that needs an input this run lacks is reported on the needs-input path; the
        # artifact failing for want of that input says nothing about a regression.
        if block is None or (module, art, key) in conditional:
            continue
        row = {"module": module, "artifact": art, "key": key, "declared": declared, "error": block["error"]}
        if block["failed"]:
            raised = EXCEPTION_RE.match(block["error"] or "")
            name = raised.group("name") if raised else ""
            (environment if name.split(".")[-1] in ENVIRONMENT_ERRORS else crashes).append(row)
        elif declared == 0 and block["no_file"]:
            hollow.append(row)
    return crashes, hollow, environment


GUARD_RE = re.compile(r"an artifact caught a database error, so any short table below may be the error "
                      r"and not the evidence: (?P<line>.*)$")
FURTHER_RE = re.compile(r"(?P<n>\d+) further caught database error\(s\)")


@functools.lru_cache(maxsize=None)
def caught_error_re(tree):
    """The validator's own CAUGHT_ERROR_RE, read from the tree without importing it, so the kit
    keeps no copy of the pattern. None when the tree's validator has no such literal."""
    try:
        parsed = ast.parse((Path(tree) / "admin/scripts/validate_sample_data.py").read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return None
    for node in parsed.body:
        if (isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "CAUGHT_ERROR_RE" for t in node.targets)
                and isinstance(node.value, ast.Call) and node.value.args):
            try:
                pattern = ast.literal_eval(node.value.args[0])
                return re.compile(pattern, re.I) if isinstance(pattern, str) else None
            except (ValueError, TypeError, re.error):
                return None  # not a pattern the kit can rebuild, so the key-wide guard stays
    return None


def blame_database_errors(run_lines, log_text, caught):
    """The validator distrusts a whole key when any artifact caught a database error. Pin each
    caught line on the artifact whose tool-log block printed it. Returns (artifact -> first caught
    line, the run_lines left) when every reported line is pinned, else (None, run_lines)."""
    guard = [l for l in run_lines if GUARD_RE.search(l) or FURTHER_RE.search(l)]
    if not guard or caught is None:
        return None, run_lines
    blamed, distinct, current = {}, set(), None
    for line in log_text.splitlines():
        started = STARTED_RE.match(line)
        if started:
            current = started.group("art")
            continue
        ended = ENDED_RE.match(line)
        if ended and ended.group("art") == current:
            current = None
            continue
        if caught.search(line):
            if current is None:
                return None, run_lines  # a caught line outside any artifact block
            distinct.add(line.strip())
            blamed.setdefault(current, line.strip())
    reported = [m.group("line").strip() for l in guard if (m := GUARD_RE.search(l))]
    further = sum(int(m.group("n")) for l in guard if (m := FURTHER_RE.search(l)))
    if any(r not in distinct for r in reported) or len(distinct) != len(reported) + further:
        return None, run_lines
    return blamed, [l for l in run_lines if l not in guard]


def check_key(tree, key, registry, workdir, userbase, stale_modules=frozenset()):
    """Run the core's own validator on one key. Returns a result dict. A difference in one of
    stale_modules is set aside: it ran with a reader version the core does not pin."""
    keydir = workdir / "keys" / key
    keydir.mkdir(parents=True, exist_ok=True)
    (keydir / "home").mkdir(exist_ok=True)
    (keydir / "tmp").mkdir(exist_ok=True)
    env = dict(os.environ, HOME=str(keydir / "home"), PYTHONUSERBASE=userbase,
               TMPDIR=str(keydir / "tmp"), PYTHONDONTWRITEBYTECODE="1")
    started = datetime.datetime.now(datetime.timezone.utc)
    done = run([sys.executable, "admin/scripts/validate_sample_data.py", "--registry", str(registry),
                "--run", key], cwd=str(tree), env=env)
    seconds = round((datetime.datetime.now(datetime.timezone.utc) - started).total_seconds())
    text = (done.stdout or "") + (done.stderr or "")
    (keydir / "validate.log").write_text(text, encoding="utf-8")
    conditional = conditional_counts(tree)
    found = [m.groupdict() for m in MISMATCH_RE.finditer(text)]
    needs_input = [d for d in found if (d["module"], d["artifact"], key) in conditional]
    drifts = [d for d in found if (d["module"], d["artifact"], key) not in conditional]
    run_lines = [line.strip() for line in text.splitlines()
                 if "ERROR" in line and f"--run '{key}'" in line and not MISMATCH_RE.search(line)]
    other_errors = [line.strip() for line in text.splitlines()
                    if "ERROR" in line and not MISMATCH_RE.search(line) and f"--run '{key}'" not in line]
    compared = re.search(rf"--run '{re.escape(key)}': compared (\d+) artifact", text)
    summary = SUMMARY_RE.search(text)
    # The tool's own run log, which the validator leaves in TMPDIR: an artifact that raised, and a
    # declared 0 from an artifact that found no input file, are visible only there.
    logs = sorted((keydir / "tmp").glob(f"*-validate-{key}.log"))
    crashes, hollow, environment, db_errors = [], [], [], []
    if logs:
        log_text = logs[-1].read_text(encoding="utf-8", errors="replace")
        blocks = parse_tool_log(log_text)
        blamed, run_lines = blame_database_errors(run_lines, log_text, caught_error_re(tree))
        if blamed:
            # Only the artifacts that caught the error lose their check; the rest of the key stands.
            for art, line in sorted(blamed.items()):
                db_errors.append({"artifact": art, "module": (blocks.get(art) or {}).get("module"),
                                  "key": key, "line": line[:300],
                                  "drifts": [d for d in drifts if d["artifact"] == art]})
            drifts = [d for d in drifts if d["artifact"] not in blamed]
        crashes, hollow, environment = tool_log_findings(tree, key, blocks)
        crashes = [c for c in crashes if not any(e["artifact"] == c["artifact"] for e in db_errors)]
        run_lines += [f"--run '{key}': {e['artifact']} raised {e['error'] or 'an error'} "
                      "(a dependency this Mac lacks, so its count says nothing)" for e in environment]
        for d in drifts + needs_input:
            block = blocks.get(d["artifact"])
            if d["actual"] == "0" and block and block["no_file"]:
                d["no_file"] = True
    other_reader = [d for d in drifts + crashes if d["module"] in stale_modules]
    drifts = [d for d in drifts if d["module"] not in stale_modules]
    crashes = [c for c in crashes if c["module"] not in stale_modules]
    if run_lines or compared is None or summary is None:
        status = "could not check"
    elif drifts or crashes:
        status = "drifted"
    elif other_reader:
        # Everything else on the key matched, but a key with something unchecked is not a pass.
        status = "could not check"
        run_lines = [f"{len(other_reader)} difference(s) in modules that use a reader version the core does "
                     "not pin; the other counts matched"]
    else:
        status = "matched"
    return {"key": key, "registry": str(registry), "status": status, "seconds": seconds,
            "exit": done.returncode, "compared": int(compared.group(1)) if compared else None,
            "drifts": drifts, "needs_input": needs_input, "crashes": crashes, "hollow": hollow,
            "db_errors": db_errors, "other_reader": other_reader,
            "tool_log": str(logs[-1]) if logs else None,
            "run_errors": run_lines[:25], "other_errors": other_errors,
            "log": str(keydir / "validate.log")}


def drift_line(d, prefix=""):
    tail = " (the artifact logged No file found)" if d.get("no_file") else ""
    return f"- {prefix}{d['artifact']} on {d['key']}: declares {d['declared']}, main gives {d['actual']}{tail}"


def crash_line(c, prefix="", message=True):
    """message=False names only the exception class: an exception message can carry evidence
    paths or values, so it stays in the local report and tool log and never goes into an issue."""
    raised = c["error"] or "an error"
    if not message:
        match = EXCEPTION_RE.match(raised)
        raised = match.group("name") if match else "an error"
    return f"- {prefix}{c['artifact']} on {c['key']}: declares {c['declared']}, the artifact raised {raised}"


def write_report(out, core, commit, results, missing, dupes, structure_errors, stale=None):
    by_status = {s: [r for r in results if r["status"] == s] for s in ("matched", "drifted", "could not check")}
    modules = {}
    for r in by_status["drifted"]:
        for d in r["drifts"]:
            modules.setdefault(d["module"], []).append(d)
    lines = [f"# Number re-check, {core} at {commit}", "",
             f"Keys: {len(results)} run, {len(by_status['matched'])} matched, "
             f"{len(by_status['drifted'])} drifted, {len(by_status['could not check'])} could not check, "
             f"{len(missing)} not in any registry.",
             f"Drifted rows: {sum(len(v) for v in modules.values())} in {len(modules)} module(s).", ""]
    if modules:
        lines += ["## Drift by module", ""]
        for module in sorted(modules):
            lines.append(f"### {module}")
            for d in sorted(modules[module], key=lambda x: (x["artifact"], x["key"])):
                lines.append(drift_line(d))
            lines.append("")
    crashed = [c for r in by_status["drifted"] for c in r.get("crashes", [])]
    if crashed:
        lines += ["## Artifacts that raised an error on a key they declare a count for", ""]
        for c in sorted(crashed, key=lambda x: (x["module"], x["artifact"], x["key"])):
            lines.append(crash_line(c, f"{c['module']} "))
        lines.append("")
    if stale:
        lines += ["## Reader versions that differ from the ones the core pins", "",
                  "Differences in the modules that use these readers were not checked and are not filed. "
                  "Install the pinned versions and run the keys again.", ""]
        lines += [f"- {name}: pinned {want[:8]}, installed {have[:8] if have else 'none from git'}"
                  for name, (want, have) in sorted(stale.items())]
        for d in sorted((d for r in results for d in r.get("other_reader", [])),
                        key=lambda x: (x["module"], x["artifact"], x["key"])):
            lines.append(crash_line(d, f"{d['module']} ") if "error" in d else drift_line(d, f"{d['module']} "))
        lines.append("")
    needs = [(r["key"], d) for r in results for d in r.get("needs_input", [])]
    if needs:
        lines += ["## Counts declared for an input the run did not have (not checked)", ""]
        for key, d in sorted(needs, key=lambda x: (x[1]["module"], x[1]["artifact"], x[0])):
            lines.append(f"- {d['module']} {d['artifact']} on {key}: declares {d['declared']}, run gave {d['actual']}")
        lines.append("")
    hollow = [h for r in results if r["status"] != "could not check" for h in r.get("hollow", [])]
    if hollow:
        lines += ["## Declared 0 where the artifact logged No file found (matched, but checks nothing)", "",
                  f"{len(hollow)} row(s). Per module, the row and key counts; every row is in results.json.", ""]
        per = {}
        for h in hollow:
            per.setdefault(h["module"], []).append(h)
        for module in sorted(per):
            lines.append(f"- {module}: {len(per[module])} row(s) on {len({h['key'] for h in per[module]})} key(s)")
        lines.append("")
    no_log = [r["key"] for r in results if not r.get("tool_log")]
    if no_log:
        lines += ["## Tool run log missing (artifact errors and missing input files not checked)", ""] + \
                 [f"- {k}" for k in sorted(no_log)] + [""]
    unconfirmed = [(r["key"], d) for r in by_status["could not check"] for d in r["drifts"]]
    unconfirmed_crashes = [c for r in by_status["could not check"] for c in r.get("crashes", [])]
    if unconfirmed or unconfirmed_crashes:
        lines += ["## Drift on keys whose run was not trusted (unconfirmed)", ""]
        for key, d in sorted(unconfirmed, key=lambda x: (x[1]["module"], x[1]["artifact"], x[0])):
            lines.append(drift_line(d, f"{d['module']} "))
        for c in sorted(unconfirmed_crashes, key=lambda x: (x["module"], x["artifact"], x["key"])):
            lines.append(crash_line(c, f"{c['module']} "))
        lines.append("")
    db = [e for r in results for e in r.get("db_errors", [])]
    if db:
        lines += ["## Artifacts that caught a database error (their counts not checked)", "",
                  "The rest of each key is checked unless the key is listed under Could not check.", ""]
        for e in sorted(db, key=lambda x: (x["module"] or "", x["artifact"], x["key"])):
            moved = "".join(f"; declares {d['declared']}, main gives {d['actual']}" for d in e["drifts"])
            lines.append(f"- {e['module']} {e['artifact']} on {e['key']}: {e['line'][:200]}{moved}")
        lines.append("")
    if by_status["could not check"]:
        lines += ["## Could not check", ""]
        for r in sorted(by_status["could not check"], key=lambda x: x["key"]):
            reason = (r["run_errors"] or [f"exit {r['exit']}, no comparison line"])[0]
            lines.append(f"- {r['key']}: {reason[:300]}")
        lines.append("")
    if missing:
        lines += ["## Cited but not in any registry", ""] + [f"- {k}" for k in sorted(missing)] + [""]
    if dupes:
        lines += ["## Keys in more than one registry (first one used)", ""] + \
                 [f"- {k}: also in {r}" for k, r in dupes] + [""]
    if structure_errors:
        lines += ["## Validator errors not tied to a key", ""] + [f"- {e}" for e in structure_errors] + [""]
    lines += ["## Run times", "", f"Total key-seconds: {sum(r['seconds'] for r in results)}, "
              f"longest: {max((r['seconds'] for r in results), default=0)} s", ""]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    (out / "results.json").write_text(json.dumps({"core": core, "commit": commit, "results": results,
                                                  "missing": sorted(missing), "dupes": dupes},
                                                 indent=1), encoding="utf-8")


MARKER = "<!-- number-recheck module={module} -->"


def file_issues(owner, core, commit, results, dry_run):
    """One audit-queue issue per module with trusted drift, unless an open one already carries
    its marker. Drift on untrusted keys is listed in the issue only next to trusted drift."""
    repo = f"{owner}/{core}"
    trusted, unconfirmed = {}, {}
    for r in results:
        bucket = trusted if r["status"] == "drifted" else unconfirmed if r["status"] == "could not check" else None
        if bucket is None:
            continue
        for d in r["drifts"] + r.get("crashes", []):
            bucket.setdefault(d["module"], []).append(d)
    filed = []
    for module in sorted(trusted):
        marker = MARKER.format(module=module)
        found = run(["gh", "issue", "list", "--repo", repo, "--state", "open", "--label", "audit-queue",
                     "--search", f'"number-recheck module={module}" in:body', "--json", "number,body"])
        if found.returncode != 0:
            print(f"  could not search issues for {module}: {found.stderr.strip()[:200]}")
            continue
        if any(marker in (i.get("body") or "") for i in json.loads(found.stdout or "[]")):
            print(f"  {module}: open issue already exists, not filed")
            continue
        lines = [f"Found by the number re-check on main at {commit}.", ""]
        for d in sorted(trusted[module], key=lambda x: (x["artifact"], x["key"], "error" in x)):
            lines.append(crash_line(d, message=False) if "error" in d else drift_line(d))
        extra = unconfirmed.get(module, [])
        if extra:
            lines += ["", "On keys whose run was not trusted (unconfirmed):", ""]
            for d in sorted(extra, key=lambda x: (x["artifact"], x["key"], "error" in x)):
                lines.append(crash_line(d, message=False) if "error" in d else drift_line(d))
        lines += ["", "Find the cause first: a deliberate change that left sample_data behind (update the counts "
                  "and any notes that quote them), or a regression (fix the code). An artifact that raised is "
                  "a regression until shown otherwise; its traceback is in the tool run log of that key.", "", marker]
        title = f"{module.removesuffix('.py')}: sample_data counts differ from main (number re-check)"
        if dry_run:
            print(f"  would file: {title}")
            continue
        made = run(["gh", "issue", "create", "--repo", repo, "--label", "audit-queue", "--title", title,
                    "--body", "\n".join(lines)])
        print(f"  {module}: {made.stdout.strip() or made.stderr.strip()[:200]}")
        filed.append(made.stdout.strip())
    return filed


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--core", required=True, help="ALEAPP, iLEAPP, RLEAPP, VLEAPP or DLEAPP")
    ap.add_argument("--keys", nargs="*", help="only these keys")
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--out", help="output folder (default <work_dir>/number-recheck/<core> <stamp>)")
    ap.add_argument("--file-issues", action="store_true", help="file audit-queue issues for trusted drift")
    ap.add_argument("--dry-run", action="store_true", help="with --file-issues, print what would be filed")
    args = ap.parse_args()

    global GITHUB, CORPUS_ROOTS
    try:
        config = kit_config.load()
        GITHUB = kit_config.expand(kit_config.need(config, "repos_dir"))
        CORPUS_ROOTS = kit_config.expand(kit_config.need(config, "corpus_roots"))
        work_dir = kit_config.expand(kit_config.need(config, "work_dir"))
        owner = None
        if args.file_issues:
            # The same owner lookup the review gate uses: github_owner unless repo_owners names another.
            owners = config.get("repo_owners", {})
            if not isinstance(owners, dict):
                raise kit_config.ConfigError(f'"repo_owners" must map repo names to GitHub logins in {kit_config.path_of()}')
            owner = {str(k).lower(): v for k, v in owners.items()}.get(args.core.lower()) or kit_config.need(config, "github_owner")
    except kit_config.ConfigError as error:
        print(f"COULD NOT CHECK: {error}", file=sys.stderr)
        return 2

    if not CORPUS_ROOTS.is_file():
        print(f"COULD NOT CHECK: {CORPUS_ROOTS} is not there (corpus drive not mounted?)", file=sys.stderr)
        return 2
    repo = GITHUB / args.core
    if not (repo / ".git").exists():
        print(f"no repo at {repo}", file=sys.stderr)
        return 2
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H%M")
    out = Path(args.out) if args.out else work_dir / "number-recheck" / f"{args.core} {stamp}"
    if out.exists():
        print(f"{out} exists", file=sys.stderr)
        return 2
    out.mkdir(parents=True)

    if run(["git", "-C", str(repo), "fetch", "-q", "origin"]).returncode != 0:
        print("git fetch failed", file=sys.stderr)
        return 2
    commit = run(["git", "-C", str(repo), "rev-parse", "--short", "origin/main"]).stdout.strip()
    tree = out / "tree"
    added = run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(tree), "origin/main"])
    if added.returncode != 0:
        print(added.stderr, file=sys.stderr)
        return 2
    try:
        userbase = site.getuserbase()
        reg_of, dupes = key_registry()
        cited = cited_keys(tree)
        keys = sorted(args.keys) if args.keys else sorted(cited)
        missing = [k for k in keys if k not in reg_of]
        runnable = [k for k in keys if k in reg_of]
        print(f"{args.core} at {commit}: {len(runnable)} key(s) to run, {len(missing)} not registered, "
              f"jobs {args.jobs}", flush=True)
        stale = stale_pins(tree)
        # The pinned readers depend on each other, so one that differs can change what any of them returns.
        stale_modules = modules_using(tree, set(git_pins(tree))) if stale else set()
        for name, (want, have) in sorted(stale.items()):
            print(f"  {name}: pinned {want[:8]}, installed {have[:8] if have else 'none from git'}; differences in "
                  f"{len(stale_modules)} module(s) will not be filed", flush=True)
        results = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = {pool.submit(check_key, tree, k, reg_of[k], out, userbase, stale_modules): k for k in runnable}
            for f in concurrent.futures.as_completed(futures):
                r = f.result()
                results.append(r)
                print(f"  {r['key']}: {r['status']} ({len(r['drifts'])} drift, {len(r['crashes'])} raised, "
                      f"{r['seconds']} s)", flush=True)
        # Each key runs against the registry that holds it, so the validator reports every key of the
        # other registries as "not in the registry". A key that some registry holds is not missing.
        structure = sorted({e for r in results for e in r["other_errors"]
                            if not ((m := NOT_REGISTERED_RE.search(e)) and m.group("key") in reg_of)})[:50]
        write_report(out, args.core, commit, results, missing, dupes, structure, stale)
        print(f"report: {out / 'report.md'}")
        if args.file_issues:
            file_issues(owner, args.core, commit, results, args.dry_run)
    finally:
        # The validator deletes its own output folders; what stays in each key's tmp is the
        # tool's run log, which explains a zero, so it is kept.
        run(["git", "-C", str(repo), "worktree", "remove", "--force", str(tree)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
