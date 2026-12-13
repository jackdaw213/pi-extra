#!/usr/bin/env bash
# install.sh: bind the KDE agent's talk command to a global shortcut (KDE Plasma 6).
#
#   install.sh [--key KEY] [--force] [--autostart] [--dry-run]
#   install.sh --uninstall [--dry-run]
#   install.sh --help
#
# Run it in a normal shell, outside the Pi sandbox. It writes:
#   ~/.local/share/applications/net.local.kde-agent-talk.desktop   the command (Exec = this checkout's kde-agent talk)
#   ~/.config/kglobalshortcutsrc                                   the key (section [services][the desktop file])
#   ~/.config/systemd/user/kde-agent.service                        only with --autostart
# Before it edits kglobalshortcutsrc, each run copies the file to kglobalshortcutsrc.kde-agent.bak.
# It asks kglobalaccel (over D-Bus, with busctl) to pick the change up. Nothing is restarted or signalled.
# The helper kde_install.py (next to this file) parses and edits the files. Tests: test_install.py.

set -u

readonly DESKTOP_ID=net.local.kde-agent-talk.desktop
readonly DISPLAY_NAME="KDE agent: talk"
readonly SHORTCUT_KEY=_launch
readonly UNIT_NAME=kde-agent.service
readonly DEFAULT_KEY=Meta+Space

AGENT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P) || {
  echo "kde-agent install: cannot find the folder of this script" >&2
  exit 1
}
KDE_AGENT=$AGENT_DIR/bin/kde-agent
# The same repo before it was renamed from game-control: its old entries and unit still name that path.
LEGACY_KDE_AGENT=$(dirname -- "$(dirname -- "$AGENT_DIR")")/game-control/agent/bin/kde-agent
HELPER=$AGENT_DIR/kde_install.py
APPS_DIR=${XDG_DATA_HOME:-$HOME/.local/share}/applications
DESKTOP_FILE=$APPS_DIR/$DESKTOP_ID
CONFIG_DIR=${XDG_CONFIG_HOME:-$HOME/.config}
SHORTCUTS_FILE=$CONFIG_DIR/kglobalshortcutsrc
BACKUP_FILE=$SHORTCUTS_FILE.kde-agent.bak
UNIT_DIR=$CONFIG_DIR/systemd/user
UNIT_FILE=$UNIT_DIR/$UNIT_NAME

KEY=$DEFAULT_KEY
KEY_GIVEN=0
FORCE=0
AUTOSTART=0
UNINSTALL=0
DRY=0
BACKED_UP=0
FAILED=0
CANON=""

KGA_STATE="not checked"

log() { printf 'kde-agent install: %s\n' "$*"; }
warn() { printf 'kde-agent install: warning: %s\n' "$*" >&2; FAILED=1; }
die() { printf 'kde-agent install: %s\n' "$*" >&2; exit 1; }
usage_error() {
  printf 'kde-agent install: %s\n' "$*" >&2
  printf 'Try: %s --help\n' "$0" >&2
  exit 2
}
have() { command -v "$1" >/dev/null 2>&1; }

usage() {
  cat <<'EOF'
Usage: install.sh [options]

Binds the KDE agent's talk command (kde-agent talk) to a global shortcut.

  --key KEY     the shortcut (default Meta+Space), for example Meta+Shift+T
  --force       take KEY away from the action that has it now (the install refuses otherwise)
  --autostart   run the daemon with the graphical session (systemd user unit kde-agent.service)
                without it, the daemon starts on the first key press
  --uninstall   remove the shortcut, the old kde-agent desktop entries and the unit
  --dry-run     print every file write and command; change nothing
  -h, --help    this text

Every run backs up kglobalshortcutsrc (kglobalshortcutsrc.kde-agent.bak) before it edits the file.
EOF
}

