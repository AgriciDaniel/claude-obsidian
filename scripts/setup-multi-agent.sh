#!/usr/bin/env bash
# Install or remove portable skill links without touching anything else.
#
# Most hosts read one folder, ~/.agents/skills. Each host's own page was opened
# on 2026-12-22; docs/install-guide.md lists the pages.

set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
unset CDPATH

REPO_ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SKILLS_DIR="$REPO_ROOT/skills"
MODE="dry-run"
UNINSTALL=false
FROM=""
WORKSPACE=""
WORKSPACE_USED=false
declare -a HOSTS=()
HOST_COUNT=0

usage() {
  cat <<'EOF'
Usage: scripts/setup-multi-agent.sh [--check|--dry-run|--apply]
       [--host NAME]... [--workspace PATH]
       scripts/setup-multi-agent.sh --uninstall [--dry-run|--apply]
       [--from FOLDER] [--workspace PATH]

Install (default: a preview that writes nothing). Without --host, the skills are
linked once in ~/.agents/skills, the folder that Codex, OpenCode, Antigravity,
Gemini CLI, GitHub Copilot, Devin Desktop (was Windsurf) and Grok Build (was
Cursor) all read.

  shared, codex, opencode, gemini
                    ~/.agents/skills
  antigravity, copilot, devin, grok-build
                    ~/.agents/skills, or <workspace>/.agents/skills with --workspace
  cursor, windsurf  ~/.agents/skills, or <workspace>/.cursor/skills and
                    <workspace>/.windsurf/skills with --workspace
  antigravity-ide   ~/.gemini/config/skills (the standalone Antigravity IDE does
                    not list ~/.agents/skills)
  zcode             ~/.zcode/skills
  all               shared, antigravity-ide and zcode

Existing files and links that point elsewhere are never replaced. Links that an
earlier version made in other folders are reported, never deleted.

Uninstall (default: a preview that removes nothing) deletes only links that lead
to a skill of this checkout. Folders, files and links to anything else stay.
  --from FOLDER     look in this one folder only
  --workspace PATH  also look in the skill folders of that workspace

Exit codes: 0 done or ready, 1 --check found missing links, 2 a conflict, a
failed removal or wrong arguments.
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --check) MODE="check" ;;
    --dry-run) MODE="dry-run" ;;
    --apply) MODE="apply" ;;
    --uninstall) UNINSTALL=true ;;
    --from)
      { [ "$#" -ge 2 ] && [ -n "$2" ]; } || { echo "ERROR: --from requires a folder" >&2; exit 2; }
      FROM="$2"
      shift
      ;;
    --host)
      [ "$#" -ge 2 ] || { echo "ERROR: --host requires a value" >&2; exit 2; }
      HOSTS+=("$2")
      HOST_COUNT=$((HOST_COUNT + 1))
      shift
      ;;
    --workspace)
      [ "$#" -ge 2 ] || { echo "ERROR: --workspace requires a path" >&2; exit 2; }
      WORKSPACE="$2"
      shift
      ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

[ -d "$SKILLS_DIR" ] || { echo "ERROR: missing skills directory: $SKILLS_DIR" >&2; exit 2; }

