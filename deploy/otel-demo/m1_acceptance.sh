#!/usr/bin/env bash
# M1 acceptance run on the demo (docs/plans/M1.md, "Acceptance criteria", criterion 1), unattended.
#
# Sequence: make up, make demo-down, make demo-up (recreates Jaeger with the overlay's 60,000
# traces; ends with make demo-check, then sets every demo container to `restart: no`), make
# demo-check, wait until T0 (2 h 20 min after the demo is ready: the snapshot's series start
# 2 h 15 min before the case's alert, which starts at or after T0, ADR 0010),
# paymentFailure to 50% at T0, 17 min 15 s incident, paymentFailure back to off, make demo-check, wait
# 2 min, faultline snapshot record and verify, the parity test, the signal test, memory peaks of
# the VM and of Jaeger, make demo-down.
#
# Start it detached, so it outlives the shell and the Claude Code session:
#   setsid nohup deploy/otel-demo/m1_acceptance.sh </dev/null >/dev/null 2>&1 &
# Everything goes to logs/acceptance/m1-<UTC start>.log, one UTC timestamp per line.
#
# Rules: any failed step stops the run (flag back to off, make demo-down, the log names the
# step and the exit code). No retry, no threshold changed. The preflight requires every flag at
# its release default (check_flags.py), so the case changes one variable, paymentFailure. The
# demo's Prometheus must hold the incident rule, and no incident alert may be pending or firing
# just before T0: the case's alert must be the fault's (ADR 0010).
# Guards, each a clean stop with its reason in the log:
# - power (run 1 of 2026-10-18 was lost to an unplugged charger): the preflight requires mains
#   power, and two readings in a row on battery stop the run, as does a level under 20% whatever
#   the source says (a slow charger shows "plugged in" while the level falls). The source is
#   Windows' AC line status first and Win32_Battery.BatteryStatus second (power_status.ps1,
#   power_source). A source that stays unknown is tolerated while the level does not fall:
#   five unknown readings in a row with the level below the streak's first stop the run. One
#   reading a minute; five failed reads in a row also stop it.
# - sleep: a Windows execution-state request (system and display required, wake_request.ps1)
#   is held for the whole run and released at the end, since this machine enters modern standby
#   when its screen turns off (docs/ENVIRONMENT.md); the preflight checks it is held and logs
#   the call's return values.
# - containers: after make demo-up no demo container restarts by itself (docs/ENVIRONMENT.md,
#   "Docker under WSL"), so one that dies stays dead and the run stops at once.
# - sleep: a wait that overruns by more than CLOCK_SLACK stops the run, and so does a hole of more
#   than three 15 s steps in the catalog's series (`faultline backends continuity`): over the
#   2 h 15 min before T0, then from there to the incident's end before recording.
# - code: HEAD, every file that differs from it, the installed packages and the resolved
#   settings (hashed, secrets masked) must stay as they were at the start until the last test;
#   bytecode goes to a fresh directory, so no .pyc left in the tree stands in for its source;
#   `snapshot record` writes the commit into meta.json.
# Memory (owner, 2026-10-18: run 1 pushed the Windows page file to 27.7 GB and the VM's swap to
# 3.8 GB, and swapped 71 GiB in and 43 GiB out, which is thrashing):
# - the core services the run never uses (CORE_IDLE: Phoenix, Prometheus, Grafana, Redis) are
#   stopped before the demo starts and started again at cleanup; postgres stays for the change
#   feed and the ledger;
# - logged, never a stop: the VM's swap activity and Windows' memory once a minute (host_sampler),
#   which `snapshot record --host-samples` sums over the case's windows into meta.json, with the
#   snapshot marked degraded for latencies above a fixed swap rate; and every container's memory
#   once a minute (memory_sampler), with the peaks since start in the log at cleanup.
# A stop takes effect at once during a wait, otherwise when the running command returns (bash
# runs traps between commands). The WSL VM must stay up: keep a Windows terminal on the distro
# open until the end.
set -Eeuo pipefail