parse_args() {
  while [ $# -gt 0 ]; do
    case $1 in
      --key)
        [ $# -ge 2 ] || usage_error "--key needs a key, for example --key Meta+Shift+T"
        KEY=$2
        KEY_GIVEN=1
        shift
        ;;
      --key=*) KEY=${1#--key=}; KEY_GIVEN=1 ;;
      --force) FORCE=1 ;;
      --autostart) AUTOSTART=1 ;;
      --uninstall) UNINSTALL=1 ;;
      --dry-run) DRY=1 ;;
      -h|--help) usage; exit 0 ;;
      *) usage_error "unknown option: $1" ;;
    esac
    shift
  done
  if [ "$UNINSTALL" -eq 1 ] && { [ "$KEY_GIVEN" -eq 1 ] || [ "$FORCE" -eq 1 ] || [ "$AUTOSTART" -eq 1 ]; }; then
    usage_error "--uninstall takes only --dry-run"
  fi
}

check_environment() {
  case ":${XDG_CURRENT_DESKTOP:-}:" in
    *:KDE:*) ;;
    *) die "this is not a KDE Plasma session (XDG_CURRENT_DESKTOP is '${XDG_CURRENT_DESKTOP:-}'). Run it in the Plasma session." ;;
  esac
  have python3 || die "python3 is not installed"
  [ -f "$HELPER" ] || die "missing $HELPER"
  if [ "$UNINSTALL" -eq 0 ] && { [ ! -f "$KDE_AGENT" ] || [ ! -x "$KDE_AGENT" ]; }; then
    die "$KDE_AGENT is missing or not executable"
  fi
}

# run CMD...: runs the command, or prints it in a dry run.
run() {
  if [ "$DRY" -eq 1 ]; then
    printf 'would run:'
    printf ' %q' "$@"
    printf '\n'
    return 0
  fi
  "$@"
}

# write_if_changed PATH CONTENT: writes CONTENT unless PATH already has it. Returns 1 when unchanged.
write_if_changed() {
  local path=$1 content=$2
  if [ -f "$path" ] && [ "$(cat -- "$path")" = "$content" ]; then
    log "unchanged: $path"
    return 1
  fi
  if [ "$DRY" -eq 1 ]; then
    printf 'would write %s:\n' "$path"
    printf '%s\n' "$content" | sed 's/^/    | /'
    return 0
  fi
  mkdir -p -- "$(dirname -- "$path")" || die "cannot create $(dirname -- "$path")"
  if ! { printf '%s\n' "$content" > "$path.tmp" && mv -f -- "$path.tmp" "$path"; }; then
    die "cannot write $path"
  fi
  log "wrote: $path"
  return 0
}

# backup_shortcuts: one copy of kglobalshortcutsrc per run, before the first edit.
backup_shortcuts() {
  [ "$BACKED_UP" -eq 0 ] || return 0
  BACKED_UP=1
  # No file yet: nothing to keep. The first write below creates it, and that copy is not a backup.
  [ -f "$SHORTCUTS_FILE" ] || return 0
  if [ "$DRY" -eq 1 ]; then
    printf 'would back up %s to %s\n' "$SHORTCUTS_FILE" "$BACKUP_FILE"
    return 0
  fi
  cp -p -- "$SHORTCUTS_FILE" "$BACKUP_FILE" || die "cannot back up $SHORTCUTS_FILE to $BACKUP_FILE"
  log "backup: $BACKUP_FILE"
}

# kconf_set GROUP KEY VALUE: sets one value in kglobalshortcutsrc (kwriteconfig6 when present).
kconf_set() {
  local group=$1 key=$2 value=$3 current levels=() level args=()
  if current=$(python3 "$HELPER" get "$SHORTCUTS_FILE" "$group" "$key") && [ "$current" = "$value" ]; then
    log "unchanged: $SHORTCUTS_FILE [$(section_label "$group")] $key"
    return 0
  fi
  backup_shortcuts
  if have kwriteconfig6; then
    IFS=/ read -r -a levels <<< "$group"
    for level in "${levels[@]}"; do
      args+=(--group "$level")
    done
    run kwriteconfig6 --file "$SHORTCUTS_FILE" "${args[@]}" --key "$key" --notify "$value" || die "kwriteconfig6 failed on $SHORTCUTS_FILE"
  else
    run python3 "$HELPER" kwrite "$SHORTCUTS_FILE" "$group" "$key" "$value" || die "cannot edit $SHORTCUTS_FILE"
  fi
  [ "$DRY" -eq 1 ] || log "set: [$(section_label "$group")] $key = $value"
}

