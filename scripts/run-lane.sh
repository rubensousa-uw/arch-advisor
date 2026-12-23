#!/bin/sh
# Execute a configured lane. Prompt is read from stdin, without shell interpolation.
# Usage: run-lane.sh LANE --cd DIR --sandbox MODE [--effort RUNG]
#                   [--output-last-message FILE] [--resume THREAD_ID] [--dry-run]
# --resume continues a Codex thread for a correction, on that thread's own model
# and effort, so its context stays cached.
set -eu
die() { printf 'arch-advisor: %s\n' "$1" >&2; exit "${2:-2}"; }
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
LANE=${1:-}; [ -n "$LANE" ] || die "A lane is required"
shift
WORKSPACE=""; SANDBOX=""; EFFORT=""; FINAL=""; RESUME=""; DRY=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --cd|--sandbox|--effort|--difficulty|--context|--output-last-message|--resume)
      [ "$#" -ge 2 ] && [ -n "$2" ] || die "Missing value for $1"
      case "$1" in
        --cd) WORKSPACE="$2" ;;
        --sandbox) SANDBOX="$2" ;;
        --difficulty) export ARCH_ADVISOR_DIFFICULTY="$2" ;;
        --context) export ARCH_ADVISOR_TASK_CLASS="$2" ;;
        --effort) EFFORT="$2" ;;
        --output-last-message) FINAL="$2" ;;
        --resume) RESUME="$2" ;;
      esac
      shift 2 ;;
    --dry-run) DRY=1; shift ;;
    *) die "Unknown argument: $1" ;;
  esac
done
[ -n "$WORKSPACE" ] && [ -d "$WORKSPACE" ] || die "An existing --cd workspace is required"
case "$SANDBOX" in read-only|workspace-write) ;; *) die "Sandbox must be read-only or workspace-write" ;; esac
case "$LANE" in
  2nd-advisor|second-opinion) [ "$SANDBOX" = read-only ] || die "second-opinion only permits read-only consultations" ;;
esac
case "$FINAL" in ""|/*) ;; *) FINAL="$PWD/$FINAL" ;; esac
WORKSPACE=$(CDPATH= cd -- "$WORKSPACE" && pwd)
cd -- "$WORKSPACE"
# A resumed thread keeps its own model and a dry run calls none, so neither waits for a first choice.
REFRESH=${ARCH_ADVISOR_REFRESH:-1}
if [ -n "$RESUME" ] || [ "$DRY" = 1 ]; then REFRESH=0; fi
# Check the resolver status before eval, which can mask a failed substitution.
if resolved=$(ARCH_ADVISOR_REFRESH=$REFRESH "$script_dir/lane.sh" resolve "$LANE"); then
  eval "$resolved"
else
  rc=$?; exit "$rc"
fi
# Task effort wins over the saved lane default; omission inherits Codex only
# when neither exists. Both configured and explicit values must be declared.
if [ -n "$RESUME" ]; then
  set -- "$RESUME" --cd "$WORKSPACE"
  [ -z "$EFFORT" ] || set -- "$@" --effort "$EFFORT"
  if thread=$(python3 "$script_dir/../codex/scripts/threads.py" "$@"); then eval "$thread"; else rc=$?; exit "$rc"; fi
else
  EFFORT=${EFFORT:-$LANE_DEFAULT_EFFORT}
fi
if [ -n "$EFFORT" ] && [ -z "$RESUME" ]; then
  # Resolving already made any first choice this run needs.
  if ARCH_ADVISOR_REFRESH=0 "$script_dir/lane.sh" validate "$LANE" "$EFFORT"; then :; else rc=$?; exit "$rc"; fi
fi
case "$LANE_TIMEOUT" in ""|*[!0-9]*) die "Lane timeout must be a positive integer" 3 ;; esac
[ "$LANE_TIMEOUT" -gt 0 ] || die "Lane timeout must be positive" 3
[ -n "$LANE_MODEL" ] || printf 'WARN: no automatic model choice yet; using your Codex default model. Check scripts/adaptive.py models.\n' >&2
set -- codex exec --json --sandbox "$SANDBOX" \
  -c 'approval_policy="never"' --skip-git-repo-check --cd "$WORKSPACE"
[ -z "$LANE_MODEL" ] || set -- "$@" --model "$LANE_MODEL"
[ -z "$FINAL" ] || set -- "$@" --output-last-message "$FINAL"
[ -z "$EFFORT" ] || set -- "$@" -c "model_reasoning_effort=$EFFORT"
# Exec options must precede the resume subcommand, which rejects --sandbox and --cd.
[ -z "$RESUME" ] || set -- "$@" resume "$RESUME"
set -- "$@" -
T=$(command -v gtimeout || command -v timeout || true)
if [ -n "$T" ]; then
  set -- "$T" "$LANE_TIMEOUT" "$@"
else
  printf 'WARN: no timeout binary; invocation has no wall-clock cap.\n' >&2
fi
if [ "$DRY" = 1 ]; then
  printf 'DRY lane=%s model=%s effort=%s sandbox=%s workspace=%s\n' \
    "$LANE" "${LANE_MODEL:-<codex default>}" "${EFFORT:-<codex default>}" "$SANDBOX" "$WORKSPACE"
  exit 0
fi
command -v codex >/dev/null 2>&1 || die "codex not found on PATH" 3
# Preserve every Codex/timeout exit status, including 124 for timeouts.
[ -z "$EFFORT" ] || set -- --effort "$EFFORT" -- "$@"
[ -n "$EFFORT" ] || set -- -- "$@"
[ -z "$RESUME" ] || set -- --resume "$RESUME" "$@"
exec python3 "$script_dir/adaptive.py" --cd "$WORKSPACE" capture \
  --classify-stdin --role "$LANE" --provider codex --model "${LANE_MODEL:-client-default}" "$@"