cd "$(dirname "$0")/../.."
REPO=$PWD
CASE_ID=${CASE_ID:-m1-parity-001}
HISTORY_WAIT_SECONDS=${HISTORY_WAIT_SECONDS:-8400}  # 2 h 15 min of series + 5 min margin
# The recorder keeps an alert that starts up to 12 minutes after T0, and needs the fault on more
# than 5 minutes after it (ADR 0010): 17 min 15 s covers the latest one, where 10 min would lose
# every alert later than T0 + 5 min (evaluation review, 2026-10-17).
INCIDENT_SECONDS=1035
SETTLE_SECONDS=120  # windows end at least 2 min before recording (plan, risk 1)
# The snapshot's series start 2 h 15 min before the case's alert, at the earliest 2 h 15 min
# before T0 (ADR 0010, SPEC 5.5): continuity is checked from there.
HISTORY_SECONDS=8100
CLOCK_SLACK=60  # a wait that overruns by more than this: the machine slept or the VM was paused
BATTERY_MIN=20
FLAG=paymentFailure
PROMETHEUS=http://127.0.0.1:9090  # the demo's, published by the overlay
INCIDENT_RULE=FaultlineErrorRatioHigh  # telemetry/reference.py, INCIDENT_ALERTS
FLAG_FILE=$REPO/data/otel-demo/$(sed -n 's/^DEMO_VERSION=//p' deploy/otel-demo/demo.env)/src/flagd/demo.flagd.json

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
RUN_DIR=$REPO/logs/acceptance
mkdir -p "$RUN_DIR"
LOG=$RUN_DIR/m1-$STAMP.log
MEMORY_CSV=$RUN_DIR/m1-$STAMP-memory.csv
POWER_CSV=$RUN_DIR/m1-$STAMP-power.csv
HOST_CSV=$RUN_DIR/m1-$STAMP-host.csv
CONTAINERS_CSV=$RUN_DIR/m1-$STAMP-containers.csv
STOP_REASON=$RUN_DIR/m1-$STAMP-stop-reason
WAKE_LOG=$RUN_DIR/m1-$STAMP-wake.log
WAKE_PIPE=$RUN_DIR/m1-$STAMP-wake.pipe
WAKE_SCRIPT=$REPO/deploy/otel-demo/wake_request.ps1
POWER_SCRIPT=$REPO/deploy/otel-demo/power_status.ps1
MEMORY_SCRIPT=$REPO/deploy/otel-demo/windows_memory.ps1
VMSTAT_FILE=/proc/vmstat
MEMINFO_FILE=/proc/meminfo
CGROUP_ROOT=/sys/fs/cgroup/system.slice
PAGE_KIB=$(( $(getconf PAGESIZE) / 1024 ))
CORE_IDLE="phoenix prometheus grafana redis"  # core services the run never uses (owner, 2026-10-18)
export PYTHONPYCACHEPREFIX=$RUN_DIR/m1-$STAMP-pycache  # (security review, 2026-10-17)
exec >>"$LOG" 2>&1

STEP=preflight
DEMO_STARTED=0
CORE_STOPPED=0
FLAG_SET=0
CHILDREN=()

now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
log() { printf '%s [%s] %s\n' "$(now)" "$STEP" "$*"; }
stamp() { while IFS= read -r line; do printf '%s [%s] | %s\n' "$(now)" "$STEP" "$line"; done; }

# Run one command, its output timestamped. A non-zero exit stops the run through the ERR trap.
run() {
  log "run: $*"
  "$@" 2>&1 | stamp
}

pause() {  # $1: seconds. A guard's TERM interrupts `wait` at once, where it would wait for `sleep`.
  sleep "$1" &
  wait $!
}

sleep_until() {  # $1: epoch seconds. The wall clock also catches a sleep or a paused VM.
  local left chunk before took
  while left=$(( $1 - $(date -u +%s) )); (( left > 0 )); do
    chunk=$(( left < 30 ? left : 30 ))
    before=$(date -u +%s)
    pause "$chunk"
    took=$(( $(date -u +%s) - before ))
    if (( took > chunk + CLOCK_SLACK )); then
      stop_run "a ${chunk} s wait took ${took} s: the machine slept or the VM was paused"
    fi
  done
}