# kconf_remove_group GROUP: deletes a whole section of kglobalshortcutsrc when it exists.
kconf_remove_group() {
  local group=$1
  if ! python3 "$HELPER" has-group "$SHORTCUTS_FILE" "$group"; then
    return 0
  fi
  backup_shortcuts
  if [ "$DRY" -eq 1 ]; then
    run python3 "$HELPER" remove-group "$SHORTCUTS_FILE" "$group"
    return 0
  fi
  run python3 "$HELPER" remove-group "$SHORTCUTS_FILE" "$group" >/dev/null || die "cannot edit $SHORTCUTS_FILE"
  log "removed section [$(section_label "$group")] from $SHORTCUTS_FILE"
}

section_label() { printf '%s' "${1//\//][}"; }

# kga ARGS...: kglobalaccel calls (in a dry run the helper only prints them). Returns the helper's exit code.
kga() {
  local extra=()
  [ "$DRY" -eq 1 ] && extra=(--dry-run)
  python3 "$HELPER" kglobalaccel "$@" ${extra[@]+"${extra[@]}"}
}

# kga_remove NAME: forget the action on kglobalaccel (its desktop file is gone or about to be).
kga_remove() {
  local rc=0
  kga remove --component "$1" || rc=$?
  if [ "$rc" -eq 3 ]; then
    log "kglobalaccel did not answer, so $1 stays registered until the next login"
  fi
}

# refresh_services: KDE's service database, so that kglobalaccel sees the desktop file change.
refresh_services() {
  if ! have kbuildsycoca6; then
    log "kbuildsycoca6 not found; KDE refreshes its service list by itself"
    return 0
  fi
  run kbuildsycoca6 || warn "kbuildsycoca6 failed; the new entry may need a log-out"
}

desktop_entry() {
  local program
  program=$(python3 "$HELPER" quote desktop "$KDE_AGENT") || die "cannot quote $KDE_AGENT"
  printf '%s\n' \
    '[Desktop Entry]' \
    'Type=Application' \
    "Name=$DISPLAY_NAME" \
    'Comment=Ask the KDE agent by voice' \
    "Exec=$program talk" \
    'Icon=audio-input-microphone' \
    'Terminal=false' \
    'NoDisplay=true' \
    'StartupNotify=false' \
    'X-KDE-GlobalAccel-CommandShortcut=true'
}

unit_entry() {
  local program
  program=$(python3 "$HELPER" quote unit "$KDE_AGENT") || die "cannot quote $KDE_AGENT"
  printf '%s\n' \
    '[Unit]' \
    'Description=KDE agent daemon' \
    'PartOf=graphical-session.target' \
    'After=graphical-session.target' \
    '' \
    '[Service]' \
    'Type=simple' \
    "ExecStart=$program daemon" \
    'Restart=on-failure' \
    'RestartSec=5' \
    '' \
    '[Install]' \
    'WantedBy=graphical-session.target'
}

# remove_old_entry PATH: a desktop file that runs this checkout's kde-agent, other than the one we install.
remove_old_entry() {
  local path=$1 name
  name=$(basename -- "$path")
  log "old entry: $path runs $KDE_AGENT"
  if [ "$DRY" -eq 1 ]; then
    printf 'would remove %s\n' "$path"
  else
    rm -f -- "$path" || die "cannot remove $path"
    log "removed: $path"
  fi
  kconf_remove_group "services/$name"
  kga_remove "$name"
}

# unit_runs_legacy: the unit file runs the command of the checkout from before the rename.
unit_runs_legacy() {
  grep -Fq -- "$LEGACY_KDE_AGENT" "$UNIT_FILE"
}

# remove_unit: stops and disables the autostart unit, then removes its file.
remove_unit() {
  if have systemctl; then
    run systemctl --user disable --now "$UNIT_NAME" || warn "could not disable $UNIT_NAME"
  fi
  if [ "$DRY" -eq 1 ]; then
    printf 'would remove %s\n' "$UNIT_FILE"
  else
    rm -f -- "$UNIT_FILE" || die "cannot remove $UNIT_FILE"
    log "removed: $UNIT_FILE"
  fi
  if have systemctl; then
    run systemctl --user daemon-reload || warn "systemctl --user daemon-reload failed"
  fi
}

