#!/bin/sh
# MicroDuck 策略一键安装。
#
#   curl -fsSL https://microduck.20231114.xyz/i.sh | sh -s -- <策略名>
#   curl -fsSL https://microduck.20231114.xyz/i.sh | sh -s -- <策略名> --bind x
#   curl -fsSL https://microduck.20231114.xyz/i.sh | sh -s -- <策略名> --dry-run
#
# 装机的活是真机自己干的（robotctl），这个脚本只做三件事：
#   1. 确认你确实在真机上
#   2. 把该设的配置项设上 —— 能自己写就自己写，写不了就把手动步骤交给你
#   3. 按这个策略的类别跑正确的安装命令
#
# 纯 POSIX shell。没有 bashism。
#
# ── 关于改配置 ────────────────────────────────────────────────────────────────
# `robotctl configure` 是个终端界面，没有 --set 这样的开关，非交互地跑它会直接
# 报错退出。所以脚本自己写配置：只写用户层 /var/lib/robot/robotd.toml，
# 原子替换（临时文件 + rename），绝不碰底层 /etc/robot/robotd.toml
# —— 底层写错值是致命的，robotd 会起不来，systemd 反复拉它。
#
# 写完之后用 robotd 的 socket 触发一次 reload（不是 systemctl restart robotd ——
# 那个会断电机控制）。reload 只重读 [policy]，不动当前的 mode，电机不断电。
#
# 周期这个数**只从策略的 manifest 里来**（command.period_s），脚本不猜也不改。
# ground_pick_period 完全没有校验：填 0 相位一格就停，填负数动作永远不会结束，
# 填大了策略会收到它没见过的相位样本。这一个数错了就是动作错了。
#
# 周期是在**装完之后**才写的，这个顺序不是随便定的：`robotctl policy load`
# 写完槽就换策略，它不重读配置 —— 先写周期的话，下载那几分钟里机器人自己的
# 地面动作就按新周期跑了；装失败的话那个周期还留在配置里。装完再写，
# 后面那一次重读把槽和周期一起带起来。

set -eu

SITE="${MICRODUCK_SITE:-https://microduck.20231114.xyz}"
POLICY_NAME=""
POLICY_SLUG=""
BIND=""
DRY_RUN=0
REPO=""
CLASS=""
SLOT=""
PERIOD=""
API=""
SAME_COUNT="0"
MANIFEST_BROKEN="0"

USER_CONFIG="${MICRODUCK_USER_CONFIG:-/var/lib/robot/robotd.toml}"
BASE_CONFIG="/etc/robot/robotd.toml"
ROBOTD_SOCK="${MICRODUCK_ROBOTD_SOCK:-/run/robotd.sock}"

SAFETY='第一次请把鸭子放支架上。陌生人发布的东西没有任何人验证过；真正让它敢试的是关节限位、摔倒反射和形状检查，不是这段说明。'

die() {
    printf '%s\n' "$*" >&2
    exit 1
}

usage() {
    cat <<'EOF'
用法:
  i.sh <策略名> [选项]

选项:
  --bind <键>    装完顺手绑到手柄上的一个键（a b x y lb rb）。X 键出厂是空的。
  --dry-run      只说要做什么，不真的装。
  --repo <仓库>  不问站点，直接指定 Hugging Face 仓库（owner/microduck-<name>）。
  --class <A|B|C|S>  配合 --repo 使用，说明这个策略属于哪一类。
  --slot <槽位>  class B 用：walk / stand / sitstand ...
  --period <秒>  class C 用：机器人的 ground_pick_period。
  -h, --help     显示这段话。

环境变量:
  MICRODUCK_SITE   站点地址，默认 https://microduck.20231114.xyz
EOF
}

# --- 参数 -----------------------------------------------------------------------