iso() { date -u -d @"$1" +%Y-%m-%dT%H:%M:%SZ; }  # $1: epoch seconds

continuity() {  # $1, $2: epoch seconds. No hole over three 15 s steps in the catalog's series.
  run uv run faultline backends continuity --start "$(iso "$1")" --end "$(iso "$2")"
}

incident_rule() {  # $1: loaded (after demo-up) or quiet (at T0). Called directly, never
  # through `run`: a function in run's pipeline runs in a subshell. Documented fields of the
  # rules API only (Prometheus HTTP API, /api/v1/rules, read on 2026-10-18).
  local out
  out=$(curl -sS -m 5 -G "$PROMETHEUS/api/v1/rules" --data-urlencode type=alert \
      --data-urlencode "rule_name[]=$INCIDENT_RULE" \
    | python3 -I -c '
import json, sys
name, mode = sys.argv[1:]
groups = json.load(sys.stdin)["data"]["groups"]
rules = [rule for group in groups for rule in group["rules"] if rule["name"] == name]
if len(rules) != 1:
    sys.exit(f"{name}: {len(rules)} rules loaded, expected 1")
health, alerts = rules[0]["health"], rules[0]["alerts"]
shown = "; ".join(json.dumps([a["state"], a["labels"].get("service_name"), a["activeAt"]])
                  for a in alerts[:3])
if mode == "loaded" and health not in ("ok", "unknown"):
    sys.exit(f"{name}: health {json.dumps(health)}")
if mode == "quiet" and (health != "ok" or alerts):
    sys.exit(f"{name} before T0: health {json.dumps(health)}, {len(alerts)} active: {shown}")
print(f"{name}: health {health}, {len(alerts)} active")
' "$INCIDENT_RULE" "$1" 2>&1) || { log "$out"; return 1; }
  log "$out"
}

code_state() {  # HEAD and every file that is not exactly HEAD's (security review, 2026-10-17):
  # untracked anywhere (pytest loads an untracked conftest.py), ignored under src, tests and
  # deploy (a sourceless .pyc imports), and files git was told to stop checking
  git rev-parse HEAD
  git status --porcelain --untracked-files=all
  git status --porcelain --untracked-files=all --ignored=matching -- src tests deploy \
    | grep -v '/__pycache__/' || true
  git ls-files -v | grep -v '^H ' || true
  uv pip freeze | sha256sum
  uv run faultline config show | sha256sum  # secrets masked, and only a hash is kept
}

check_code() {  # what records and tests must be the code the run started with
  [[ $(code_state) == "$START_CODE" ]] \
    || stop_run "the code changed since the start at $START_HEAD: now HEAD $(git rev-parse HEAD)," \
      "$(git status --porcelain | head -3 | tr '\n' ' ')"
}

stop_run() {  # $*: reason. A guard's stop from the main shell.
  echo "$*" >"$STOP_REASON"
  FAILED_STEP=$STEP FAILED_WHY="stopped by a guard: $*"
  finish 1
}

set_flag() {  # $1: variant. Written as the flag UI writes it: a temporary file, then a rename.
  python3 - "$FLAG_FILE" "$FLAG" "$1" <<'EOF'
import json, os, sys
path, flag, variant = sys.argv[1:]
with open(path) as f:
    doc = json.load(f)
if variant not in doc["flags"][flag]["variants"]:
    sys.exit(f"{flag} has no variant {variant}")
doc["flags"][flag]["defaultVariant"] = variant
tmp = path + ".tmp"
with open(tmp, "w") as f:
    json.dump(doc, f, indent=2)
    f.write("\n")
os.replace(tmp, path)
EOF
}

flag_variant() {  # what flagd evaluates now, empty context
  curl -sS -m 5 -X POST http://127.0.0.1:8013/flagd.evaluation.v1.Service/ResolveFloat \
    -H 'Content-Type: application/json' -d "{\"flagKey\":\"$FLAG\",\"context\":{}}" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["variant"])'
}