case "${HOME:-}" in
  /*) ;;
  *) echo "ERROR: HOME must be an absolute path" >&2; exit 2 ;;
esac
SHARED_ROOT="$HOME/.agents/skills"

if $UNINSTALL; then
  if [ "$HOST_COUNT" -gt 0 ]; then
    echo "ERROR: --uninstall takes no --host, because several hosts share one folder; use --from FOLDER" >&2
    exit 2
  fi
  if [ "$MODE" = "check" ]; then
    echo "ERROR: --uninstall takes --dry-run or --apply, not --check" >&2
    exit 2
  fi
  if [ -n "$FROM" ] && [ -n "$WORKSPACE" ]; then
    echo "ERROR: use --from or --workspace, not both" >&2
    exit 2
  fi
elif [ -n "$FROM" ]; then
  echo "ERROR: --from belongs to --uninstall" >&2
  exit 2
fi

if [ "$HOST_COUNT" -eq 0 ]; then
  HOSTS=(shared)
fi

expanded=()
for host in "${HOSTS[@]}"; do
  case "$host" in
    all) expanded+=(shared antigravity-ide zcode) ;;
    shared|codex|opencode|gemini|antigravity|antigravity-ide|copilot|devin|grok-build|cursor|windsurf|zcode)
      expanded+=("$host")
      ;;
    *) echo "ERROR: unsupported host: $host" >&2; exit 2 ;;
  esac
done

if [ -n "$WORKSPACE" ]; then
  WORKSPACE="$(cd -P "$WORKSPACE" 2>/dev/null && pwd)" || {
    echo "ERROR: workspace is not an existing directory" >&2
    exit 2
  }
fi

canonical_destination_root() {
  local target="$1"
  local cursor="$target"
  local tail=""
  while [ ! -d "$cursor" ]; do
    local base parent
    base="$(basename "$cursor")"
    parent="$(dirname "$cursor")"
    if [ "$parent" = "$cursor" ]; then
      break
    fi
    if [ -n "$tail" ]; then
      tail="$base/$tail"
    else
      tail="$base"
    fi
    cursor="$parent"
  done
  local resolved="$cursor"
  if [ -d "$cursor" ]; then
    resolved="$(cd -P "$cursor" 2>/dev/null && pwd)" || resolved="$cursor"
  fi
  if [ -n "$tail" ]; then
    printf '%s/%s\n' "${resolved%/}" "$tail"
  else
    printf '%s\n' "$resolved"
  fi
}

# Print the real path of the skill of this checkout that a link leads to. Fails
# for a link to anything else. A link to a skill that no longer exists counts
# when it points directly into this checkout's skills folder.
own_skill_target() {
  local link="$1" resolved target parent
  [ -L "$link" ] || return 1
  if [ -e "$link" ]; then
    resolved="$(cd -P "$link" 2>/dev/null && pwd -P)" || return 1
  else
    target="$(readlink "$link")" || return 1
    case "$target" in
      /*) ;;
      *) target="$(dirname "$link")/$target" ;;
    esac
    parent="$(cd -P "$(dirname "$target")" 2>/dev/null && pwd -P)" || return 1
    resolved="${parent%/}/$(basename "$target")"
  fi
  [ "$(dirname "$resolved")" = "$SKILLS_DIR" ] || return 1
  printf '%s\n' "$resolved"
}

status=0
seen=" "
seen_roots=$'\n'

# True when a folder is new in this run. Two names for one folder count once.
first_visit() {
  local resolved
  resolved="$(canonical_destination_root "$1")"
  [[ "$seen_roots" != *$'\n'"$resolved"$'\n'* ]] || return 1
  seen_roots="${seen_roots}${resolved}"$'\n'
}

# A project may not redirect this script to another folder.
workspace_folder_is_linked() {
  [ -L "$WORKSPACE/$1" ] || [ -L "$WORKSPACE/$1/skills" ]
}

removed=0

uninstall_from() {
  local root="$1" link name
  [ -d "$root" ] || return 0
  first_visit "$root" || return 0
  for link in "$root"/*; do
    name="$(basename "$link")"
    if own_skill_target "$link" >/dev/null; then
      if [ "$MODE" != "apply" ]; then
        echo "WOULD REMOVE $link"
      elif rm -- "$link"; then
        # Without -r, rm removes the link itself and refuses a folder.
        echo "REMOVED $link"
      else
        echo "FAILED to remove $link" >&2
        status=2
        continue
      fi
      removed=$((removed + 1))
    elif [ -f "$SKILLS_DIR/$name/SKILL.md" ]; then
      echo "KEPT $link (not a link to this checkout)"
    fi
  done
}

if $UNINSTALL; then
  if [ -n "$FROM" ]; then
    FROM="${FROM%/}"
    if [ -L "$FROM" ]; then
      echo "ERROR: $FROM is itself a link; name the folder it leads to" >&2
      exit 2
    fi
    FROM="$(cd -P "$FROM" 2>/dev/null && pwd)" || {
      echo "ERROR: --from is not an existing folder" >&2
      exit 2
    }
    uninstall_from "$FROM"
  else
    for root in "$SHARED_ROOT" "$HOME/.config/opencode/skills" "$HOME/.gemini/skills" \
      "$HOME/.gemini/config/skills" "$HOME/.zcode/skills"; do
      uninstall_from "$root"
    done
    if [ -n "$WORKSPACE" ]; then
      for name in .agents .cursor .windsurf; do
        if workspace_folder_is_linked "$name"; then
          echo "SKIPPED $WORKSPACE/$name/skills: a workspace folder that is a link is not followed" >&2
          status=2
          continue
        fi
        uninstall_from "$WORKSPACE/$name/skills"
      done
    fi
  fi
  if [ "$removed" -eq 0 ]; then
    echo "No links to this checkout found: $REPO_ROOT"
  elif [ "$MODE" != "apply" ]; then
    echo "Dry run only: $removed links would be removed. Repeat with --apply to remove them."
  else
    echo "Removed $removed links. The skills, your vaults and all other files are untouched."
  fi
  exit "$status"
fi

inspect_link() {
  local host="$1"
  local source="$2"
  local destination="$3"
  local confinement_root="${4:-}"
  local parent
  parent="$(dirname "$destination")"

  if [ -n "$confinement_root" ]; then
    local relative cursor component
    case "$parent/" in
      "$confinement_root/"*) relative="${parent#"$confinement_root"/}" ;;
      *)
        echo "CONFLICT $host parent escapes workspace: $parent" >&2
        status=2
        return
        ;;
    esac
    cursor="$confinement_root"
    local -a components=()
    IFS='/' read -r -a components <<< "$relative"
    for component in "${components[@]}"; do
      [ -n "$component" ] || continue
      cursor="$cursor/$component"
      if [ -L "$cursor" ]; then
        echo "CONFLICT $host parent is a symlink: $cursor" >&2
        status=2
        return
      fi
      if [ -e "$cursor" ] && [ ! -d "$cursor" ]; then
        echo "CONFLICT $host parent is not a directory: $cursor" >&2
        status=2
        return
      fi
    done
  fi

  if [ -L "$destination" ]; then
    local existing
    existing="$(readlink "$destination")"
    if [ "$existing" = "$source" ] || [ "$(own_skill_target "$destination")" = "$source" ]; then
      echo "READY $host $destination"
      return
    fi
    echo "CONFLICT $host $destination points to $existing" >&2
    status=2
    return
  fi
  if [ -e "$destination" ]; then
    echo "CONFLICT $host $destination already exists" >&2
    status=2
    return
  fi
  if [ -n "$confinement_root" ] && [ "$MODE" = "apply" ]; then
    local relative cursor component
    relative="${parent#"$confinement_root"/}"
    cursor="$confinement_root"
    local -a components=()
    IFS='/' read -r -a components <<< "$relative"
    for component in "${components[@]}"; do
      [ -n "$component" ] || continue
      cursor="$cursor/$component"
      if [ -L "$cursor" ]; then
        echo "CONFLICT $host parent is a symlink: $cursor" >&2
        status=2
        return
      fi
      if [ ! -e "$cursor" ]; then
        if ! mkdir "$cursor"; then
          echo "CONFLICT $host cannot create confined parent: $cursor" >&2
          status=2
          return
        fi
      fi
      if [ -L "$cursor" ] || [ ! -d "$cursor" ]; then
        echo "CONFLICT $host parent changed during install: $cursor" >&2
        status=2
        return
      fi
    done
  fi
  if [ "$MODE" = "apply" ]; then
    if [ -z "$confinement_root" ]; then
      mkdir -p "$parent"
    fi
    ln -s "$source" "$destination"
    echo "CREATED $host $destination"
  else
    echo "PLANNED $host $destination"
    if [ "$MODE" = "check" ] && [ "$status" -eq 0 ]; then
      status=1
    fi
  fi
}

for host in "${expanded[@]}"; do
  case "$seen" in
    *" $host "*) continue ;;
  esac
  seen="$seen$host "
  destination_root="$SHARED_ROOT"
  confinement_root=""
  case "$host" in
    antigravity-ide) destination_root="$HOME/.gemini/config/skills" ;;
    zcode) destination_root="$HOME/.zcode/skills" ;;
    antigravity|copilot|devin|grok-build|cursor|windsurf)
      if [ -n "$WORKSPACE" ]; then
        WORKSPACE_USED=true
        confinement_root="$WORKSPACE"
        case "$host" in
          cursor|windsurf) destination_root="$WORKSPACE/.$host/skills" ;;
          *) destination_root="$WORKSPACE/.agents/skills" ;;
        esac
      fi
      ;;
  esac
  if ! first_visit "$destination_root"; then
    echo "DEDUPLICATED $host $destination_root"
    continue
  fi
  for source in "$SKILLS_DIR"/*; do
    [ -d "$source" ] || continue
    [ -f "$source/SKILL.md" ] || continue
    skill_name="$(basename "$source")"
    inspect_link "$host" "$source" "$destination_root/$skill_name" "$confinement_root"
  done
done

# Report folders where an earlier install left a second copy of the links.
report_old_links() {
  local root="$1" note="$2" link count=0
  [ -d "$root" ] || return 0
  first_visit "$root" || return 0
  for link in "$root"/*; do
    if own_skill_target "$link" >/dev/null; then
      count=$((count + 1))
    fi
  done
  [ "$count" -gt 0 ] || return 0
  echo "OLD LINKS $root has $count links to this checkout from an earlier install.$note"
  echo "  Once $SHARED_ROOT is READY, preview their removal, then repeat with --apply:"
  printf '  bash %q --uninstall --from %q\n' "$REPO_ROOT/scripts/setup-multi-agent.sh" \
    "$(canonical_destination_root "$root")"
}

if ! first_visit "$SHARED_ROOT"; then
  report_old_links "$HOME/.config/opencode/skills" ""
  report_old_links "$HOME/.gemini/skills" ""
  report_old_links "$HOME/.gemini/config/skills" \
    " Keep them if you use the standalone Antigravity IDE."
  if [ -n "$WORKSPACE" ]; then
    for name in .agents .cursor .windsurf; do
      workspace_folder_is_linked "$name" && continue
      report_old_links "$WORKSPACE/$name/skills" ""
    done
  fi
fi

if [ -n "$WORKSPACE" ] && ! $WORKSPACE_USED; then
  echo "NOTE --workspace was not used: the chosen hosts read a folder in your home folder."
fi
if [ "$MODE" = "dry-run" ]; then
  echo "Dry run only. Repeat with --apply to create the planned links."
fi
exit "$status"