while [ $# -gt 0 ]; do
    case "$1" in
        --bind)
            [ $# -ge 2 ] || die "--bind 后面要写一个键名。"
            BIND="$2"
            shift 2
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --repo)
            [ $# -ge 2 ] || die "--repo 后面要写仓库地址。"
            REPO="$2"
            shift 2
            ;;
        --class)
            [ $# -ge 2 ] || die "--class 后面要写 A、B、C 或 S。"
            CLASS="$(printf '%s' "$2" | tr '[:lower:]' '[:upper:]')"
            shift 2
            ;;
        --slot)
            [ $# -ge 2 ] || die "--slot 后面要写槽位名。"
            SLOT="$2"
            shift 2
            ;;
        --period)
            [ $# -ge 2 ] || die "--period 后面要写秒数。"
            PERIOD="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        -*)
            printf '不认识的参数：%s\n\n' "$1" >&2
            usage >&2
            exit 2
            ;;
        *)
            if [ -n "$POLICY_NAME" ]; then
                die "只接受一个策略名。第二个是 '$1'。"
            fi
            POLICY_NAME="$1"
            shift
            ;;
    esac
done

[ -n "$POLICY_NAME" ] || {
    usage >&2
    exit 2
}

# --- 工具 -----------------------------------------------------------------------

need() {
    command -v "$1" >/dev/null 2>&1 || die "找不到 $1。"
}

# 从一段扁平的 JSON 里取一个字段。我们自己的 API 只返回这种 JSON，
# 所以不装 jq 也够用。
#
# **取的是第一个出现的那个键。**
#
# 以前写的是 `sed -n 's/.*"键":.../\1/p'`。那个 `.*` 是贪婪的：它一路吃到最后一个
# `"键":`，所以取到的是**最后一个**同名键。
#
# 而站点的答案里嵌着对象 —— `same_name` 里每一条别人家的策略也有 name / slug /
# repo。于是一个重名的策略，取到的是**别人家的那个**：
#
#     站点说 ?policy=walk  ->  repo 是 neil-jo/microduck-walk
#     贪婪的 sed 取到的是 same_name 里最后一条的 cdeplanne/microduck-walk
#
# 装下去的就是别人家的仓库，而脚本自己毫不知情（目录里有 33 个重名的名字，
# 81 条策略）。
#
# 现在用 grep -o：它把每一个匹配单独吐成一行，再取第一行。
json_str() {
    printf '%s' "$1" \
        | grep -o '"'"$2"'":[[:space:]]*"[^"]*"' \
        | head -n 1 \
        | sed -n 's/^[^:]*:[[:space:]]*"\(.*\)"$/\1/p'
}

json_num() {
    printf '%s' "$1" \
        | grep -o '"'"$2"'":[[:space:]]*[0-9][0-9.]*' \
        | head -n 1 \
        | sed -n 's/^[^:]*:[[:space:]]*\([0-9][0-9.]*\)$/\1/p'
}

# 答案里 `same_name` 装的是**同名的别人家**的策略，每一条都带自己的 repo。
# 它是答案的最后一个键，所以取它的尾巴再数里面的 repo —— 顶层那个 repo
# 在它前面，不会被算进来。数出来的就是「别的几条」。
#
# 答案的形状变了就数不出数来（0），那时候就不出声：宁可不说，也不能说错。
same_name_count() {
    printf '%s' "$1" \
        | sed -n 's/.*"same_name":[[:space:]]*\[\(.*\)/\1/p' \
        | grep -o '"repo":[[:space:]]*"[^"]*"' \
        | wc -l \
        | tr -d ' '
}

# 这份 manifest 真机读不出来吗。答案是 1（有问题）或 0（没问题）。
#
# 站点的答案里 `manifest_problems` 装的是真机解码器读这份 manifest 会出的问题。
# 非空 = 真机会把整个 manifest 读成空的 —— 策略照跑，但每个字段都悄悄没了。
#
# 只判断有没有，不数有几处：要数就得切开 JSON 里的那些句子，而句子将来也许会
# 冒出引号，切错了就会报出一个错的数目。宁可不说个数，也不能说错。
#
# 字段不在答案里（老的站点）算没问题 —— 那样就不出声。
manifest_broken() {
    if printf '%s' "$1" \
        | sed -n 's/.*"manifest_problems":[[:space:]]*\[\([^]]\{1,\}\)\].*/\1/p' \
        | grep -q '[^[:space:]]'; then
        printf '1'
    else
        printf '0'
    fi
}

run() {
    if [ "$DRY_RUN" -eq 1 ]; then
        printf '  会执行：%s\n' "$*"
    else
        printf '  %s\n' "$*"
        "$@"
    fi
}

# 步骤编号。第 0 步（社区策略开关）是固定的 —— 那一步每台机器只做一次。
# 后面的按实际做了几步数：C 类多一步（相位周期），A/B/S 少一步。
STEP=0
step() {
    STEP=$((STEP + 1))
    printf '\n第 %s 步 · %s\n' "$STEP" "$1"
}

