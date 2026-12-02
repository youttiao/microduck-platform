#!/bin/sh
# The installer, end to end, against a fake robotctl.
#
#     sh tools/test_installer.sh
#
# The thing being tested is the ORDER. `robotctl policy load` writes the slot
# into the robot's config and swaps the running policy, but it does not
# re-read the config -- the phase period the daemon runs with stays whatever
# it was until something reloads. So:
#
#   period first -> the download happens with the robot's own ground pick
#     running at the community period, and if the load fails that wrong
#     period is what is left behind
#   load first   -> the download happens with the robot's own ground pick
#     running at its own period, and a failed load leaves the robot exactly
#     as it was
#
# The fake robotctl records the period that is in the config at the moment of
# the load, which is the only way to tell the two orders apart.
#
# Pure POSIX shell. No network, no root, no real robot.

set -eu

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
I_SH="$ROOT/app/static/i.sh"

FAILED=0

ok() {
    printf '  ✔ %s\n' "$1"
}

bad() {
    printf '  ✘ %s\n' "$1"
    FAILED=$((FAILED + 1))
}

check() {
    # check <label> <needle> <haystack-file>
    if grep -qF -- "$2" "$3"; then
        ok "$1"
    else
        bad "$1"
        printf '     找不到：%s\n' "$2"
        sed -n '1,40p' "$3" | sed 's/^/     | /'
    fi
}

check_absent() {
    if [ ! -f "$3" ]; then
        ok "$1"
        return
    fi
    if grep -qF -- "$2" "$3"; then
        bad "$1"
        printf '     不该有：%s\n' "$2"
        sed -n '1,40p' "$3" | sed 's/^/     | /'
    else
        ok "$1"
    fi
}

# --- 假 robotctl / 假 robotd -----------------------------------------------------

