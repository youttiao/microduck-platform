#!/usr/bin/env bash
#
# 部署 MicroDuck 策略库到 dedirock18。
#
#   ssh dedirock18 'bash -s' < deploy/deploy.sh
#
# 这台机器只有 1 vCPU / 1 GB 内存，所以：
#   · 只跑一个 uvicorn worker
#   · 静态资源交给 nginx，nginx 直接读磁盘
#   · 数据库就是一个 SQLite 文件
#
# 幂等：可以反复跑。

set -euo pipefail

APP_DIR=/opt/microduck-platform
REPO_DIR=${REPO_DIR:-$APP_DIR/repo}
SERVICE=microduck-platform.service
NGINX_SITE=/etc/nginx/sites-enabled/microduck.20231114.xyz.conf
NGINX_SRC=$APP_DIR/repo/deploy/nginx/microduck.20231114.xyz.conf
DOMAIN=microduck.20231114.xyz

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m警告:\033[0m %s\n' "$*" >&2; }

say "系统用户与目录"
id -u www-data >/dev/null 2>&1 || useradd --system --no-create-home www-data
mkdir -p "$APP_DIR/data"
chown -R www-data:www-data "$APP_DIR/data"

say "拉代码"
if [ -d "$REPO_DIR/.git" ]; then
    git -C "$REPO_DIR" fetch --all --tags
    git -C "$REPO_DIR" reset --hard origin/main
else
    git clone https://github.com/youttiao/microduck-platform.git "$REPO_DIR"
fi

say "Python 依赖"
if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
    python3 -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r "$REPO_DIR/requirements.txt"

say "应用文件"
# 应用代码跟着仓库走，但跑的是 $APP_DIR 下的副本，这样 systemd 的
# ProtectSystem=strict 和 ReadWritePaths 才干净。
if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete \
        --exclude '.git' --exclude '.venv' --exclude 'data' \
        "$REPO_DIR/app/" "$APP_DIR/app/"
else
    rm -rf "$APP_DIR/app"
    cp -a "$REPO_DIR/app" "$APP_DIR/app"
fi

say "训练任务板的数据"
# TASKS.json 是 91 个任务的清单（按安装类别分好，C 类还带算好的
# ground_pick_period）。它现在跟应用代码是邻居，在 microduck_rl 那边的
# tools/introspect_tasks.py 生成。跟着部署一份过去，站点才读得到。
TASKS_SRC="${TASKS_SRC:-$APP_DIR/repo/TASKS.json}"
if [ ! -f "$TASKS_SRC" ]; then
    TASKS_SRC="$APP_DIR/repo/../TASKS.json"
fi
if [ -f "$TASKS_SRC" ]; then
    install -m 644 "$TASKS_SRC" "$APP_DIR/TASKS.json"
    chown root:www-data "$APP_DIR/TASKS.json"
    echo "  用了 $TASKS_SRC"
else
    warn "没找到 TASKS.json —— 任务板会是空的。生成方法："
    warn "  cd microduck_rl && .venv/bin/python ../tools/introspect_tasks.py"
fi

say "环境变量"
if [ ! -f /etc/microduck-platform.env ]; then
    cat > /etc/microduck-platform.env <<'EOF'
# HF_TOKEN 放这儿。公开仓库不需要它，但 Hub 的 API 会按 IP 限流，
# 匿名调用很容易拿到 429。
HF_OWNER=youttiao
HF_TAG=microduck
SITE_ORIGIN=https://microduck.20231114.xyz
EOF
    chmod 640 /etc/microduck-platform.env
    chown root:www-data /etc/microduck-platform.env
    warn "已经建好 /etc/microduck-platform.env —— 把 HF_TOKEN 填进去再重启服务。"
fi

say "systemd"
install -m 644 "$REPO_DIR/deploy/systemd/$SERVICE" "/etc/systemd/system/$SERVICE"
systemctl daemon-reload
systemctl enable --now "$SERVICE"
systemctl restart "$SERVICE"

say "等它起来"
for _ in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:8790/healthz" >/dev/null 2>&1; then
        say "应用好了"
        break
    fi
    sleep 1
done

say "nginx"
if [ ! -f "$NGINX_SRC" ]; then
    warn "找不到 $NGINX_SRC —— 跳过 nginx。"
else
    if [ ! -f "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" ]; then
        say "还没有证书，先用 webroot 方式签一张"
        mkdir -p /var/www/html
        certbot certonly --webroot -w /var/www/html -d "$DOMAIN" --non-interactive --agree-tos \
            --email admin@20231114.xyz || warn "certbot 失败了 —— 手动处理。"
    fi
    install -m 644 "$NGINX_SRC" "$NGINX_SITE"
    nginx -t && systemctl reload nginx
fi

say "目录刷新"
sudo -u www-data "$APP_DIR/.venv/bin/python" -m app.cli refresh-catalog --force || \
    warn "目录没刷新成 —— 可能是 HF 限流或者没配 HF_TOKEN。站点会先显示缓存。"

say "完成"
printf '  https://%s/\n' "$DOMAIN"