# 从机器人当前的配置里读一个字段。读不到就是空字符串。
#
# `robotctl configure --list --json` 输出的是**一个数组**，每项
# {key, value, default, doc}，而且**只列「与默认值不同」的 key**
# （上游叫 Row::differs）。值是**字符串**："true" / "false" / "13.457143"。
#
# 所以「列表里没有这个 key」不等于「没设」—— 它就是默认值。
# 对我们关心的两个 key 来说：
#   policy.allow_community    默认 false（是个 feature，出厂关着）
#   policy.ground_pick_period 默认 unset（没设就按模式解析，走官方的 4.0/3.0）
CFG=""
read_config() {
    CFG="$(robotctl configure --list --json 2>/dev/null || true)"
    if [ -z "$CFG" ]; then
        CFG="$(sudo robotctl configure --list --json 2>/dev/null || true)"
    fi
}

cfg_get() {
    # `|| true` 是有意加的：这台机器上没有 python3 时，这条管道会以 127
    # 结束，而在 `set -e` 下面，`ALLOW="$(cfg_get ...)"` 会跟着整个脚本
    # 一起死掉 —— 用户看到的是第 0 步刚打印出来就没了，什么说明都没有。
    # 读不到就读不到：脚本会当成"跟默认值一样"，然后把手动步骤交出来，
    # 这比一声不吭地退出要好。
    printf '%s' "${CFG:-}" | python3 -c '
import json, sys

want = sys.argv[1]
try:
    rows = json.load(sys.stdin)
except Exception:
    sys.exit(0)

if isinstance(rows, dict):          # 另一种形状：一个对象
    rows = rows.get("policy", rows)
if not isinstance(rows, list):
    sys.exit(0)

for row in rows:
    if not isinstance(row, dict):
        continue
    key = str(row.get("key", ""))
    if key == want or key.endswith("." + want):
        value = row.get("value")
        if isinstance(value, bool):
            print("true" if value else "false")
        elif value is None:
            print("")
        else:
            print(value)
        break
' "$1" 2>/dev/null || true
}

# 两个数是不是同一个数。字符串一样当然算；"13.457143" 和 "13.4571430"
# 也是同一个数，但字符串不一样。
same_value() {
    [ "$1" = "$2" ] && return 0
    python3 -c '
import sys
try:
    a, b = float(sys.argv[1]), float(sys.argv[2])
except ValueError:
    sys.exit(1)
sys.exit(0 if a == b else 1)
' "$1" "$2" 2>/dev/null
}

# --- 改配置：只写用户层，原子替换，绝不碰底层 ------------------------------------

write_config() {
    # 每个参数是 key=value。要写进 $USER_CONFIG 的 [policy] 段，
    # 段里没有就加，段都没有就新建。别的段、别的键一个字节都不动。
    #
    # 锁：跟 robotd_params::edit 用的是不是同一个锁文件，我们不知道，
    # 所以这里既锁一个 sidecar（并发跑的两个脚本互相排斥），也用
    # 临时文件 + rename 原子替换（至少不会写出半个文件、不会把
    # daemon 正在读的文件截断）。丢一次并发改动的风险是有的，
    # 所以写完一定要读回来核对。
    sudo python3 - "$USER_CONFIG" "$@" <<'PY'
import fcntl, os, sys, tempfile

PATH = sys.argv[1]
LOCK = PATH + ".lock"

pairs = []
for arg in sys.argv[2:]:
    key, _, value = arg.partition("=")
    pairs.append((key.strip(), value.strip()))

directory = os.path.dirname(PATH)
os.makedirs(directory, exist_ok=True)

lock_fd = os.open(LOCK, os.O_CREAT | os.O_RDWR, 0o644)
try:
    fcntl.flock(lock_fd, fcntl.LOCK_EX)

    lines = []
    if os.path.exists(PATH):
        with open(PATH, "r") as handle:
            lines = handle.read().splitlines()

    def section(name):
        start = None
        for i, line in enumerate(lines):
            if line.strip() == "[%s]" % name:
                start = i
                break
        if start is None:
            return None, None
        end = len(lines)
        for j in range(start + 1, len(lines)):
            stripped = lines[j].strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                end = j
                break
        return start, end

    start, end = section("policy")
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("[policy]")
        for key, value in pairs:
            lines.append("%s = %s" % (key, value))
    else:
        for key, value in pairs:
            found = False
            for j in range(start + 1, end):
                stripped = lines[j].strip()
                if "=" in stripped and stripped.split("=", 1)[0].strip() == key:
                    lines[j] = "%s = %s" % (key, value)
                    found = True
                    break
            if not found:
                lines.insert(end, "%s = %s" % (key, value))
                end += 1

    handle, temporary = tempfile.mkstemp(dir=directory, prefix=".robotd.", suffix=".tmp")
    with os.fdopen(handle, "w") as out:
        out.write("\n".join(lines) + "\n")
    os.chmod(temporary, 0o644)
    os.replace(temporary, PATH)
    print("wrote %s" % PATH)
finally:
    os.close(lock_fd)
PY
}

