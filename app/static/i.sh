#!/bin/sh
# MicroDuck 策略一键安装。
#
#   curl -fsSL https://microduck.20231114.xyz/i.sh | sh -s -- <策略名>
#   curl -fsSL https://microduck.20231114.xyz/i.sh | sh -s -- <策略名> --bind x
#   curl -fsSL https://microduck.20231114.xyz/i.sh | sh -s -- <策略名> --dry-run
#
# 装机的活是真机自己干的（robotctl），这个脚本只做三件事：
#   1. 确认你确实在真机上
#   2. 检查社区策略开关有没有开 —— 没开就告诉你该改哪一行，不替你改文件
#   3. 按这个策略的类别跑正确的安装命令
#
# 纯 POSIX shell。没有 bashism。

set -eu

SITE="${MICRODUCK_SITE:-https://microduck.20231114.xyz}"
POLICY_NAME=""
BIND=""
DRY_RUN=0
REPO=""
CLASS=""
SLOT=""
PERIOD=""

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

# 从一段扁平的 JSON 里取一个字符串字段。我们自己的 API 只返回这种 JSON，
# 所以不装 jq 也够用。
json_str() {
    printf '%s' "$1" | sed -n 's/.*"'"$2"'":[[:space:]]*"\([^"]*\)".*/\1/p'
}

json_num() {
    printf '%s' "$1" | sed -n 's/.*"'"$2"'":[[:space:]]*\([0-9][0-9.]*\).*/\1/p'
}

run() {
    if [ "$DRY_RUN" -eq 1 ]; then
        printf '  会执行：%s\n' "$*"
    else
        printf '  %s\n' "$*"
        "$@"
    fi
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
    if API="$(curl -fsSL --max-time 20 "$SITE/api/policy/$POLICY_NAME" 2>/dev/null)"; then
        :
    else
        API=""
    fi

    if [ -n "$API" ]; then
        REPO="$(json_str "$API" repo)"
        CLASS="$(json_str "$API" class)"
        SLOT="$(json_str "$API" slot)"
        PERIOD="$(json_num "$API" period_s)"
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

# --- 3. 社区策略开关 -------------------------------------------------------------

CFG=""
if CFG="$(robotctl configure --list --json 2>/dev/null)" || CFG="$(robotctl configure --list 2>/dev/null)"; then
    :
else
    CFG=""
fi

ALLOW="unknown"
if [ -n "$CFG" ]; then
    if printf '%s' "$CFG" | grep -Eq '"allow_community"[[:space:]]*:[[:space:]]*true'; then
        ALLOW="true"
    elif printf '%s' "$CFG" | grep -Eq '"allow_community"[[:space:]]*:[[:space:]]*false'; then
        ALLOW="false"
    fi
fi

printf '\n第 0 步 · 社区策略开关\n'
if [ "$ALLOW" = "true" ]; then
    printf '  policy.allow_community 已经是 true。\n'
else
    if [ "$ALLOW" = "unknown" ]; then
        printf '  读不到 policy.allow_community 的状态 —— 没人动过的机器 --list 什么都不打印，\n'
        printf '  而它的默认值是 false。\n'
    else
        printf '  policy.allow_community 现在是 false —— 真机会拒收别人发布的策略。\n'
    fi
    printf '  这一步每台机器只做一次，手动改：\n\n'
    printf '      sudo robotctl configure\n\n'
    printf '  找到 [policy] 段，把这一行改成 true：\n\n'
    printf '      [policy]\n'
    printf '      allow_community = true\n\n'
    printf '  存盘之后回来重新跑这个脚本。\n'
    printf '  （不要手改 /var/lib/robot/robotd.toml —— 它的每次保存都要过真机自己的校验器。）\n\n'
    exit 1
fi

# --- 4. 装 ----------------------------------------------------------------------

printf '\n第 1 步 · 装\n'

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
        if [ -n "$PERIOD" ]; then
            CURRENT=""
            if [ -n "$CFG" ]; then
                CURRENT="$(printf '%s' "$CFG" | sed -n 's/.*"ground_pick_period"[[:space:]]*:[[:space:]]*\([0-9][0-9.]*\).*/\1/p')"
            fi
            if [ "$CURRENT" = "$PERIOD" ]; then
                printf '  ground_pick_period 已经是 %s。\n' "$PERIOD"
            else
                printf '  相位周期要在机器人的配置里设成 %s 秒。\n' "$PERIOD"
                printf '  这个数字不在策略里 —— 真机的解码器会把它丢掉，只认机器人自己的配置。\n'
                printf '  这一步要手动做一次：\n\n'
                printf '      sudo robotctl configure\n\n'
                printf '  找到 [policy] 段，加上或改成：\n\n'
                printf '      [policy]\n'
                printf '      ground_pick_period = %s\n\n' "$PERIOD"
                printf '  改完存盘，电机不断电。然后回来重新跑这个脚本。\n\n'
                exit 1
            fi
        else
            printf '  不知道这个动作的相位周期。请在机器人配置里设 [policy] ground_pick_period。\n\n'
            exit 1
        fi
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

# --- 5. 绑键 --------------------------------------------------------------------

if [ -n "$BIND_TARGET" ]; then
    BIND_CMD="sudo robotctl pad bind ${BIND:-$BIND_DEFAULT} $BIND_TARGET"
    if [ -n "$BIND" ]; then
        printf '\n第 2 步 · 绑到手柄\n'
        run $BIND_CMD
    fi
else
    BIND_CMD=""
fi

# --- 6. 收尾 --------------------------------------------------------------------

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
printf '\n'
if [ "$CLASS" = "A" ]; then
    printf '注意：技能要真机在动的时候才会跑 —— 先在手柄上按一下 Start。\n'
fi
printf '\n'
printf '%s\n' "$SAFETY"
printf '\n'
printf '想看这个策略是什么：%s/p/%s\n' "$SITE" "$POLICY_NAME"
