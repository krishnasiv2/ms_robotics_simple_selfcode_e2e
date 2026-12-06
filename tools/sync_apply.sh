#!/usr/bin/env bash
# Apply a project sync from Windows on the VM. Called by sync_to_vm.ps1 as:
#   sync_apply.sh <staging-dir> <workspace-folder-under-HOME> <force:0|1>
# Keeps VM results (runs/, observations/, adoptions/, logs, builds) and robot.conf.
# Exit codes: 0 success, 1 failure, 3 refused for safety (rerun with -Force).

set -Eeuo pipefail

staging=$1
ws="$HOME/$2"
force=${3:-0}
readonly HEADER=src/simple_robot/include/simple_robot/obstacle_avoidance.hpp
readonly ROS_SETUP=/opt/ros/jazzy/setup.bash

info() { printf '  %s\n' "$*"; }
same_file() { [[ -f "$1" && -f "$2" ]] && cmp -s <(tr -d '\r' <"$1") <(tr -d '\r' <"$2"); }
has_active_adoption() {
  find "$ws/adoptions" -mindepth 1 -maxdepth 1 -type d -regex '.*/[0-9]+' 2>/dev/null | grep -q .
}

mkdir -p "$ws/.robot"

if [[ "$force" != 1 ]]; then
  if pgrep -f 'python3 .*improve\.py' >/dev/null; then
    info "REFUSED: a generation is running on the VM and reads these files."
    info "Wait for it (./robot.sh status), or rerun: .\\sync_to_vm.ps1 -Force"
    exit 3
  fi
  if [[ -f "$ws/$HEADER" ]] && ! same_file "$ws/$HEADER" "$staging/$HEADER" && has_active_adoption; then
    info "REFUSED: the VM's approved controller differs from Windows, probably from ./robot.sh adopt."
    info "Copy it back to Windows first (AUTOMATION.md, 'After adopting'), or overwrite it: .\\sync_to_vm.ps1 -Force"
    exit 3
  fi
fi

src_changed=0
if [[ ! -d "$ws/src" ]] || ! diff -rq --strip-trailing-cr "$ws/src" "$staging/src" >/dev/null 2>&1; then
  src_changed=1
fi
docker_changed=0
if ! same_file "$ws/Dockerfile.test" "$staging/Dockerfile.test"; then docker_changed=1; fi
if [[ -f "$ws/robot.conf" ]]; then
  rm -f "$staging/robot.conf"
  info "Kept the VM's robot.conf (your settings)."
fi

cp -a "$staging/." "$ws/"
chmod +x "$ws/robot.sh" "$ws"/tools/*.sh
bash -n "$ws/robot.sh"
info "Files updated in $ws."

if [[ "$src_changed" == 1 || ! -f "$ws/install/setup.bash" ]]; then
  if [[ -f "$ROS_SETUP" ]]; then
    info "Source changed; rebuilding the approved workspace (about a minute)..."
    # shellcheck source=/dev/null
    if (cd "$ws" && set +u && source "$ROS_SETUP" &&
      colcon build --symlink-install --packages-select simple_robot) >"$ws/.robot/sync-build.log" 2>&1; then
      info "Workspace rebuilt."
    else
      tail -n 20 "$ws/.robot/sync-build.log"
      info "Build failed; full log: $ws/.robot/sync-build.log"
      exit 1
    fi
  else
    info "ROS 2 is not installed, so the workspace was not built (guide section 2A)."
  fi
else
  info "Source unchanged; no rebuild needed."
fi

if [[ "$docker_changed" == 1 ]]; then
  info "Dockerfile.test changed; rebuild the test image in an SSH terminal:"
  info "  cd ~/$2 && docker build -f Dockerfile.test -t simple-robot-test:jazzy ."
fi
info "Next, in an SSH terminal: cd ~/$2 && ./robot.sh doctor"