expect_variant() {  # $1: variant; flagd's file watch takes about 1 s (plan, slice 6c)
  local seen=""
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    seen=$(flag_variant) || seen="(no answer)"
    [[ $seen == "$1" ]] && { log "flagd evaluates $FLAG as $seen"; return 0; }
    sleep 1
  done
  log "flagd evaluates $FLAG as $seen, expected $1"
  return 1
}

power_read() {  # prints "<ACLineStatus> <percent> <BatteryStatus>" (power_status.ps1)
  timeout 30 powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass \
    -File "$(wslpath -w "$POWER_SCRIPT")" | tr -d '\r' | head -1
}

# The power source (owner, 2026-10-18). Primary signal: Windows' AC line status
# (GetSystemPowerStatus.ACLineStatus, read as SystemInformation.PowerStatus.PowerLineStatus:
# 0 offline, 1 online, 255 unknown). Second: Win32_Battery.BatteryStatus (Windows docs, read
# 2026-10-18: 1 discharging, 2 on AC power, not necessarily charging, 3 fully charged, 4 low,
# 5 critical, 6 to 9 charging, 10 undefined, 11 partially charged), which mixes the battery's
# state with the line's and leaves 10 and 11 unclassed, as some machines report on mains with
# charging limited: it decides only when the line status is unknown. Pure.
on_battery() { [[ $1 == 1 || $1 == 4 || $1 == 5 ]]; }  # $1: BatteryStatus
on_mains() { [[ $1 == [236789] ]]; }  # $1: BatteryStatus
power_source() {  # $1: ACLineStatus, $2: BatteryStatus; prints mains, battery or unknown
  case $1 in
    1) echo mains ;;
    0) echo battery ;;
    *) if on_mains "$2"; then echo mains; elif on_battery "$2"; then echo battery; else echo unknown; fi ;;
  esac
}

wake_request() {  # hold a Windows execution-state request until the run ends (owner, 2026-10-18)
  local line
  rm -f "$WAKE_PIPE"
  mkfifo "$WAKE_PIPE"
  powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass \
    -File "$(wslpath -w "$WAKE_SCRIPT")" <"$WAKE_PIPE" >"$WAKE_LOG" 2>&1 &
  CHILDREN+=($!)
  exec {WAKE_FD}>"$WAKE_PIPE"  # the request ends when this descriptor closes, at exit at the latest
  for _ in $(seq 1 30); do
    line=$(tr -d '\r' <"$WAKE_LOG" | head -1)
    [[ -n $line ]] && break
    sleep 1
  done
  log "wake request: ${line:-no answer from wake_request.ps1 within 30 s}"
  [[ $line == HELD:* ]]
}

release_wake_request() {
  [[ -n ${WAKE_FD:-} ]] || return 0
  exec {WAKE_FD}>&-
  for _ in 1 2 3 4 5; do
    grep -q RELEASED "$WAKE_LOG" 2>/dev/null && break
    sleep 1
  done
  log "wake request: $(tr -d '\r' <"$WAKE_LOG" | tail -1)"
  rm -f "$WAKE_PIPE"
}