# 触发一次 robotd 的策略重载。走 /run/robotd.sock 上的 JSON-RPC，
# 不 systemctl restart robotd —— 那个会断电机控制。
reload_policies() {
    python3 - "$ROBOTD_SOCK" <<'PY'
import json, socket, sys

message = {"jsonrpc": "2.0", "id": 1, "method": "robot.reloadPolicies", "params": None}
try:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(15)
    sock.connect(sys.argv[1])
    sock.sendall((json.dumps(message) + "\n").encode())
    data = sock.recv(65536).decode(errors="replace")
    sock.close()
except Exception as exc:
    print("reload failed: %s" % exc)
    sys.exit(1)

print(data.strip())
if '"accepted":true' not in data.replace(" ", ""):
    sys.exit(1)
PY
}

health_ok() {
    HEALTH="$(robotctl health 2>&1 || true)"
    case "$HEALTH" in
        *degraded*) return 1 ;;
        *) return 0 ;;
    esac
}

manual_allow_community() {
    printf '  这一步脚本没能替你做完。手动画一遍：\n\n'
    printf '      sudo robotctl configure\n\n'
    printf '  ctrl+f → 输入 allow_community → 空格（切到 true）→ y / Enter 存盘\n\n'
    printf '  编辑器会说 updaterd 一秒内就生效，不用重启任何东西。\n'
    printf '  改完回来重跑这个脚本。\n'
    printf '\n'
    printf '  也可以让 agent 替你写（它在鸭子本机跑，需要先 arm）：\n'
    printf '      sudo microduck-agent config --key policy.allow_community --value true\n'
}

manual_period() {
    printf '  这一步脚本没能替你做完。手动画一遍：\n\n'
    printf '      sudo robotctl configure\n\n'
    printf '  ctrl+f → 输入 ground_pick_period → Enter → 输入 %s → Enter\n' "$PERIOD"
    printf '  然后 y / Enter 存盘。\n\n'
    printf '  编辑器会说需要一次 robotd reload（电机不断电），它会自己做。\n'
    printf '  改完回来重跑这个脚本。\n'
    printf '\n'
    printf '  也可以让 agent 替你写（它在鸭子本机跑，需要先 arm）：\n'
    printf '      sudo microduck-agent config --key policy.ground_pick_period --value %s\n' "$PERIOD"
}

# --- 1. 这是不是一台真机 ---------------------------------------------------------

if ! command -v robotctl >/dev/null 2>&1; then
    die "找不到 robotctl —— 这个脚本要在真机上跑。
它得从板子上执行，或者拷到板子上再跑。这台机器上没装真机运行时。"
fi

if ! robotctl policy list >/dev/null 2>&1; then
    die "robotctl policy list 跑不起来 —— 这台机器上大概没装真机运行时。
这个脚本要在真机上跑：把它拷到小鸭的板子上，或者从板子上执行。"
fi

printf '\n'
printf 'MicroDuck 策略安装\n'
printf '──────────────────\n'

# --- 2. 问站点这个策略该怎么装 ---------------------------------------------------