make_lab() {
    LAB="$(mktemp -d "${TMPDIR:-/tmp}/microduck-lab.XXXXXX")"
    mkdir -p "$LAB/bin"
    ROBOTLAB_DIR="$LAB"
    export ROBOTLAB_DIR

    cat > "$LAB/bin/robotctl" <<'PY'
#!/usr/bin/env python3
"""A fake robotctl: enough of it to exercise i.sh off a real robot.

Every call that changes something is logged. `policy load` also records the
phase period that is in the config at that moment -- that is the observation
the order test turns on.
"""
import json
import os
import sys

LAB = os.environ["ROBOTLAB_DIR"]
LOG = os.path.join(LAB, "log")
CFG = os.path.join(LAB, "robotd.toml")

DEFAULTS = {
    "policy.allow_community": "false",
    "policy.ground_pick_period": "unset",
}


def log(line):
    with open(LOG, "a") as handle:
        handle.write(line + "\n")


def read_policy():
    values = {}
    section = None
    if os.path.exists(CFG):
        for line in open(CFG):
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                section = stripped[1:-1]
                continue
            if section != "policy" or "=" not in stripped or stripped.startswith("#"):
                continue
            key, _, value = stripped.partition("=")
            values[key.strip()] = value.strip().strip('"')
    return values


def write_slot(slot, value):
    """The daemon writes a slot into the user layer, like any other config key."""
    lines = []
    if os.path.exists(CFG):
        lines = open(CFG).read().splitlines()
    entry = "%s = \"%s\"" % (slot, value)
    start = None
    for index, line in enumerate(lines):
        if line.strip() == "[policy]":
            start = index
            break
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("[policy]")
        lines.append(entry)
    else:
        end = len(lines)
        for index in range(start + 1, len(lines)):
            stripped = lines[index].strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                end = index
                break
        replaced = False
        for index in range(start + 1, end):
            stripped = lines[index].strip()
            if "=" in stripped and stripped.split("=", 1)[0].strip() == slot:
                lines[index] = entry
                replaced = True
                break
        if not replaced:
            lines.insert(end, entry)
    with open(CFG, "w") as handle:
        handle.write("\n".join(lines) + "\n")


argv = sys.argv[1:]

if argv[:2] == ["configure", "--list"]:
    values = read_policy()
    rows = []
    for key, default in DEFAULTS.items():
        short = key.split(".", 1)[1]
        if short not in values:
            continue
        value = values[short]
        if value == default:
            continue          # upstream lists only the keys that DIFFER
        rows.append({"key": key, "value": value, "default": default, "doc": ""})
    print(json.dumps(rows))
    sys.exit(0)

if argv[:2] == ["policy", "load"]:
    slot, repo = argv[2], argv[3]
    period = read_policy().get("ground_pick_period", "unset")
    log("load slot=%s repo=%s period_at_load=%s" % (slot, repo, period))
    if "fail" in repo:
        log("load FAILED")
        print("refusing to write a config robotd would reject: nope", file=sys.stderr)
        sys.exit(1)
    write_slot(slot, repo)
    log("load ok slot=%s" % slot)
    print("[fake] policy load %s %s" % (slot, repo))
    sys.exit(0)

if argv[:2] == ["policy", "add"]:
    log("add name=%s repo=%s" % (argv[2], argv[3]))
    print("[fake] policy add %s %s" % (argv[2], argv[3]))
    sys.exit(0)

if argv[:2] == ["pad", "bind"]:
    log("bind %s" % " ".join(argv[2:]))
    print("[fake] pad bind %s" % " ".join(argv[2:]))
    sys.exit(0)

if argv[:1] == ["policy"]:
    log("policy list")
    print("   SKILL        RUNS FOR  POLICY")
    sys.exit(0)

if argv[:1] == ["health"]:
    if os.environ.get("ROBOTLAB_DEGRADED"):
        log("health degraded")
        print("health: degraded")
        sys.exit(1)
    log("health ok")
    print("health: ok")
    sys.exit(0)

log("other %s" % " ".join(argv))
print("[fake] robotctl %s" % " ".join(argv))
PY

    cat > "$LAB/bin/sudo" <<'SH'
#!/bin/sh
exec "$@"
SH

    cat > "$LAB/robotd.py" <<'PY'
#!/usr/bin/env python3
"""A fake robotd: accepts the reload over a unix socket and logs it."""
import json
import os
import socket
import sys
import threading
import time

path = sys.argv[1]
log_path = os.path.join(os.environ["ROBOTLAB_DIR"], "log")
if os.path.exists(path):
    os.unlink(path)
srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
srv.bind(path)
srv.listen(8)


def serve():
    while True:
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        with conn:
            data = conn.recv(65536)
            try:
                msg = json.loads(data.decode().strip())
            except Exception:
                msg = {}
            if msg.get("method") == "robot.reloadPolicies":
                with open(log_path, "a") as handle:
                    handle.write("reload\n")
            conn.sendall((json.dumps({"jsonrpc": "2.0", "id": 1,
                                      "result": {"accepted": True}}) + "\n").encode())


threading.Thread(target=serve, daemon=True).start()
print("fake robotd on", path, flush=True)

# It stops itself when the lab's stop file appears: a killed background job
# makes the shell report "Terminated", which is noise in a test's output.
stop = os.path.join(os.environ["ROBOTLAB_DIR"], "stop")
while not os.path.exists(stop):
    time.sleep(0.05)
print("fake robotd stopping", flush=True)
PY

    chmod +x "$LAB/bin/robotctl" "$LAB/bin/sudo" "$LAB/robotd.py"
    : > "$LAB/log"
}

start_robotd() {
    python3 "$LAB/robotd.py" "$LAB/robotd.sock" >"$LAB/robotd.out" 2>&1 &
    ROBOTD_PID=$!
    # wait for the socket
    i=0
    while [ ! -S "$LAB/robotd.sock" ] && [ "$i" -lt 50 ]; do
        i=$((i + 1))
        sleep 0.1
    done
}

stop_robotd() {
    if [ -n "${ROBOTD_PID:-}" ]; then
        : > "$LAB/stop"
        i=0
        while kill -0 "$ROBOTD_PID" 2>/dev/null && [ "$i" -lt 50 ]; do
            i=$((i + 1))
            sleep 0.1
        done
    fi
    ROBOTD_PID=""
}

run_installer() {
    # run_installer <extra args...>  -- sets OUT and RC
    set +e
    OUT="$(PATH="$LAB/bin:$PATH" \
        ROBOTLAB_DIR="$LAB" \
        MICRODUCK_DIR="$LAB" \
        MICRODUCK_USER_CONFIG="$LAB/robotd.toml" \
        MICRODUCK_ROBOTD_SOCK="$LAB/robotd.sock" \
        sh "$I_SH" "$@" 2>&1)"
    RC=$?
    set -e
}

# --- 1. C 类：先装，再设周期 ------------------------------------------------------

printf '\nC 类，从头装\n'
make_lab
start_robotd
run_installer pick --repo youttiao/microduck-pick --class C --period 13.457143
stop_robotd

if [ "$RC" -eq 0 ]; then
    ok "装完了（退出码 0）"