power_guard() {  # background: one reading a minute; on battery twice in a row, unknown five
  # times in a row with the level falling, or below BATTERY_MIN whatever the source says, stop
  # the whole run (owner, 2026-10-18)
  trap - ERR TERM INT; set +e
  local STEP=power failures=0 discharging=0 unknown=0 unknown_level=0 reading ac percent status power
  echo "utc,ac_line_status,percent,battery_status,source" >"$POWER_CSV"
  while true; do
    if reading=$(power_read) && [[ $reading =~ ^([0-9]+)\ ([0-9]+)\ ([0-9]+)$ ]]; then
      failures=0
      ac=${BASH_REMATCH[1]} percent=${BASH_REMATCH[2]} status=${BASH_REMATCH[3]}
      power=$(power_source "$ac" "$status")
      echo "$(now),$ac,$percent,$status,$power" >>"$POWER_CSV"
      log "power: $power (AC line $ac, Win32_Battery.BatteryStatus $status), battery ${percent}%"
      case $power in  # unknown is evidence of neither and leaves the battery count as it is
        battery) discharging=$(( discharging + 1 )); unknown=0 ;;
        mains) discharging=0; unknown=0 ;;
        unknown) unknown=$(( unknown + 1 )); (( unknown == 1 )) && unknown_level=$percent ;;
      esac
      if (( discharging >= 2 )); then
        echo "on battery power (AC line $ac, status $status) for 2 readings in a row at $(now), ${percent}%" >"$STOP_REASON"
        kill -TERM "$MAIN_PID"
        return
      fi
      if (( unknown >= 5 && percent < unknown_level )); then
        echo "power source unknown for $unknown readings in a row with the level falling from ${unknown_level}% to ${percent}% at $(now)" >"$STOP_REASON"
        kill -TERM "$MAIN_PID"
        return
      fi
      if (( percent < BATTERY_MIN )); then
        echo "battery at ${percent}% at $(now), under ${BATTERY_MIN}%" >"$STOP_REASON"
        kill -TERM "$MAIN_PID"
        return
      fi
    else
      failures=$(( failures + 1 ))
      log "power read failed (${failures} in a row): ${reading:-no output}"
      if (( failures >= 5 )); then
        echo "power unreadable 5 times in a row at $(now)" >"$STOP_REASON"
        kill -TERM "$MAIN_PID"
        return
      fi
    fi
    sleep 60
  done
}

death_guard() {  # background: a demo container that stops stays stopped (restart policy no)
  # Polls container states rather than following `docker events`, whose stream can end without a
  # word (security review, 2026-10-17); the one-shot opensearch-template exits by design.
  trap - ERR TERM INT; set +e
  local STEP=containers failures=0 stopped
  while sleep 5; do
    if ! stopped=$(docker ps -a --filter "label=com.docker.compose.project=otel-demo" \
        --filter status=exited --filter status=dead \
        --format '{{.Label "com.docker.compose.service"}} {{.Status}}'); then
      failures=$(( failures + 1 ))
      log "docker ps failed (${failures} in a row)"
      if (( failures >= 5 )); then
        echo "docker unreadable 5 times in a row at $(now)" >"$STOP_REASON"
        kill -TERM "$MAIN_PID"
        return
      fi
      continue
    fi
    failures=0
    stopped=$(grep -v '^opensearch-template ' <<<"$stopped" || true)
    if [[ -n $stopped ]]; then
      log "demo container stopped: ${stopped//$'\n'/; }"
      echo "demo container stopped: $(head -1 <<<"$stopped")" >"$STOP_REASON"
      kill -TERM "$MAIN_PID"
      return
    fi
  done
}

swap_counters() {  # pages swapped in and out since boot: the counters vmstat's si and so come from
  awk '/^pswpin / {i = $2} /^pswpout / {o = $2} END {print i, o}' "$VMSTAT_FILE"
}

swap_delta() {  # $1, $2: "pswpin pswpout" before and after, in pages; prints "in_kib out_kib". Pure.
  local bi bo ai ao
  read -r bi bo <<<"$1"
  read -r ai ao <<<"$2"
  echo "$(( (ai - bi) * PAGE_KIB )) $(( (ao - bo) * PAGE_KIB ))"
}

swap_used_mib() {
  awk '/^SwapTotal:/ {t = $2} /^SwapFree:/ {f = $2} END {print int((t - f) / 1024)}' "$MEMINFO_FILE"
}

windows_memory() {  # prints "<available MiB> <page file in use MiB> <page file size MiB>"
  timeout 30 powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass \
    -File "$(wslpath -w "$MEMORY_SCRIPT")" | tr -d '\r' | head -1
}