if [ -z "$REPO" ]; then
    need curl
    API=""
    # 名字放在查询参数里，不放在路径里。
    #
    # 目录里的策略名不总是路径安全的：有叫 "Amour Impossible" 的（带空格），
    # 有叫 "Kick (right foot)" 的（带括号），还有中文名。curl 见到 URL 里的
    # 空格和括号会直接拒绝：
    #
    #     curl: (3) URL rejected: Malformed input to a URL function
    #
    # 也就是说按名字装这些策略，请求根本没离开机器。查询参数由 curl 自己转义
    # （--data-urlencode），所以这里什么都不用自己写。
    if API="$(curl -fsSL --max-time 20 --get --data-urlencode "policy=$POLICY_NAME" "$SITE/api/policy" 2>/dev/null)"; then
        :
    else
        API=""
    fi

    if [ -n "$API" ]; then
        REPO="$(json_str "$API" repo)"
        CLASS="$(json_str "$API" class)"
        SLOT="$(json_str "$API" slot)"
        # 优先用站点给的 period_text —— 那是 manifest 里原样的那串数字，
        # 不是从浮点数重新算出来的。重新算会四舍五入，周期一偏动作就偏。
        PERIOD="$(json_str "$API" period_text)"
        if [ -z "$PERIOD" ]; then
            PERIOD="$(json_num "$API" period_s)"
        fi
        # slug 是策略的地址。名字可能有空格（"Kick (right foot)"），slug
        # 不会 —— 链接里塞个带空格的地址，复制出去就不是个地址了。
        POLICY_SLUG="$(json_str "$API" slug)"
        if [ -z "$POLICY_SLUG" ]; then
            POLICY_SLUG="$POLICY_NAME"
        fi
        # 这个名字是不是唯一的。目录里有一批名字不唯一（几十组、八十来条
        # 策略）—— 策略页上写着「这个名字不唯一」并给出别的几条，给 agent 的
        # 说明书也让 agent 先问用户要哪一条。但人跑这个脚本的时候没有人问。
        SAME_COUNT="$(same_name_count "$API")"
        # 这份 manifest 真机读不出来吗。真机会把整个文件读成空的 —— 策略照跑，
        # 但每个字段都悄悄没了。装上去的可能不是你想装的那个东西。
        MANIFEST_BROKEN="$(manifest_broken "$API")"
    fi
fi

if [ -z "$REPO" ]; then
    die "站点上没有找到叫 '$POLICY_NAME' 的策略（$SITE 说不认识它）。
可以先看看目录：$SITE/
也可以手动指定：--repo owner/microduck-<name> --class A|B|C|S"
fi

case "$CLASS" in
    A|B|C|S) ;;
    *) die "不知道这个策略属于哪一类（class='$CLASS'）。请用 --class A|B|C|S 说明。" ;;
esac

printf '策略：%s\n' "$POLICY_NAME"
printf '仓库：%s\n' "$REPO"
printf '类别：%s\n' "$CLASS"

# 这个名字不唯一，脚本得自己说：策略页上写着「这个名字不唯一」并给出别的
# 几条，给 agent 的说明书也让 agent 先问用户要哪一条 —— 但人跑这个脚本的
# 时候没有人问，脚本一声不吭就装上了目录里的那一条。
if [ -n "$SAME_COUNT" ] && [ "$SAME_COUNT" -gt 0 ]; then
    printf '\n'
    printf '⚠ 这个名字不唯一：目录里还有 %s 条策略也叫「%s」。\n' "$SAME_COUNT" "$POLICY_NAME"
    printf '  这次装的是 %s。要装其中另一条，用 --repo <仓库> --class A|B|C|S 明确指定。\n' "$REPO"
    printf '  那几条在策略页上列着：%s/p/%s\n' "$SITE" "$POLICY_SLUG"
fi

# 这份 manifest 真机读不出来。策略页上写着红框，install.json 里也有这份清单，
# 但装策略的两条路都拿不到它 —— 于是脚本一声不吭就装上了。
#
# 这时候装上去的可能不是用户以为的那条策略：真机会把整个 manifest 当成空的，
# 策略照跑，但每个字段都悄悄没了。
if [ -n "$MANIFEST_BROKEN" ] && [ "$MANIFEST_BROKEN" -gt 0 ]; then
    printf '\n'
    printf '⚠ 这份 manifest 真机读不出来。\n'
    printf '  真机会把整个 manifest 当成空的 —— 策略照跑，但每个字段都悄悄没了。\n'
    printf '  装上去的可能不是你想装的那个东西。建议先别装。\n'
    printf '  哪几处不对，策略页上写着：%s/p/%s\n' "$SITE" "$POLICY_SLUG"
fi