else
    bad "装完了（退出码 $RC）"
    printf '%s\n' "$OUT" | sed 's/^/     | /'
fi

# The order: the load happens before the period is in the config.
check "装的时候周期还没写进去" "load slot=ground_pick repo=youttiao/microduck-pick period_at_load=unset" "$LAB/log"
check "装完才重读配置（reload 在 load 之后）" "reload" "$LAB/log"

# And the slot the daemon wrote must survive the period write.
check "槽还在配置里" "ground_pick = \"youttiao/microduck-pick\"" "$LAB/robotd.toml"
check "周期写进去了" "ground_pick_period = 13.457143" "$LAB/robotd.toml"
check "社区开关写进去了" "allow_community = true" "$LAB/robotd.toml"

# The reload has to come after the load, not before it.
LOAD_LINE="$(grep -n 'load slot=' "$LAB/log" | head -1 | cut -d: -f1)"
RELOAD_LINE="$(grep -n '^reload$' "$LAB/log" | head -1 | cut -d: -f1)"
if [ -n "$LOAD_LINE" ] && [ -n "$RELOAD_LINE" ] && [ "$LOAD_LINE" -lt "$RELOAD_LINE" ]; then
    ok "reload 在 load 之后（行 $LOAD_LINE → $RELOAD_LINE）"
else
    bad "reload 在 load 之后（load=$LOAD_LINE reload=$RELOAD_LINE）"
fi

printf '%s\n' "$OUT" > "$LAB/out"
check "步骤编号：装是第 1 步" "第 1 步 · 装" "$LAB/out"
check "步骤编号：周期是第 2 步" "第 2 步 · 相位周期" "$LAB/out"

rm -rf "$LAB"

# --- 2. C 类：装失败，机器人得原封不动 -------------------------------------------

printf '\nC 类，装失败\n'
make_lab
start_robotd
run_installer pick --repo youttiao/microduck-fail --class C --period 13.457143
stop_robotd

if [ "$RC" -ne 0 ]; then
    ok "装失败了（退出码 $RC）"
else
    bad "装失败了（退出码 0 —— 不该成功）"
fi
check_absent "周期没有被写进去" "ground_pick_period" "$LAB/robotd.toml"
check_absent "没有重读配置" "reload" "$LAB/log"
rm -rf "$LAB"

# --- 3. A 类：不该有周期这一步 ----------------------------------------------------

printf '\nA 类\n'
make_lab
start_robotd
run_installer wave --repo youttiao/microduck-wave --class A
stop_robotd

if [ "$RC" -eq 0 ]; then
    ok "装完了（退出码 0）"
else
    bad "装完了（退出码 $RC）"
fi
check_absent "没有重读配置" "reload" "$LAB/log"
check "装的是 skill" "add name=wave" "$LAB/log"
printf '%s\n' "$OUT" > "$LAB/out"
check_absent "没有周期这一步" "相位周期" "$LAB/out"
rm -rf "$LAB"

# --- 4. 机器人已经是 degraded：装之前就停 ----------------------------------------

printf '\n机器人已经 degraded\n'
make_lab
start_robotd
ROBOTLAB_DEGRADED=1 PATH="$LAB/bin:$PATH" \
    ROBOTLAB_DIR="$LAB" \
    MICRODUCK_USER_CONFIG="$LAB/robotd.toml" \
    MICRODUCK_ROBOTD_SOCK="$LAB/robotd.sock" \
    sh "$I_SH" pick --repo youttiao/microduck-pick --class C --period 13.457143 >"$LAB/out" 2>&1 && RC=0 || RC=$?
stop_robotd

if [ "$RC" -ne 0 ]; then
    ok "停下来了（退出码 $RC）"
else
    bad "停下来了（退出码 0 —— 不该继续装）"
fi
check_absent "没有装策略" "load slot=" "$LAB/log"
rm -rf "$LAB"

# --- 5. dry-run：什么都不该动 ----------------------------------------------------

printf '\ndry-run\n'
make_lab
start_robotd
run_installer pick --repo youttiao/microduck-pick --class C --period 13.457143 --dry-run
stop_robotd

if [ "$RC" -eq 0 ]; then
    ok "dry-run 走完了（退出码 0）"
else
    bad "dry-run 走完了（退出码 $RC）"
fi
check_absent "配置没被动过" "ground_pick_period" "$LAB/robotd.toml"
check_absent "没有重读配置" "reload" "$LAB/log"
rm -rf "$LAB"

printf '\n失败 %s 项\n' "$FAILED"
[ "$FAILED" -eq 0 ] || exit 1
