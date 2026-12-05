#!/usr/bin/env bash
#
# 部署 MicroDuck 策略库到 dedirock18。
#
#   ./deploy/deploy.sh          # 从这台 Mac 推
#   ./deploy/deploy.sh          # GitHub Actions 里也跑这个
#
# 分成两半：
#   · 这里（客户端）负责把代码用 tar-over-ssh 推过去，再叫服务器上的
#     deploy/setup.sh 装依赖、配 systemd、换 nginx。
#   · deploy/setup.sh（服务器侧）负责装依赖、配 systemd、换 nginx。
#
# 服务器上没装 git，仓库又是私有的，所以代码不走 git clone ——
# 推过去就完了，也不用给服务器发 GitHub 凭据。
#
# 幂等：可以反复跑。

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"

HOST="${MICRODUCK_HOST:-dedirock18}"
# 本机 ~/.ssh/config 里已有 dedirock18 这个别名（端口 2222）。
# CI 里没有别名，端口靠 MICRODUCK_PORT 传。
PORT="${MICRODUCK_PORT:-}"

REMOTE_REPO=/opt/microduck-platform/repo
DOMAIN=microduck.20231114.xyz

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m警告:\033[0m %s\n' "$*" >&2; }

# 额外传给 ssh 的选项。本机要是直连不上这台机器（网络封了、或者中间有
# 台机器能连），就走中转：
#
#   MICRODUCK_SSH_OPTS="-J rack9gb"
#
# 不给就是直连 —— CI 里也是直连，那边的 IP 没被封。
SSH_OPTS="${MICRODUCK_SSH_OPTS:-}"

ssh_run() {
    if [ -n "$PORT" ]; then
        ssh $SSH_OPTS -p "$PORT" "$@"
    else
        ssh $SSH_OPTS "$@"
    fi
}

say "推代码到 $HOST:$REMOTE_REPO"
# 先解到临时目录再整体换过去，免得删掉的文件还留在服务器上。
#
# 临时目录带远程 shell 自己的 pid：CI 和手动部署撞在一起时，两个部署
# 会互相删掉对方的暂存目录，把 repo/ 搞成 repo/repo.tmp 那种形状。
# （这里的 $$ 要转义 —— 外层是双引号，不转义就被本机 shell 展开了。）
tar czf - \
    --exclude='.git' --exclude='.venv' --exclude='__pycache__' \
    --exclude='*.pyc' --exclude='data' --exclude='.DS_Store' \
    -C "$ROOT" . 2>/dev/null | ssh_run "$HOST" \
    "set -e
     T=$REMOTE_REPO.tmp.\$\$
     O=$REMOTE_REPO.old.\$\$
     rm -rf \$T \$O
     mkdir -p \$T
     tar xzf - -C \$T
     if [ -d $REMOTE_REPO ]; then mv $REMOTE_REPO \$O; fi
     mv \$T $REMOTE_REPO
     rm -rf \$O
     find $REMOTE_REPO -name '._*' -delete
     echo '  代码到位'"

say "服务器侧安装"
ssh_run "$HOST" "bash $REMOTE_REPO/deploy/setup.sh"

if [ -n "${HF_TOKEN:-}" ]; then
    say "同步 HF_TOKEN"
    # 走 stdin，不进命令行 —— 服务器上的 ps 看不到，也不进 shell 历史。
    # 只改 HF_TOKEN 这一行，服务器上别的设置不动。
    printf '%s' "$HF_TOKEN" | ssh_run "$HOST" 'set -e
        umask 077
        cat > /tmp/hf_token
        python3 - <<PY
import pathlib
p = pathlib.Path("/etc/microduck-platform.env")
lines = []
if p.exists():
    lines = [l for l in p.read_text().splitlines() if not l.startswith("HF_TOKEN=")]
token = pathlib.Path("/tmp/hf_token").read_text().strip()
lines.append("HF_TOKEN=" + token)
p.write_text("\n".join(lines) + "\n")
PY
        rm -f /tmp/hf_token
        chown root:www-data /etc/microduck-platform.env
        chmod 640 /etc/microduck-platform.env
        systemctl restart microduck-platform.service
        echo "  HF_TOKEN 已更新，服务已重启"'
    # 有 token 才能把目录列出来（Hub 按 IP 限流，匿名调用很容易吃 429）。
    # 顺手刷一次，不用等 15 分钟的缓存过期。
    ssh_run "$HOST" "cd /opt/microduck-platform && sudo -u www-data \
        .venv/bin/python -m app.cli refresh-catalog --force || true"
fi

say "冒烟检查"
code=$(curl -s -o /dev/null -w '%{http_code}' "https://$DOMAIN/")
[ "$code" = 200 ] || { echo "首页返回 ${code}，应为 200"; exit 1; }
code=$(curl -s -o /dev/null -w '%{http_code}' "https://$DOMAIN/healthz")
[ "$code" = 200 ] || { echo "healthz 返回 ${code}，应为 200"; exit 1; }
code=$(curl -s -o /dev/null -w '%{http_code}' "https://$DOMAIN/tasks")
[ "$code" = 200 ] || { echo "任务板返回 ${code}，应为 200"; exit 1; }

# 样式表要和刚推上去的那一份逐字节相同。
#
# 不能直接 curl /assets/style.css：nginx 给 /assets/ 发的是 30 天 immutable，
# Cloudflare 也照着缓存，于是不带版本号的地址会一直给上一次部署的那一份 ——
# 查它只能证明"那儿有个东西"，证明不了"新的到了"。首页里的地址带
# ?v=<内容指纹>，那个才是这一次部署的，把它和本地文件对一下。
#
# Accept-Encoding: identity 是必须的：不然 Cloudflare 送回来的是压缩过的字节，
# cmp 会说不一样，而文件其实一模一样。
have=$(curl -fsSL -H 'Accept-Encoding: identity' "https://$DOMAIN/" \
    | tr -d '\n' \
    | sed -n 's|.*style\.css?v=\([0-9a-f]*\).*|\1|p')
[ -n "$have" ] || { echo "首页里没找到样式表的版本号 —— 页面结构变了？"; exit 1; }
served=$(mktemp)
trap 'rm -f "$served"' EXIT
curl -fsSL -H 'Accept-Encoding: identity' "https://$DOMAIN/assets/style.css?v=$have" -o "$served"
if ! cmp -s "$served" "$ROOT/app/static/style.css"; then
    echo "线上样式表和本地那份不一样 —— 新的没上去。"
    exit 1
fi
echo "  ✓ 首页 200 / healthz 200 / 任务板 200 / 样式指纹 ${have}"

printf '\033[1;32m✓\033[0m 已上线 https://%s/\n' "$DOMAIN"