# --- 3. 社区策略开关 -------------------------------------------------------------

read_config

printf '\n第 0 步 · 社区策略开关\n'
ALLOW="$(cfg_get allow_community)"
if [ "$ALLOW" = "true" ]; then
    printf '  policy.allow_community 已经是 true。\n'
else
    if [ "$ALLOW" = "false" ]; then
        printf '  policy.allow_community 现在是 false —— 真机会拒收别人发布的策略。\n'
    else
        # --list 只列「与默认值不同」的 key，所以列表里没有这一项，
        # 说的是它跟默认值一样：出厂是 false，真机会拒收别人发布的策略。
        printf '  policy.allow_community 跟默认值一样（出厂是 false）——\n'
        printf '  真机会拒收别人发布的策略。\n'
    fi

    if [ "$DRY_RUN" -eq 1 ]; then
        printf '  会写入 %s 的 [policy] 段：allow_community = true\n' "$USER_CONFIG"
        printf '  （allow_community 由 updaterd 每次拉之前读，不需要 reload）\n'
    else
        printf '  正在写进用户配置层 %s：\n' "$USER_CONFIG"
        if write_config "allow_community=true" >/dev/null 2>&1; then
            read_config
            if [ "$(cfg_get allow_community)" = "true" ]; then
                printf '  ✔ 写好了。updaterd 每次拉之前都读它，不用重启任何东西。\n'
            else
                printf '  ✘ 写进去了，但读回来还是不对。\n'
                manual_allow_community
                exit 1
            fi
        else
            printf '  ✘ 没能写进去。\n'
            manual_allow_community
            exit 1
        fi
    fi
fi

# --- 4. 装 -----------------------------------------------------------------------

# 装之前先看一眼。这台机器如果已经是 degraded（配置层被整层丢掉了），
# 装上去的策略会跟着那层一起丢掉 —— upstream 自己会拒（"refusing to write a
# config robotd would reject"），但那句话不会告诉你真正的问题在哪儿。
if ! health_ok; then
    printf '  ✘ robotctl health 报 degraded —— 这台机器的配置层已经被整层丢掉了。\n'
    printf '     用户层 %s 里任何一项写错都会这样。先修好它再装。\n' "$USER_CONFIG"
    exit 1
fi

step 装

case "$CLASS" in
    A)
        run sudo robotctl policy add "$POLICY_NAME" "$REPO"
        TRIGGER="robotctl robot do $POLICY_NAME"
        BIND_TARGET="$POLICY_NAME"
        BIND_DEFAULT="x"
        BIND_NOTE="X 键出厂是空的。"
        ;;
    B)
        [ -n "$SLOT" ] || SLOT="walk"
        run sudo robotctl policy load "$SLOT" "$REPO"
        TRIGGER="（不用按钮 —— 用手柄推杆走）"
        BIND_TARGET=""
        BIND_DEFAULT=""
        BIND_NOTE=""
        ;;
    C)
        [ -n "$SLOT" ] || SLOT="ground_pick"
        run sudo robotctl policy load "$SLOT" "$REPO"
        TRIGGER="robotctl robot do ground_pick"
        BIND_TARGET="ground_pick"
        BIND_DEFAULT="b"
        BIND_NOTE="B 键出厂就绑着 ground_pick。"
        ;;
    S)
        run sudo robotctl policy load sitstand "$REPO"
        TRIGGER="robotctl robot do sit_toggle"
        BIND_TARGET="sit_toggle"
        BIND_DEFAULT="a"
        BIND_NOTE="A 键出厂就绑着 sit_toggle。"
        ;;
esac

# --- 5. 相位周期（只有 C 类要） ---------------------------------------------------
#
# 周期在装完之后才设，这个顺序是有后果的：
#
#   `robotctl policy load` 写完槽就换策略，它**不重读配置** —— 机器人在
#   那期间还是按旧周期跑。反过来先设周期：下载那几分钟里机器人自己的地面
#   动作就按新周期跑了；装失败的话那个周期还留在配置里，下一个动作接着
#   按错的周期跑。
#
#   装完再设周期，这一次重读干两件事：把周期带起来，也把第 1 步写进配置
#   的槽带起来。电机不断电。

if [ "$CLASS" = "C" ]; then
    step 相位周期

    case "$PERIOD" in
        '')
            die "这个策略没有给出相位周期。脚本不猜这个数 —— ground_pick_period 填错了，