install_shortcut() {
  local key_line conflicts group action component has_conflict=0 stale path rc skips=()
  local entry new_value changed_desktop=0 kga_args

  key_line=$(python3 "$HELPER" key "$KEY") || exit 2
  IFS=$'\t' read -r CANON _ <<< "$key_line"

  # Old entries: .desktop files that run this checkout's kde-agent (any subcommand), or the same command before the rename.
  stale=$(python3 "$HELPER" stale "$APPS_DIR" "$KDE_AGENT" --keep "$DESKTOP_ID" --legacy "$LEGACY_KDE_AGENT") \
    || die "cannot read $APPS_DIR"
  skips=(--skip "services/$DESKTOP_ID")
  while IFS= read -r path; do
    [ -n "$path" ] && skips+=(--skip "services/$(basename -- "$path")")
  done <<< "$stale"

  conflicts=$(python3 "$HELPER" conflicts "$SHORTCUTS_FILE" "$CANON" "${skips[@]}") \
    || die "cannot read $SHORTCUTS_FILE"
  if [ -n "$conflicts" ]; then
    has_conflict=1
    while IFS=$'\t' read -r group action _ component; do
      [ -n "$group" ] || continue
      if [ "$FORCE" -eq 1 ]; then
        log "--force: $CANON moves from \"$action\" (component $component) to $DISPLAY_NAME"
      else
        printf 'kde-agent install: %s is already bound to "%s" (component %s).\n' "$CANON" "$action" "$component" >&2
      fi
    done <<< "$conflicts"
    if [ "$FORCE" -eq 0 ]; then
      {
        printf 'kde-agent install: nothing was changed. Pick another key, for example:\n'
        printf 'kde-agent install:   %s --key Meta+Shift+T\n' "$0"
        printf 'kde-agent install: or take %s away from that action with:\n' "$CANON"
        printf 'kde-agent install:   %s --force\n' "$0"
      } >&2
      exit 1
    fi
  fi

  while IFS= read -r path; do
    [ -n "$path" ] || continue
    remove_old_entry "$path"
    changed_desktop=1
  done <<< "$stale"

  entry=$(desktop_entry) || die "cannot build the desktop entry"
  if write_if_changed "$DESKTOP_FILE" "$entry"; then
    changed_desktop=1
  fi
  if [ "$changed_desktop" -eq 1 ]; then
    refresh_services
  fi

  if [ "$has_conflict" -eq 1 ] && [ "$FORCE" -eq 1 ]; then
    while IFS=$'\t' read -r group action _ component; do
      [ -n "$group" ] || continue
      new_value=$(python3 "$HELPER" unbind "$SHORTCUTS_FILE" "$group" "$action" "$CANON") || continue
      kconf_set "$group" "$action" "$new_value"
    done <<< "$conflicts"
  fi

  kconf_set "services/$DESKTOP_ID" _k_friendly_name "$DISPLAY_NAME"
  kconf_set "services/$DESKTOP_ID" "$SHORTCUT_KEY" "$CANON"

  kga_args=(install --component "$DESKTOP_ID" --name "$DISPLAY_NAME" --key "$CANON")
  if [ "$has_conflict" -eq 1 ] && [ "$FORCE" -eq 1 ]; then
    kga_args+=(--steal)
  fi
  rc=0
  kga "${kga_args[@]}" || rc=$?
  case $rc in
    0) KGA_STATE="active now" ;;
    1) die "kglobalaccel kept $CANON for another action. The entry and the key are saved; run again with --force, or pick another --key." ;;
    3) KGA_STATE="takes effect at the next login (kglobalaccel did not answer)" ;;
    *) die "kglobalaccel helper failed (exit $rc)" ;;
  esac

  if [ "$AUTOSTART" -eq 1 ]; then
    entry=$(unit_entry) || die "cannot build the unit file"
    write_if_changed "$UNIT_FILE" "$entry" || true
    if have systemctl; then
      run systemctl --user daemon-reload || warn "systemctl --user daemon-reload failed"
      run systemctl --user enable --now "$UNIT_NAME" || warn "could not enable $UNIT_NAME"
    else
      warn "systemctl is not installed, so $UNIT_NAME is written but not enabled"
    fi
  elif [ -f "$UNIT_FILE" ] && unit_runs_legacy; then
    # The old unit would start a command that no longer exists. It is removed; --autostart writes it again.
    log "old unit: $UNIT_FILE runs $LEGACY_KDE_AGENT"
    remove_unit
    log "no autostart now: the daemon starts on the first key press (--autostart starts it with the session)"
  elif [ -f "$UNIT_FILE" ]; then
    log "$UNIT_NAME is installed and stays as it is. --uninstall removes it."
  fi

  summary_install
}

