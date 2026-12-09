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
| **C** | 相位把戏 | `kind: episodic` + `encoding: phase` | `sudo robotctl policy load ground_pick <仓库>` + 设周期 | 要多配一步 |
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

不是手工维护的，也不是靠标签认的。

**一个仓库是不是策略，看的是它有没有那两个文件**：`policy.onnx` 和 `manifest.json`。
两个都有，它就是一条策略 —— 不管它挂在 Hub 的 models 还是 spaces 下面，也不管它有没有打标签。
`manifest.json` 就是契约，其余的字段全部从它推出来。

**扫谁**：标签扫全站，加上我们自己名下的。

| 范围 | 怎么找 |
|---|---|
| 社区 | `GET /api/models?filter=microduck`（和 `microduck-policy`），spaces 同样 |
| 我们自己 | `GET /api/models?author=<HF_OWNER>`，spaces 同样 |

标签是**怎么找到**一个陌生人的仓库的手段，**不是**它是不是策略的判据 ——
判据永远是那两个文件。所以一个忘了打标签的仓库会漏掉，
一个打了标签但没有 `policy.onnx` 的仓库进不来。

| 标签 | 干什么用的 |
|---|---|
| `microduck` | 目录页可以"只看打了标签的" |
| `microduck-slot:<slot>` | 告诉站点这条步态属于哪个槽（`walk` / `stand` / …）。**只是提示** —— 类别还是从 manifest 推的，因为那才是真机读的东西 |

- 列出仓库：**要 `HF_TOKEN`**，Hub 的 API 会按 IP 限流，匿名调用很容易吃 429。
  Hub 用 cursor 分页，`Link` 头里带着下一页 —— 不跟着走就会静悄悄地少一半
- 取 manifest：`GET /<repo>/raw/main/manifest.json`（不需要 token）
- 读 README 的 front matter：里面的 `tags:` 会被解析出来，页面上的标签就来自它
- 预览视频：真机按路径约定找（`media/preview.mp4` → `preview.mp4` → 任意 `preview*` 视频
  → 任意视频 → gif），manifest 里从不引用它。文件列表列表的时候已经在手上了，
  所以这一步不发一个请求

**增量刷新**：列表接口会给每个仓库一个 commit `sha`。sha 没动过的仓库，
manifest 就用缓存里的 —— 一千多条策略的目录，一次刷新就是一个列表请求加上真正变了的
那几条。冷启动三十来秒，之后一秒以内。

清单缓存在 SQLite，默认 15 分钟刷一次。**Hub 挂了就用缓存，站点不会变空。**
（Hub 返回空列表的时候也不会清缓存 —— 只有列出了东西才谈得上"少了一条"。）

站点自己写的那部分（中文说明、会不会走、会不会摔、许可）存在站点自己的 SQLite 里，
按仓库 id 挂上去，**可以缺** —— 缺了就显示 manifest 里的 description 和一句诚实的"待补充"，
不编。

**名字会撞**：社区目录里有好几个仓库都叫 `microduck-walk`。所以每条策略有一个
全站唯一的 slug（`/p/<slug>`），撞了就带上发布者（`remifabre-flamingo-cycle`），
再撞就加数字。仓库 id 也能直接用：`/p/<owner>/<repo>`。

---

### 预览视频是站上代取的

目录里的预览视频在 Hub 上。以前模板直接让**访客的浏览器**去
`huggingface.co` 取 —— 那条请求根本不经过这台服务器，所以这边的任何东西
（边缘缓存、磁盘缓存、源站到 Hub 的快路）都帮不上忙。同一段 733 KB 的片子，
从源站取是 0.064 s，从国内访客的浏览器取是 62 s：**文件一样大，路不一样**。

所以站上自己代取：`/hf/<owner>/<repo>/resolve/main/<path>`。
服务器到 Hub 快，取回来落盘，访客走边缘拿 —— 慢的那段腿留在我们这边。

