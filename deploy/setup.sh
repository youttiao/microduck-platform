#!/usr/bin/env bash
#
# 服务器侧：把 MicroDuck 策略库装起来 / 更新到最新。
#
# 代码不由这个脚本拉 —— 客户端脚本 deploy/deploy.sh 先把代码用
# tar-over-ssh 推到 /opt/microduck-platform/repo，再调用这里。
# 这么分是因为这台机器上没装 git，而且仓库是私有的，
# 让服务器自己去 clone 反而要给它 GitHub 凭据。
#
# 幂等：可以反复跑。

set -euo pipefail

APP_DIR=/opt/microduck-platform
REPO_DIR=${REPO_DIR:-$APP_DIR/repo}
SERVICE=microduck-platform.service
DOMAIN=microduck.20231114.xyz

# nginx 站点。名字必须和现在线上的那个一致，不然同一个 server_name
# 会被 nginx 当成两个站点，重复的 upstream 定义还会直接让 nginx 起不来。
NGINX_AVAILABLE=/etc/nginx/sites-available/microduck
NGINX_ENABLED=/etc/nginx/sites-enabled/microduck
NGINX_SRC=$REPO_DIR/deploy/nginx/$DOMAIN.conf

WWW=/var/www/microduck-platform
ENV_FILE=/etc/microduck-platform.env

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m警告:\033[0m %s\n' "$*" >&2; }

say "目录"
id -u www-data >/dev/null 2>&1 || useradd --system --no-create-home www-data
mkdir -p "$APP_DIR/data" "$REPO_DIR" "$WWW"
chown -R www-data:www-data "$APP_DIR/data"

# 一次只跑一个安装。CI 和手动部署撞在一起的时候，两个 setup.sh 会互相
# 踩对方的暂存目录 —— 2026-12-01 就这么把 app/ 搞成了 app/app.new，
# 服务起不来（"Could not import module app.main"）。
# 拿不到锁就等，最多等 5 分钟。
LOCK=/var/lock/microduck-platform-deploy.lock
mkdir -p "$(dirname "$LOCK")"
exec 9>"$LOCK"
if ! flock -w 300 9; then
    warn "等不到部署锁（${LOCK}）—— 前面那次部署还没结束。"
    exit 1
fi

say "Python 依赖"
if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
    # ensurepip 在 Ubuntu 上是单独的包。没有它 python3 -m venv 会建出一个
    # 没有 pip 的空壳，装依赖那一步就会莫名其妙地失败。
    if ! python3 -c 'import ensurepip' >/dev/null 2>&1; then
        say "装 python3-venv"
        DEBIAN_FRONTEND=noninteractive apt-get install -y "python3.$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')-venv" \
            || warn "python3-venv 装不上 —— venv 可能建不起来"
    fi
    rm -rf "$APP_DIR/.venv"
    python3 -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r "$REPO_DIR/requirements.txt"

say "应用文件"
# 跑的是 $APP_DIR 下的副本，这样 systemd 的 ProtectSystem=strict
# 和 ReadWritePaths 才干净。旧目录留着，等新的换上去再删 ——
# 免得服务在拷贝的半秒里找不到模块。
#
# 暂存目录带自己的 pid：万一两个部署真的撞上了（锁没拿到、或有人绕过
# 脚本手动改），各自解到各自的目录，谁也踩不到谁。固定名字的
# app.new/app.old 会互相删掉对方的暂存目录 —— 2026-12-01 就这么把
# app/ 搞成了 app/app.new，服务直接起不来。
STAGE="$APP_DIR/app.new.$$"
OLD="$APP_DIR/app.old.$$"
trap 'rm -rf "$STAGE" "$OLD"' EXIT
rm -rf "$STAGE" "$OLD"
cp -a "$REPO_DIR/app" "$STAGE"
find "$STAGE" -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
if [ -d "$APP_DIR/app" ]; then
    mv "$APP_DIR/app" "$OLD"
fi
mv "$STAGE" "$APP_DIR/app"
rm -rf "$OLD"
find "$APP_DIR/app" -type d -exec chmod 755 {} \;
find "$APP_DIR/app" -type f -exec chmod 644 {} \;

say "训练任务板的数据"
# TASKS.json 是 91 个任务的清单（按安装类别分好，C 类还带算好的
# ground_pick_period）。它跟应用代码是邻居，在 microduck_rl 那边的
# tools/introspect_tasks.py 生成。跟着部署一份过去，站点才读得到。
if [ -f "$REPO_DIR/TASKS.json" ]; then
    install -m 644 "$REPO_DIR/TASKS.json" "$APP_DIR/TASKS.json"
    chown root:www-data "$APP_DIR/TASKS.json"
else
    warn "仓库里没有 TASKS.json —— 任务板会是空的。生成方法："
    warn "  cd microduck_rl && .venv/bin/python tools/introspect_tasks.py"
fi

say "环境变量"
if [ ! -f "$ENV_FILE" ]; then
    cat > "$ENV_FILE" <<'EOF'
# HF_TOKEN 放这儿。公开仓库不需要它，但 Hub 的 API 会按 IP 限流，
# 匿名调用很容易拿到 429 —— 那样目录会一直是空的。
#
# 这个文件 640 root:www-data，systemd 用 EnvironmentFile 读它。
# token 只从这儿读，永远不进仓库。
HF_OWNER=youttiao
HF_TAG=microduck
SITE_ORIGIN=https://microduck.20231114.xyz

# 模拟器（另一个服务）。留空就整个站没有模拟器那一块。
#
# SIM_URL 必须是**公网地址** —— 视频是访客的浏览器去取的，不是站点代取。
#   SIM_URL=https://microduck.20231114.xyz/sim
#
# SIM_INTERNAL_URL 是站点自己去问模拟器时用的地址（渲染报告）。
# 填回环地址就行，省得从公网绕一圈 Cloudflare 再回来。
#   SIM_INTERNAL_URL=http://127.0.0.1:8791
# SIM_ID_TEMPLATE={name}

# 车主口令。留空 /owner/* 整个不存在（404），不会留一个半开的门。
# OWNER_TOKEN=改成一个长随机的
EOF
    chmod 640 "$ENV_FILE"
    chown root:www-data "$ENV_FILE"
    warn "已经建好 $ENV_FILE —— 把 HF_TOKEN 填进去再重启服务。"
fi

say "systemd"
install -m 644 "$REPO_DIR/deploy/systemd/$SERVICE" "/etc/systemd/system/$SERVICE"
systemctl daemon-reload
systemctl enable --now "$SERVICE"
systemctl restart "$SERVICE"

say "等它起来"
ready=0
for _ in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:8790/healthz" >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 1
done
if [ "$ready" != 1 ]; then
    warn "应用 30 秒内没起来 —— 看 journalctl -u $SERVICE"
    journalctl -u "$SERVICE" --no-pager -n 30 || true
    exit 1
fi
say "应用好了"

say "nginx"
if [ -f "$NGINX_SRC" ]; then
    # 维护页：应用没起来的时候别甩裸 502 给用户
    if [ -f "$REPO_DIR/deploy/_down.html" ]; then
        install -m 644 "$REPO_DIR/deploy/_down.html" "$WWW/_down.html"
    fi

    [ -f "$NGINX_AVAILABLE" ] && cp -a "$NGINX_AVAILABLE" "$NGINX_AVAILABLE.bak"
    install -m 644 "$NGINX_SRC" "$NGINX_AVAILABLE"

    # 只留一个站点文件。以前的名字是 microduck.20231114.xyz.conf，
    # 留着会和上面那个 server_name 打架。
    rm -f /etc/nginx/sites-enabled/microduck.20231114.xyz.conf
    ln -sfn "$NGINX_AVAILABLE" "$NGINX_ENABLED"

    if nginx -t; then
        systemctl reload nginx
    else
        warn "nginx -t 没过 —— 回滚到旧配置"
        [ -f "$NGINX_AVAILABLE.bak" ] && cp -a "$NGINX_AVAILABLE.bak" "$NGINX_AVAILABLE"
        nginx -t && systemctl reload nginx
        exit 1
    fi
else
    warn "找不到 $NGINX_SRC —— nginx 没动。"
fi

say "目录刷新"
# 目录数据存在站点自己的 SQLite 里，得让 www-data 能写。
# -m app.cli 认的是包，所以要 cd 到 ${APP_DIR}（app/ 的上一级）。
( cd "$APP_DIR" && sudo -u www-data "$APP_DIR/.venv/bin/python" -m app.cli refresh-catalog --force ) || \
    warn "目录没刷新成 —— 可能是 HF 限流或者没配 HF_TOKEN。站点会先显示缓存。"

say "完成"
printf '  https://%s/\n' "$DOMAIN"
