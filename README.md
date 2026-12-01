# MicroDuck 策略库

给 [MicroDuck](https://github.com/pollen-robotics/microduck) 小鸭换新动作的目录站：
一条强化学习训出来的策略，一行命令装到真机上。

装机的活是**真机自己做的**（`robotctl`）。这个站只做两件事：
把策略的清单摆出来，并且**按策略属于哪一类，给出正确的安装命令**。

---

## 它凭什么知道该怎么装

因为真机只有一条规则说了算：**manifest 里的 `command.encoding` 决定策略属于哪一类**。

| 类 | 是什么 | manifest 长什么样 | 装法 | 摩擦 |
|---|---|---|---|---|
| **A** | 一次性技巧 | `kind: episodic` + `duration_s` + `encoding: constant` | `sudo robotctl policy add <名字> <仓库>` | 无 |
| **B** | 步态 | `kind: perpetual` + `slot: walk` | `sudo robotctl policy load walk <仓库>` | 无 |
| **C** | 相位把戏 | `kind: episodic` + `encoding: phase` | 设周期 + `sudo robotctl policy load ground_pick <仓库>` | 要多配一步 |
| **S** | 官方槽位 | `kind: scripted` + `encoding: posture_flag` | `sudo robotctl policy load sitstand <仓库>` | 只能占官方槽 |

`policy add` **拒收** `phase` 和 `posture_flag` —— 真机得自己驱动这两种命令，
装成技能的话它会拿到一条它没被训过的指令，然后"看着对其实错"地乱动。
所以分类不是装饰，是**决定用户落在哪条安装路径上**。

C 类还有一条容易被忽略的硬约束：相位是**真机**生成的，周期取自机器人自己的配置
（`[policy] ground_pick_period`），**不是**策略的 manifest —— 真机的解码器解析了
`period_s` 然后把它丢掉。相位窗口恒为 `[0, 0.7)`，所以动作必须设计成在相位的 70% 处收尾站好。
细节见 `../PLAN.md` 第 1.3 节。

---

## 目录从哪来

不是手工维护的。站点从 Hugging Face 上带 `microduck` 标签的仓库里读，
每个仓库的 `manifest.json` 就是契约，其余的字段全部从它推出来。

- 列出仓库：`GET /api/models?author=<owner>&filter=tag:microduck`（**要 `HF_TOKEN`**，
  Hub 的 API 会按 IP 限流，匿名调用很容易吃 429）
- 取 manifest：`GET /<repo>/raw/main/manifest.json`（不需要 token）
- 预览视频：真机按路径约定找（`media/preview.mp4` → `preview.mp4` → 任意 `preview*` 视频
  → 任意视频 → gif），manifest 里从不引用它

清单缓存在 SQLite，默认 15 分钟刷一次。**Hub 挂了就用缓存，站点不会变空。**

站点自己写的那部分（中文说明、会不会走、会不会摔、许可）存在站点自己的 SQLite 里，
按仓库 id 挂上去，**可以缺** —— 缺了就显示 manifest 里的 description 和一句诚实的"待补充"，
不编。

---

## 跑起来

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 本地看看长什么样（写四条假的策略进去，每一类一条）
.venv/bin/python tools/seed_fixtures.py

.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8790
```

浏览器打开 http://127.0.0.1:8790/

---

## 管理

```bash
# 写某个策略的站点自有元数据
.venv/bin/python -m app.cli set-meta youttiao/microduck-cmu43-walk \
    --zh "从一段人类动捕重定向过来的走路，9.4 秒。" \
    --behaviour 走路 --walks 会 --falls "还说不准" --spins 不会 \
    --licence "CMU Graphics Lab mocap — free for all uses"

# 改训练任务板上的状态
.venv/bin/python -m app.cli task-status Mjlab-Expressive-Cmu43T01Walk-MicroDuck 训练中

# 重新拉一次目录
.venv/bin/python -m app.cli refresh-catalog --force

# 看看目录里有什么
.venv/bin/python -m app.cli list
```

---

## 页面

| 路径 | 是什么 |
|---|---|
| `/` | 目录。筛选条 + 卡片网格，每张卡带类别色标 |
| `/p/<名字>` | 策略详情。视频、**会不会走·会不会摔·会不会原地转**、按类分流的安装命令、触发、绑键、安全提示、溯源、许可 |
| `/tasks` | 训练任务板。四列状态，每行给一条在训练机上能直接复制的一行命令 |
| `/install` | 安装指引。一步一步来 —— 第一次装的人都会卡在第 0 步 |
| `/i.sh` | 一键安装脚本 |
| `/api/policy/<名字>` | 给 `i.sh` 用的 JSON：这条策略怎么装 |

关掉 JavaScript 目录、详情、任务板、安装指引都能用。JS 只负责筛选不整页刷新、
代码块一键复制、卡片视频悬停才播。

---

## 一键安装脚本

```bash
curl -fsSL https://microduck.20231114.xyz/i.sh | sh -s -- <策略名>
curl -fsSL https://microduck.20231114.xyz/i.sh | sh -s -- <策略名> --bind x
curl -fsSL https://microduck.20231114.xyz/i.sh | sh -s -- <策略名> --dry-run
```

纯 POSIX shell。它会：

1. 确认你确实在真机上（`robotctl policy list`）—— 不在就退出并说清楚
2. 查 `robotctl configure --list --json` 里的 `policy.allow_community` ——
   **没开就打印该改哪一行，不替你改文件**（`/var/lib/robot/robotd.toml` 的每次保存
   都要过真机自己的校验器，手改会绕过去）
3. C 类的话先核对 `ground_pick_period` 对不对，不对就停下来告诉你要设成多少
4. 按类别跑正确的 `policy add` / `policy load`
5. 可选绑键
6. 打印触发方式和安全提示

---

## 部署

目标机器只有 1 vCPU / 1 GB 内存：一个 uvicorn worker，SQLite，静态资源交给 nginx。

```bash
ssh dedirock18 'bash -s' < deploy/deploy.sh
```

部署脚本会拉代码、建 venv、装依赖、装 systemd unit、配 nginx、签证书（certbot webroot，
和 20231114.xyz 共用一套）、刷新一次目录。

Cloudflare 那边要建一条 `microduck` 的 A 记录指到源站，开橙云。

**记得配 `HF_TOKEN`**（放在 `/etc/microduck-platform.env`）—— 没有它，Hub 的 API 会按 IP
限流，目录一直拉不到。公开仓库本身不需要 token，但列出仓库需要。

---

## 依赖

`fastapi` `uvicorn` `jinja2` `httpx`，加它们的传递依赖，整份钉在 `requirements.txt` 里。
没有数据库服务器，没有前端构建步骤，没有 npm。

`Anton` 字体是自托管的（`app/static/fonts/`）—— Google Fonts 在国内拉不动，
而这个站的用户就在国内。

---

## 不是官方的

这是社区的站，不是 Pollen Robotics 官方的。鸭子图形是本站自己画的，
没有搬官方 Space 的素材。上游的 Apache-2.0 代码和 CC BY-NC-SA 的模型文件各归各位。