host_sampler() {  # background, once a minute: the VM's swap activity (what vmstat shows as si and
  # so, from the same kernel counters, as the minute's totals in KiB), its swap in use, and
  # Windows' available memory and page file (owner, 2026-10-18). `snapshot record --host-samples`
  # reads the first four columns; the others are for the log.
  trap - ERR TERM INT; set +e
  local before after at_before at_after delta windows
  echo "utc,seconds,swap_in_kib,swap_out_kib,swap_used_mib,windows_available_mib,windows_pagefile_mib,windows_pagefile_size_mib" >"$HOST_CSV"
  before=$(swap_counters); at_before=$(date -u +%s)
  while sleep 60; do
    after=$(swap_counters); at_after=$(date -u +%s)
    delta=$(swap_delta "$before" "$after")
    windows=$(windows_memory) && [[ $windows =~ ^[0-9]+\ [0-9]+\ [0-9]+$ ]] || windows="  "
    echo "$(iso "$at_after"),$(( at_after - at_before )),${delta// /,},$(swap_used_mib),${windows// /,}" >>"$HOST_CSV"
    before=$after at_before=$at_after
  done
}

host_report() {
  [[ -s $HOST_CSV ]] || return 0
  awk -F, 'NR > 1 {n++; in_kib += $3; out_kib += $4; if ($3 + $4 > 0) active++; if ($5 > swap) swap = $5
      if ($6 != "" && (avail == "" || $6 < avail)) {avail = $6; at = $1}; if ($7 > pf) pf = $7}
    END {if (n) printf "host: %d samples, swapped in %d KiB and out %d KiB, active in %d, VM swap in use up to %d MiB, Windows available down to %s MiB at %s, page file up to %d MiB\n", n, in_kib, out_kib, active, swap, avail, at, pf}' \
    "$HOST_CSV" | stamp
}

container_memory() {  # prints "<name> <current MiB> <peak MiB>" per running container, from its
  # cgroup (memory.peak counts since the container started)
  local id name scope
  while read -r id name; do
    scope=$CGROUP_ROOT/docker-$id.scope
    [[ -r $scope/memory.current && -r $scope/memory.peak ]] || continue
    echo "$name $(( $(cat "$scope/memory.current") / 1048576 )) $(( $(cat "$scope/memory.peak") / 1048576 ))"
  done < <(docker ps --no-trunc --format '{{.ID}} {{.Names}}' 2>/dev/null)
}

memory_sampler() {  # background: VM and Jaeger memory every 15 s, every container once a minute
  # (run 1 sampled the VM and Jaeger only, so it could not name the containers that consumed
  # the most; owner, 2026-10-18)
  trap - ERR TERM INT; set +e
  local total avail id jaeger tick=0 at
  echo "utc,vm_used_mib,jaeger_mib" >"$MEMORY_CSV"
  echo "utc,name,current_mib,peak_mib" >"$CONTAINERS_CSV"
  while true; do
    total=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)
    avail=$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)
    jaeger=""
    if id=$(docker inspect -f '{{.Id}}' jaeger 2>/dev/null) \
        && [[ -r $CGROUP_ROOT/docker-$id.scope/memory.current ]]; then
      jaeger=$(( $(cat "$CGROUP_ROOT/docker-$id.scope/memory.current") / 1048576 ))
    fi
    echo "$(now),$(( (total - avail) / 1024 )),$jaeger" >>"$MEMORY_CSV"
    if (( tick % 4 == 0 )); then
      at=$(now)
      container_memory | awk -v at="$at" '{print at "," $1 "," $2 "," $3}' >>"$CONTAINERS_CSV"
    fi
    tick=$(( tick + 1 ))
    sleep 15
  done
}