summary_install() {
  echo
  if [ "$DRY" -eq 1 ]; then
    echo "Dry run: nothing was changed. The lines above say what a real run does."
    return 0
  fi
  echo "KDE agent shortcut: $DISPLAY_NAME -> $KDE_AGENT talk"
  echo "  key:         $CANON ($KGA_STATE)"
  echo "  desktop:     $DESKTOP_FILE"
  echo "  shortcut:    [services][$DESKTOP_ID] in $SHORTCUTS_FILE"
  if [ "$AUTOSTART" -eq 1 ]; then
    echo "  daemon:      starts with the graphical session ($UNIT_NAME)"
  else
    echo "  daemon:      starts on the first key press (add --autostart to start it with the session)"
  fi
  echo
  echo "Test: press $CANON, say a question (for example \"what is two plus two\"), and pause."
  echo "The answer shows under the pill. Check the daemon with: $KDE_AGENT status"
  if [ "$FAILED" -eq 1 ]; then
    echo "Some steps reported warnings above."
    return 1
  fi
  return 0
}

uninstall_all() {
  local stale path name names=() paths=() seen
  stale=$(python3 "$HELPER" stale "$APPS_DIR" "$KDE_AGENT" --keep "" --legacy "$LEGACY_KDE_AGENT") \
    || die "cannot read $APPS_DIR"
  while IFS= read -r path; do
    [ -n "$path" ] && paths+=("$path")
  done <<< "$stale"
  if [ -f "$DESKTOP_FILE" ]; then
    seen=" ${paths[*]-} "
    case $seen in *" $DESKTOP_FILE "*) ;; *) paths+=("$DESKTOP_FILE") ;; esac
  fi
  for path in ${paths[@]+"${paths[@]}"}; do
    names+=("$(basename -- "$path")")
  done
  names+=("$DESKTOP_ID")

  # The shortcut leaves kglobalaccel first, so that it does not come back from memory.
  seen=" "
  for name in "${names[@]}"; do
    case $seen in *" $name "*) continue ;; esac
    seen="$seen$name "
    kga_remove "$name"
    kconf_remove_group "services/$name"
  done

  for path in ${paths[@]+"${paths[@]}"}; do
    if [ "$DRY" -eq 1 ]; then
      printf 'would remove %s\n' "$path"
    else
      rm -f -- "$path" || die "cannot remove $path"
      log "removed: $path"
    fi
  done

  if [ -f "$UNIT_FILE" ]; then
    remove_unit
  else
    log "no $UNIT_NAME to remove"
  fi

  if [ "${#paths[@]}" -gt 0 ]; then
    refresh_services
  fi

  echo
  if [ "$DRY" -eq 1 ]; then
    echo "Dry run: nothing was changed."
    return 0
  fi
  echo "KDE agent shortcut removed. Keys that --force took from other actions stay unbound;"
  echo "set them again in System Settings > Keyboard > Shortcuts if you want them back."
  echo "A daemon that a key press started keeps running until: kde-agent quit"
  [ "$FAILED" -eq 0 ]
}

main() {
  parse_args "$@"
  check_environment
  if [ "$DRY" -eq 1 ]; then
    log "dry run: the lines below say what would change. Nothing is written or run."
  fi
  if [ "$UNINSTALL" -eq 1 ]; then
    uninstall_all
  else
    install_shortcut
  fi
}

main "$@"