**它不是开放代理。** 一条策略只给一个文件（目录里记着的那段预览），
而且**只在目录里的仓库**才有；别的形状一律 404。取不下来的时候退回
302，让访客的浏览器自己试试 Hub。

磁盘上最多留 `HF_CACHE_MAX_BYTES`（默认 2G，整个目录的预览加起来约 1G）。

## 环境变量

全在 `app/config.py` 里，都有默认值。

| 变量 | 默认 | 干什么 |
|---|---|---|
| `HF_OWNER` | `youttiao` | 我们自己名下那些仓库，去哪儿找 |
| `HF_DISCOVER_TAGS` | `microduck,microduck-policy` | 全站扫哪几个标签。**置空就只扫自己名下** |
| `HF_DISCOVER_LIMIT` | `2000` | 一次刷新最多收多少条。冷启动时用来给 1 GB 的机器兜底 |
| `HF_FETCH_WORKERS` | `8` | 一次刷新并发抓几个 manifest |
| `HF_TOKEN` | 空 | 列出仓库需要。**没有它目录拉不到**（Hub 按 IP 限流） |
| `HF_TAG` | `microduck` | 目录页"只看打了标签的"那个筛选用的标签名 |
| `CATALOG_TTL_S` | `900` | 目录缓存多久刷一次 |
| `HF_CACHE_DIR` | `data/hub-cache` | 代取回来的预览视频存哪儿（要在 systemd 的 `ReadWritePaths` 里面） |
| `HF_CACHE_MAX_BYTES` | `2G` | 这个缓存最多占多少盘。超了先删最老的 |
| `HF_TIMEOUT_S` | `60` | 等 Hub 多久（秒）。我们到 Hub 的路是快的，慢是它的事 |
| `SIM_URL` | 空 | 模拟器的**公网**地址（浏览器要直接取视频）。**空着整个站就没有模拟器这一块** |
| `SIM_INTERNAL_URL` | 空 | 站点自己去问模拟器时用的地址（渲染报告）。填 `http://127.0.0.1:8791` 可以省掉从公网绕一圈 |
| `SIM_ID_TEMPLATE` | `{name}` | 怎么把策略名变成模拟器里的 id |
| `SIM_META_TIMEOUT_S` | `5` | 页面问模拟器要报告时等多久（秒）。它在渲染路径上，所以要短 |
| `OWNER_TOKEN` | 空 | 车主口令。**空着 `/owner/*` 整个不存在**（404），不会留半开的门 |
| `AGENT_POLL_HOLD_S` | `25` | 一次 poll 最多挂多久 |
| `AGENT_COMMAND_TTL_S` | `60` | 一条命令多久过期 |
| `AGENT_HEARTBEAT_TIMEOUT_S` | `120` | 多久没有心跳就算离线 |
| `SITE_ORIGIN` | `https://microduck.20231114.xyz` | 印在安装指令里的站点地址 |
| `TASKS_FILE` | 自动找 | 训练任务表（`TASKS.json`）的位置 |

HF token 只从环境读，**永远不进仓库**。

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

# 把现在这一轮抄进存档（训练箱下一轮推送就会把状态文件盖掉）
.venv/bin/python -m app.cli training-archive

# 已经跑完、但下一轮已经把状态文件盖掉的那一轮，在 Hub 的历史里
.venv/bin/python -m app.cli training-archive --revision <commit>