memory_report() {
  local id peak
  log "VM memory: $(awk '/^MemTotal:/ {printf "%.0f MiB total", $2/1024}' /proc/meminfo)"
  awk -F, 'NR > 1 {n++; if ($2 > vm) {vm = $2; vt = $1}; if ($3 != "" && $3 > j) {j = $3; jt = $1}}
    END {printf "sampled peaks over %d samples: VM used %d MiB at %s, Jaeger %d MiB at %s\n", n, vm, vt, j, jt}' \
    "$MEMORY_CSV" | stamp
  if id=$(docker inspect -f '{{.Id}}' jaeger 2>/dev/null) \
      && [[ -r $CGROUP_ROOT/docker-$id.scope/memory.peak ]]; then
    peak=$(cat "$CGROUP_ROOT/docker-$id.scope/memory.peak")
    log "Jaeger cgroup memory.peak since its start: $(( peak / 1048576 )) MiB"
  fi
  log "containers by cgroup memory.peak since their start (name, current MiB, peak MiB), top 12:"
  container_memory | sort -k3 -n -r | head -12 | stamp
  log "VM processes by resident size (MiB), top 6:"
  ps -eo rss=,args= --sort=-rss | head -6 | awk '{printf "%d %s\n", $1 / 1024, substr($0, index($0, $2), 70)}' | stamp
}

power_report() {
  [[ -s $POWER_CSV ]] || return 0
  awk -F, 'NR == 2 {first = $3; ft = $1} NR > 1 {n++; last = $3; lt = $1; if (min == "" || $3 < min) min = $3; if ($5 != "mains") off++}
    END {if (n) printf "power: %d readings, battery %s%% at %s, %s%% at %s, minimum %s%%, %d reading(s) not on mains\n", n, first, ft, last, lt, min, off}' \
    "$POWER_CSV" | stamp
}

finish() {  # $1: exit code
  local code=$1
  # Caught, not reset: a guard's TERM arriving now would kill the shell before the flag is set
  # back to off (security review, 2026-10-17). A trap with a command, unlike '', is not handed
  # to the cleanup's own commands, which stay interruptible.
  trap - ERR
  trap 'log "a TERM or INT during cleanup is ignored"' TERM INT
  set +e
  STEP=cleanup
  release_wake_request
  for pid in "${CHILDREN[@]}"; do kill "$pid" 2>/dev/null; done
  if (( FLAG_SET )); then
    log "setting $FLAG back to off"
    set_flag off && expect_variant off
  fi
  if (( DEMO_STARTED )); then
    memory_report
    run make demo-down
  fi
  if (( CORE_STOPPED )); then
    log "starting the core services the run stopped: $CORE_IDLE"
    run make up
  fi
  host_report
  power_report
  if (( code == 0 )); then
    log "RESULT: PASS (log $LOG)"
  else
    log "RESULT: FAIL at step '$FAILED_STEP': ${FAILED_WHY}"
  fi
  exit "$code"
}

