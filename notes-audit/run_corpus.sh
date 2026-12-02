#!/bin/bash
# Run a prepared round's profile on each of its corpus keys, largest image first.
#   run_corpus.sh "<round folder written by prepare.py>" [jobs] [--split]
# --split reads every second key from a mirror of the corpus ("corpus_mirrors" in the kit config)
# when the mirror's copy has the same size and a modified time within a second; see plan_run.py.
# Output: <round folder>/run_output/<key>/, logs in <round folder>/logs/, the scheduled order and the
# drive chosen for each key in <round folder>/run_plan.tsv. Prints only keys that failed.
R="$1"; shift
JOBS=8; SPLIT=""
for A in "$@"; do
  case "$A" in
    --split) SPLIT="--split" ;;
    *[!0-9]*|"") echo "FAIL unknown argument: $A"; exit 1 ;;
    *) [ "$A" -gt 0 ] || { echo "FAIL jobs must be 1 or more: $A"; exit 1; }; JOBS="$A" ;;
  esac
done
# The interpreter that has the core's requirements installed. Override with LEAPP_PYTHON.
PY="${LEAPP_PYTHON:-python3}"
[ -f "$R/round.json" ] || { echo "FAIL not a prepared round folder: $R"; exit 1; }
USERBASE=$("$PY" -m site --user-base) || { echo "FAIL user base"; exit 1; }
CORE=$("$PY" -I -c "import json,sys; print(json.load(open(sys.argv[1]))['core'].lower())" "$R/round.json") || exit 1
REG=$("$PY" -I -c "import json,sys; print(json.load(open(sys.argv[1]))['registry'])" "$R/round.json") || exit 1
PROFILE=$("$PY" -I -c "import json,sys; print(json.load(open(sys.argv[1]))['profile'])" "$R/round.json") || exit 1
mkdir -p "$R/run_output" "$R/logs" "$R/home" || exit 1
# Planned before HOME changes below, so the kit config is found in the real home folder.
"$PY" "$(dirname "$0")/plan_run.py" "$R" $SPLIT > "$R/run_plan.tsv" </dev/null || { cat "$R/run_plan.tsv"; exit 1; }
# A private HOME keeps these runs out of the LEAPP history; PYTHONUSERBASE keeps the user site packages.
export PYTHONUSERBASE="$USERBASE" HOME="$R/home" PYTHONDONTWRITEBYTECODE=1 R PY REG CORE PROFILE
one() {
  IFS=$'\t' read -r KEY IMAGE DRIVE <<< "$1"
  [ "$DRIVE" != unresolved ] || { echo "FAIL registry $KEY"; return 1; }
  [ -f "$IMAGE" ] || { echo "FAIL missing image $KEY"; return 1; }
  case "$IMAGE" in *.zip) TYPE=zip ;; *.tar) TYPE=tar ;; *.tar.gz|*.tgz) TYPE=gz ;; *) echo "FAIL type $KEY"; return 1 ;; esac
  OUT="$R/run_output/$KEY"
  [ ! -e "$OUT" ] || { echo "FAIL output exists $KEY"; return 1; }
  mkdir -p "$OUT" || return 1
  (cd "$R/src" && "$PY" "$CORE.py" -t "$TYPE" -i "$IMAGE" -o "$OUT" -m "$R/$PROFILE" </dev/null > "$R/logs/$KEY.log" 2>&1)
  CODE=$?
  grep -q 'Report generation Completed' "$R/logs/$KEY.log" || echo "FAIL $KEY did not complete (exit $CODE)"
  [ "$(grep -c Traceback "$R/logs/$KEY.log")" = 0 ] || echo "WARN $KEY log has a traceback"
}
export -f one
tr '\n' '\0' < "$R/run_plan.tsv" | xargs -0 -n 1 -P "$JOBS" /bin/bash -c 'one "$0"'
echo FINISHED