# 看存档里有哪些轮
.venv/bin/python -m app.cli training-history
```

---

## 页面

| 路径 | 是什么 |
|---|---|
| `/` | 目录。筛选条 + 卡片网格，每张卡带类别色标。每页 48 张 |
| `/p/<slug>` | 策略详情。视频、**会不会走·会不会摔·会不会原地转**、按类分流的安装命令、触发、绑键、安全提示、溯源、许可 |
| `/p/<owner>/<repo>` | 同一个页面，用仓库 id 寻址 |
| `/prompts/install.md` | **给鸭子主人的 prompt**，markdown。首页有一键复制 |
| `/prompts/train.md` | **给训练的人的 prompt**，markdown。首页有一键复制 |
| `/tasks` | 训练任务板。四列状态，每行给一条在训练机上能直接复制的一行命令 |
| `/training` | 正在训的策略：短片、数字、曲线。训完的那一轮挪到下面的「最近训完的」 |
| `/install` | 安装指引。一步一步来 —— 第一次装的人都会卡在第 0 步 |
| `/i.sh` | 一键安装脚本 |
| `/llms.txt` | 给 agent 的一张地图：这个站是什么，哪些地址有用 |
| `/robots.txt` | 抓取规则 |
| `/api/prompts` | 两段 prompt 的 JSON |
| `/api/catalogue` | 整个目录的 JSON。每条带它自己的页面地址和安装计划地址；`?limit=&offset=` 翻页 |
| `/api/policy/<名字>` | 给 `i.sh` 用的 JSON：这条策略怎么装 |
| `/api/policy/<名字>/install.json` | **给 agent 用的** JSON。命令是 argv 数组，每一步带前置条件、成功标志、失败长什么样，安全提示在计划里面而不是在说明文字里 |
| `/api/policy/<owner>/<repo>` | 同上，用仓库 id 寻址 |
| `/api/agent/v1/*` | **鸭子端 agent 的那半边**：register / poll / result / heartbeat |
| `/owner/ducks` | 车主页：你的鸭子、在线状态、健康、装了什么、收到过什么命令 |

关掉 JavaScript 目录、详情、任务板、安装指引都能用。JS 只负责筛选不整页刷新、
代码块一键复制、卡片视频悬停才播。

### 那个 JSON 长什么样

`/api/policy/<名字>/install.json` 是给人看的那一版的机器版。人读的是一段带注释的
可复制块，agent 读的是这个：

```json
{
  "policy": { "name": "...", "repo": "owner/microduck-...", "install_class": "C",
              "slot": "ground_pick", "period_s": 13.457143, "period_text": "13.457143" },
  "steps": [ { "n": 1, "title": "装进 ground_pick 槽",
               "cmd": ["sudo", "robotctl", "policy", "load", "ground_pick", "owner/microduck-..."],
               "needs": ["policy.allow_community = true"],
               "check": "...", "on_fail": "..." },
             { "n": 2, "title": "设相位周期", "cmd": ["sudo", "robotctl", "configure"],
               "needs": ["policy.ground_pick_period = 13.457143"],
               "check": "...", "on_fail": "...", "manual": [...] } ],
  "verify": [ { "cmd": [...], "expect": "policy.ground_pick_period",
                "expect_value": "13.457143" } ],
  "warnings": [...], "safety": "...", "block": "..."
}
```

`period_s` 是浮点数，`period_text` 是**原样的那串数字**。给机器人配置写周期要用
`period_text`，不要从 `period_s` 重新算 —— 算了就会四舍五入（`13.457143` → `13.4571`），
而这个数在真机上**完全没有校验**：偏了就是策略跑在错的相位速度上。

---

## 训练面板，和它留下来的东西

`/training` 放的是**还没上架**的策略：训练箱把最新的检查点写进 Hub 上的
`microduck-training-preview` 仓库，站点读那个 `status.json`，把短片代取回来。

两件事决定这个面板此刻是什么样子：

**训练箱还在不在写。** 训练箱每半小时写一次。状态文件几个小时没动，就是训练箱
关了或者睡着了 —— 那就没有正在训的策略，面板会直说，而不是拿一份旧文件
装成还在跑。

**这一轮跑完了没有。** 状态文件里的轮数是从 0 数起的：4500 轮的训练最后一个
检查点叫 4499。所以 `iteration + 1 >= total_iters` 就是跑完了。

跑完的一轮不会消失，但也不会留在「正在训」里。训练箱一次只跑一个策略，下一轮
会把状态文件盖掉、短片也会从 Hub 上删掉 —— 所以训完的一轮当场抄一份：数字和
曲线进站点自己的 SQLite，短片进 `data/training-clips/`。面板下面「最近训完的」
那一段就是这份存档。

已经跑完、但下一轮已经把状态文件盖掉的那一轮，在 Hub 的仓库历史里：

```bash
.venv/bin/python -m app.cli training-archive --revision <commit>
```

---

## 鸭子端 agent

agent 装在**鸭子身上**，只拨号出去（HTTPS long-poll），不监听任何端口。
**站点只持一个 token，拿不到任何机器凭证。**

协议在 `microduck-agent/docs/protocol.md`（鸭子端那个仓库里），站上这一半在 `app/agent.py`。

| 端点 | 干什么 |
|---|---|
| `POST /api/agent/v1/register` | 第一次调用：证明 token 管用，报上自己是谁 |
| `POST /api/agent/v1/poll` | long-poll：要活干。没活就把请求挂住最多 25 秒 |
| `POST /api/agent/v1/result` | 回报结果。带一个可选的 `note`（跑完之后发生的、不改变状态的事，比如 reload 失败） |
| `POST /api/agent/v1/heartbeat` | 心跳。**鸭子是不是在线看这个，不看 poll 成没成功** |

几条硬规矩：

- **token 每台鸭子一个**，站点只存哈希，明文只在生成的那一刻显示一次。
  吊销了 token，agent 收到 `410`，就永久停下来了。
- **命令是一次性的**：带一个永不复用的 nonce 和过期时间。agent 自己也记着最近 256 个
  nonce，重放直接拒 —— 站上的是前一道，agent 的是后一道。
- **站点不会 arm 鸭子。** arm 是鸭子本地的窗口，主人自己开的。站点能看见它有没有 arm，
  但开不了、也延不了，**而且没有这个 op**。
- **只装自己目录里的策略。** 站点不是「往别人鸭子上装任意仓库」的通道。
- **没有连续移动。** 协议里根本没有 `robot.move` 这个 op。

车上要做的三件事（`policy.install` 的分类、nonce、限流）都在 `app/agent.py` 里。

车主页在 `/owner/ducks`，口令是服务器上的 `OWNER_TOKEN`。**没配这个变量的话，
车主页根本不存在**（404），不会留一个半开的门。

```bash
# 给一台鸭子发 token（只显示一次）
.venv/bin/python -m app.cli add-robot --name Woody

# 看鸭子
.venv/bin/python -m app.cli robots

# 给它排一条命令
.venv/bin/python -m app.cli queue duck-01 policy.install \
    --arg name=cmu43-walk --arg repo=youttiao/microduck-cmu43-walk \
    --arg class=c --arg period_s=13.457143

# 看它收到过什么
.venv/bin/python -m app.cli history duck-01

# 吊销
.venv/bin/python -m app.cli revoke-robot duck-01
```

端到端的协议测试（对着一个跑着的服务器）：

```bash
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8790 &
.venv/bin/python tools/test_agent_flow.py
```

---

## 一键安装脚本

```bash
curl -fsSL https://microduck.20231114.xyz/i.sh | sh -s -- <策略名>
curl -fsSL https://microduck.20231114.xyz/i.sh | sh -s -- <策略名> --bind x
curl -fsSL https://microduck.20231114.xyz/i.sh | sh -s -- <策略名> --dry-run
```

纯 POSIX shell。它会：

1. 确认你确实在真机上（`robotctl policy list`）—— 不在就退出并说清楚
2. 查 `robotctl configure --list --json` 里的 `policy.allow_community`
3. 需要改配置的话，**自己写用户层 `/var/lib/robot/robotd.toml`**：
   临时文件 + `rename` 原子替换，只动 `[policy]` 段，别的段一个字节都不碰
4. 写完用 `/run/robotd.sock` 上的 JSON-RPC 触发一次 `robot.reloadPolicies`
   —— **不是 `systemctl restart robotd`**，那个会断电机控制
5. 读回来核对；对不上就停下来
6. `robotctl health` 报 degraded 就停（配置层被整层丢掉了）
7. 按类别跑正确的 `policy add` / `policy load`
8. 可选绑键
9. 打印触发方式和安全提示

**写不了的时候，它不会假装写成了。** `robotctl configure` 是个 TUI，没有 `--set`，
非交互地跑它会直接报错退出 —— 所以脚本自己写。万一还是不行（比如用户层是只读的，
或者 python3 不在），脚本会把**手动步骤**原样打出来，然后以非零码退出，**不会**接着去
`policy load`。半个装好的策略比没装更糟。

周期那个数**只从 manifest 的 `command.period_s` 来**，脚本不猜也不改。

> `/var/lib/robot/robotd.toml` 是一个**层**：里面任何一项写错，**整个层都会被丢掉**，
> 机器人悄悄退回 `/etc/robot/robotd.toml`，健康状态变成 degraded。
> `/etc/robot/robotd.toml` 是底层 —— 那里写错值是**致命的**。脚本只碰前者。

---

## 模拟器

模拟器是**另一个服务**（`microduck-sim`），这个站只跟它说两句话：给我一张渲染好的图，
和一份这次模拟的元数据。**耦合全在 `app/sim.py` 一个文件里**，站上的其它地方不知道
模拟器存在。

`SIM_URL` 没配的话，整个站就没有模拟器这一块 —— 不是坏了，是根本没有。

- **上传的预览视频是权威的。** 仓库里 `media/preview.mp4` 优先，没有才用模拟器那份。
- **有没有可播的片段，站点先问模拟器**（`/meta` 里的 `preview_available` /
  `preview_source`），再决定要不要挂播放器。那台服务器**不现场渲染**，没有已发布片段的
  策略去取 `/render` 会拿到 **503** —— 浏览器里就是一个坏掉的播放器，一片黑，什么都不说。
  所以没有片段的时候，页面上写一句实话，而不是留一个黑框。
- **元数据（倒没倒、实时倍率、最后躯干高度）照实说。** 实时倍率只说明物理跑得比真实时间快，
  **跟动作好不好没有关系** —— 页面上就是这么写的。模拟里翻了就写"这条策略目前站不住"，
  不粉饰。
- **「摔了」其实是躯干朝向，不是高度。** 官方 sitstand 坐下时躯干只有 0.06 m（站姿 0.115 m），
  一只坐得笔直的鸭子不该被判成摔了。所以页面上写的是「**躯干倒了**」—— 翻了才算倒。
- **预览被时间上限截断了，页面会明写。** `truncated: true` 是那台机器慢，不是策略的问题；
  而且**被截断的预览上"没倒"什么都证明不了** —— 鸭子可能根本没走到会倒的那一步。
  页面上这两句都在。
- **慢动作片段（`/slow/<id>.mp4`）是给访客看的那个。** 它是**已发布的预览重新编码成
  8 fps** —— 三分之一速度，看得清脚怎么落。**不渲染任何东西**，所以访客开着不烧 CPU、
  每次看到的一样（实时流是边渲边发，每次渲出来的帧都不一样）。模拟器没有这个端点、
  或者这条策略没有已发布片段的时候，**链接就不出现** —— 一个坏链接比没有链接更糟。
  后台线程去探一次这个端点在不在，探的结果缓存着。
- **实时流：模拟器拒了就干脆不显示那个入口。** 链接是给浏览器直接取的，模拟器答 503 的
  时候，一个坏链接比没有链接更糟。模拟器肯服务的时候，**速度是站点自己量的**：
  后台线程数一段窗口里真到了几帧，页面上写"大约每秒 0.15 帧"。在只有一个核、软件渲染的
  服务器上它是**慢动作**，所以链接上写的是「实时模拟」加上那个帧率 —— 名字是它是什么，
  数字是它有多慢。
- **渲染器版本对得上不对，页面会说。** manifest 里的 `eval.render` 是发布那一刻的
  **快照**，渲染器后来修好了它也不会自己更新。模拟器的 `/healthz` 报它现在这版的
  `renderer_version`，站点拿两个比：
  - 一样 → 这份快照是现在这版渲染器出的，不多嘴；
  - 不一样 → 页面上写「这份预览是旧版渲染器出的」；
  - **报告里没有这个键 →「未知」**，不是「新鲜」。
  - 版本号**整串比，不按 `@` 切开**。`renderer_commit` 是构建指纹，只用来回答
    「这份是哪份代码出的」，**永远不当版本用**。
- 站点问模拟器要报告走 `SIM_INTERNAL_URL`（可以不配，不配就用 `SIM_URL`）——
  填 `http://127.0.0.1:8791` 就省得从公网绕一圈 Cloudflare 再回来。这个调用在页面的
  渲染路径上，所以有**短超时**（`SIM_META_TIMEOUT_S`，默认 5 秒）和**一分钟的缓存**：
  卡住的模拟器不能把页面吊在那儿。
- 渲染出来的东西里带着 MicroDuck 的 3D 模型文件，那个是 **CC BY-NC-SA 4.0（非商用）**，
  所以模拟预览也受它约束。页脚把这件事说清楚了。

---

## 部署

目标机器只有 1 vCPU / 1 GB 内存：一个 uvicorn worker，SQLite，静态资源交给 nginx。

```bash
./deploy/deploy.sh
```

推 `main` 也会自动部署 —— `.github/workflows/deploy.yml` 跑的就是同一个脚本。

部署脚本分两半：

| 脚本 | 跑在哪 | 干什么 |
|---|---|---|
| `deploy/deploy.sh` | 你的机器 / CI | 把代码用 tar-over-ssh 推到 `/opt/microduck-platform/repo`，再叫服务器侧装 |
| `deploy/setup.sh` | 服务器 | 建 venv、装依赖、换应用文件、装 systemd unit、换 nginx 配置、刷新目录 |

代码**不走 `git clone`**：那台机器上没装 git，仓库又是私有的，
让服务器自己去拉就得给它 GitHub 凭据。推过去更省事。

nginx 的站点配置以 `deploy/nginx/microduck.20231114.xyz.conf` 为准 ——
**别在服务器上直接改站点配置**，下次部署会把它覆盖掉。

Cloudflare 那边要建一条 `microduck` 的 A 记录指到源站，开橙云。

**记得配 `HF_TOKEN`**（放在 `/etc/microduck-platform.env`）—— 没有它，Hub 的 API 会按 IP
限流，目录一直拉不到。公开仓库本身不需要 token，但列出仓库需要。
仓库里配了同名 secret 的话，CI 每次部署会把它同步到服务器上（只改这一行，别的设置不动）。

训练任务板的 `TASKS.json` 跟代码一起进仓库（部署时装到应用旁边）。
它是在 `microduck_rl` 那边生成的 —— 重新生成之后拷回来再提交：

```bash
cp ../TASKS.json TASKS.json
```

---

## 依赖

`fastapi` `uvicorn` `jinja2` `httpx` `python-multipart`，加它们的传递依赖，
整份钉在 `requirements.txt` 里。没有数据库服务器，没有前端构建步骤，没有 npm。

`Anton` 字体是自托管的（`app/static/fonts/`）—— Google Fonts 在国内拉不动，
而这个站的用户就在国内。

---

## 不是官方的

这是社区的站，不是 Pollen Robotics 官方的。鸭子图形是本站自己画的，
没有搬官方 Space 的素材。

**许可不是一个东西，是好几个：**

- 上游的**代码**（训练栈 `microduck_rl`、真机运行时 `microduck`）是 **Apache-2.0**。
- MicroDuck 的 **3D 模型文件**（`src/mjlab_microduck/robot/microduck/assets/*.stl`）是
  **CC BY-NC-SA 4.0** —— **非商用**，相同方式共享。模拟器渲染的画面里就带着它，
  所以站上的模拟预览同样受它约束。
- **每条策略自己的许可不一样**，逐条标在策略页上：CMU 动捕是 free for all uses，
  自研动作可以商用；AMASS / LAFAN1 派生的不能上架。
- 本站自己的代码另算。