# The run, held in memory once bash has read this whole function: editing the file during the
# run changes nothing (security review, 2026-10-17).
main() {
  FAILED_STEP="" FAILED_WHY=""
  on_error() {
    # `set -E` hands this trap to subshells (command substitutions, pipelines): one only exits,
    # and the main shell, which sees the failure, stops the run once.
    (( BASHPID == $$ )) || exit "$1"
    FAILED_STEP=$STEP FAILED_WHY="command exited with $1 (line $2): $3"
    finish 1
  }
  on_term() {
    FAILED_STEP=$STEP
    if [[ -s $STOP_REASON ]]; then FAILED_WHY="stopped by the guard: $(cat "$STOP_REASON")"
    else FAILED_WHY="stopped by a signal from outside"; fi
    finish 1
  }
  trap 'on_error $? $LINENO "$BASH_COMMAND"' ERR
  trap on_term TERM INT
  trap '' HUP

  MAIN_PID=$$
  log "M1 acceptance run, case $CASE_ID, commit $(git rev-parse --short HEAD), log $LOG"

  # Preflight: nothing is started when one of these fails.
  STEP=preflight
  first=$(power_read)
  log "power at start: $first (AC line status, battery percent, Win32_Battery.BatteryStatus)"
  [[ $first =~ ^([0-9]+)\ ([0-9]+)\ ([0-9]+)$ ]] || { echo "power unreadable at start" >"$STOP_REASON"; false; }
  ac=${BASH_REMATCH[1]} percent=${BASH_REMATCH[2]} status=${BASH_REMATCH[3]}
  (( percent >= BATTERY_MIN )) || { echo "battery at ${percent}% at start" >"$STOP_REASON"; false; }
  [[ $(power_source "$ac" "$status") == mains ]] \
    || { echo "not on mains power at start (AC line $ac, status $status)" >"$STOP_REASON"; false; }
  wake_request || { echo "the wake request is not held (see $WAKE_LOG)" >"$STOP_REASON"; false; }
  run python3 -I deploy/otel-demo/check_flags.py "$FLAG_FILE"
  cases_dir=$(uv run python -c 'from faultline.config.settings import Settings; print(Settings().cases_dir)')
  log "cases dir $cases_dir"
  [[ ! -e $cases_dir/$CASE_ID && -z $(git status --porcelain) ]]
  START_HEAD=$(git rev-parse HEAD)
  START_CODE=$(code_state)
  power_guard & CHILDREN+=($!)
  memory_sampler & CHILDREN+=($!)
  host_sampler & CHILDREN+=($!)

  STEP=make-up
  run make core-stop SERVICES="$CORE_IDLE"
  CORE_STOPPED=1
  run make up SERVICES=postgres
  run uv run faultline db upgrade

  STEP=demo-restart
  DEMO_STARTED=1
  run make demo-down
  run make demo-up
  max_traces=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' jaeger | sed -n 's/^MEMORY_MAX_TRACES=//p')
  log "Jaeger MEMORY_MAX_TRACES=$max_traces"
  [[ $max_traces == 60000 ]]
  # make demo-up ended by setting every demo container to `restart: no`: from here, a container
  # that stops stays stopped, and the guard stops the run.
  death_guard & CHILDREN+=($!)

  STEP=demo-check-before
  run make demo-check
  expect_variant off
  incident_rule loaded

  ready=$(date -u +%s)
  t0_epoch=$(( (ready + HISTORY_WAIT_SECONDS + 59) / 60 * 60 ))
  STEP=wait-history
  log "demo ready; T0 planned at $(date -u -d @"$t0_epoch" +%FT%TZ), incident end $(date -u -d @$(( t0_epoch + INCIDENT_SECONDS )) +%FT%TZ)"
  sleep_until "$t0_epoch"

  STEP=continuity-history  # before injecting: a broken history would waste the incident
  continuity $(( t0_epoch - HISTORY_SECONDS )) "$t0_epoch"
  STEP=alerts-before-t0
  incident_rule quiet

  STEP=inject
  T0=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  FLAG_SET=1
  set_flag 50%
  log "T0 $T0: $FLAG set to 50%"
  expect_variant 50%

  STEP=incident
  end_epoch=$(( $(date -u -d "$T0" +%s) + INCIDENT_SECONDS ))
  INCIDENT_END=$(date -u -d @"$end_epoch" +%Y-%m-%dT%H:%M:%SZ)
  sleep_until "$end_epoch"
  set_flag off
  FLAG_SET=0
  log "incident end $INCIDENT_END: $FLAG back to off"
  expect_variant off

  STEP=demo-check-after
  run make demo-check

  STEP=record
  sleep_until $(( end_epoch + SETTLE_SECONDS ))
  check_code
  continuity $(( ( $(date -u -d "$T0" +%s) - HISTORY_SECONDS ) / 15 * 15 )) "$end_epoch"
  run uv run faultline snapshot record --case-id "$CASE_ID" --t0 "$T0" --incident-end "$INCIDENT_END" \
    --scenario "flag=$FLAG" --scenario variant=50% --host-samples "$HOST_CSV"
  check_code
  run uv run faultline snapshot verify "$CASE_ID"

  STEP=parity
  check_code
  run env FAULTLINE_PARITY_SNAPSHOT="$CASE_ID" uv run pytest tests/live/test_parity_demo.py -m demo -v -s \
    -k test_every_v1_tool_identical_live_and_replay

  STEP=signal
  check_code
  run env FAULTLINE_PARITY_SNAPSHOT="$CASE_ID" uv run pytest tests/live/test_parity_demo.py -m demo -v -s \
    -k test_the_injected_fault_is_visible
  check_code

  finish 0
}

main "$@"
