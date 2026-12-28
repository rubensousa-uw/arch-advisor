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
EXPLICIT=$EFFORT
EFFORT=${EFFORT:-$LANE_DEFAULT_EFFORT}
if [ -n "$EFFORT" ] && [ -z "$RESUME" ]; then
  # Resolving already made any first choice this run needs.
  if ARCH_ADVISOR_REFRESH=0 "$script_dir/lane.sh" validate "$LANE" "$EFFORT"; then :; else rc=$?; exit "$rc"; fi
fi
case "$LANE_TIMEOUT" in ""|*[!0-9]*) die "Lane timeout must be a positive integer" 3 ;; esac
[ "$LANE_TIMEOUT" -gt 0 ] || die "Lane timeout must be positive" 3
set -- --fallback "$SANDBOX" --timeout "$LANE_TIMEOUT" --model "$LANE_MODEL"
[ -z "$EFFORT" ] || set -- "$@" --effort "$EFFORT"
[ -z "$EXPLICIT" ] || set -- "$@" --explicit-effort "$EXPLICIT"
[ -z "$LANE_DEFAULT_EFFORT" ] || set -- "$@" --default-effort "$LANE_DEFAULT_EFFORT"
[ -z "$RESUME" ] || set -- "$@" --resume "$RESUME"
[ -z "$FINAL" ] || set -- "$@" --final "$FINAL"
[ "$DRY" = 0 ] || set -- "$@" --dry-run
exec python3 "$script_dir/adaptive.py" --cd "$WORKSPACE" capture --role "$LANE" --provider codex "$@"