动作就会用错的相位速度跑（踉跄、跛行、摔倒，或者干脆不会结束）。
请看策略页上写的那个数，用 --period <秒> 明确传进来。"
            ;;
        *[!0-9.]*)
            die "周期 '$PERIOD' 不是个数。脚本只填策略 manifest 里 command.period_s 那一个值。"
            ;;
    esac

    CURRENT="$(cfg_get ground_pick_period)"
    if [ -n "$CURRENT" ] && same_value "$CURRENT" "$PERIOD"; then
        printf '  ground_pick_period 已经是 %s —— 不用重写，但还是要重读一次配置（下面说为什么）。\n' "$PERIOD"
    elif [ "$DRY_RUN" -eq 1 ]; then
        printf '  会写入 %s 的 [policy] 段：ground_pick_period = %s\n' "$USER_CONFIG" "$PERIOD"
    else
        printf '  周期要设成 %s 秒（这个数来自策略 manifest 的 command.period_s）。\n' "$PERIOD"
        if [ -n "$CURRENT" ]; then
            printf '  现在是 %s —— 不是这个数就意味着动作会用错的相位速度跑。\n' "$CURRENT"
        else
            printf '  现在它没设（unset），真机会用官方的那个周期（走路 4.0 秒 / 轮滑 3.0 秒）。\n'
        fi
        printf '  正在写进用户配置层 %s：\n' "$USER_CONFIG"
        if ! write_config "ground_pick_period=$PERIOD" >/dev/null 2>&1; then
            printf '  ✘ 没能写进去。\n'
            manual_period
            exit 1
        fi
    fi

    # 这一次重读是必须的，不是保险：load 换策略的时候不重读配置，
    # 所以周期得靠它带起来 —— 槽也是（槽在第 1 步已经写进配置了）。
    if [ "$DRY_RUN" -eq 1 ]; then
        printf '  然后触发一次 robotd 策略重载（不动电机）：槽和周期在这一次重读里一起生效。\n'
    else
        printf '  正在触发 robotd 策略重载（不是 systemctl restart —— 那个会断电机控制）：\n'
        if ! reload_policies >/dev/null 2>&1; then
            printf '  ✘ 重载没成功。\n'
            manual_period
            exit 1
        fi
        printf '  ✔ 重载成功。\n'
        read_config
        if ! same_value "$(cfg_get ground_pick_period)" "$PERIOD"; then
            printf '  ✘ 重载之后读回来还是不对。\n'
            manual_period
            exit 1
        fi
        printf '  ✔ ground_pick_period 现在是 %s。\n' "$PERIOD"
    fi

    if [ "$DRY_RUN" -eq 0 ] && ! health_ok; then
        printf '  ✘ robotctl health 报 degraded —— 配置层被整层丢掉了。\n'
        printf '     用户层里任何一项写错都会这样。检查 %s 里的 [policy] 段。\n' "$USER_CONFIG"
        exit 1
    fi
fi

# --- 6. 绑键 --------------------------------------------------------------------

BIND_CMD=""
if [ -n "$BIND_TARGET" ]; then
    BIND_CMD="sudo robotctl pad bind ${BIND:-$BIND_DEFAULT} $BIND_TARGET"
    if [ -n "$BIND" ]; then
        step 绑到手柄
        run $BIND_CMD
    fi
fi

# --- 7. 收尾 --------------------------------------------------------------------

printf '\n装好了。\n\n'
printf '触发：%s\n' "$TRIGGER"
if [ -n "$BIND_CMD" ]; then
    if [ -n "$BIND" ]; then
        printf '已经绑到 %s 键上了。\n' "$BIND"
    else
        printf '绑到一个键上：\n'
        printf '  %s\n' "$BIND_CMD"
        [ -n "$BIND_NOTE" ] && printf '%s\n' "$BIND_NOTE"
    fi
else
    printf '这个策略用手柄推杆触发，不需要绑键。\n'
fi
if [ "$CLASS" = "A" ]; then
    printf '\n注意：技能要真机在动的时候才会跑 —— 先在手柄上按一下 Start。\n'
fi
printf '\n'
printf '%s\n' "$SAFETY"
printf '\n'
printf '想看这个策略是什么：%s/p/%s\n' "$SITE" "$POLICY_SLUG"
