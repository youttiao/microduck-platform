"""The prompts the site hands out.

They are meant to be pasted into an agent (Claude Code, or anything else that
can run shell commands). They are written as instructions *to the agent*, not
as prose for a human reader — the human's job is to paste and step back.

The site keeps the canonical copy here and serves it three ways:

  · ``/prompts/install.md`` — for the person who owns a duck
  · ``/prompts/train.md``   — for the person who trains policies
  · ``/prompts/dev.md``     — for a colleague helping us build the site
  · the homepage cards     — the same text, with a one-click copy button

``{{SITE}}`` is replaced with the site's own origin at render time,
``{{TASK_COUNT}}`` with the number of tasks actually on the board, and
``{{POLICY_COUNT}}`` with the number of policies in the catalogue -- numbers
that move every time a task is added or a policy is published, so they must
not be written into the text. It is a plain string replacement rather than
``str.format`` because the prompts are full of JSON braces.
"""

from __future__ import annotations

from . import catalog, tasks
from .config import SITE_ORIGIN

# The repository the site lives in. The development prompt has to name it:
# that is how a colleague's agent finds the code, and how the two of them
# start working in the same place instead of in two copies.
REPO_URL = "https://github.com/youttiao/microduck-platform"

# --------------------------------------------------------------------------- install


INSTALL_PROMPT = """\
# 给 MicroDuck 装一条策略

我有一台 MicroDuck 小鸭（25 cm、14 个关节电机、50 Hz 控制）。
我要给它装一条别人训好的策略。**鸭子现在放在支架上。**

下面这段是给你的说明书。照着做，别自作主张。

## 1. 先取计划，不要自己拼命令

这个站是策略目录：{{SITE}}

它给你两个机器可读的接口，**先读 JSON 再动手**：

```
GET {{SITE}}/api/policy/install.json?policy=<名字>   # 这一条具体怎么装
GET {{SITE}}/api/catalogue?q=<关键词>&limit=<条数>   # 不知道名字时，才去目录里找
```

**知道要装哪一条，就直接取那一条的计划** —— 不用先拉目录。
不知道名字才用目录接口，而且**要筛**：`q=` 搜名字、slug、说明和训练任务，
`limit=` 给条数。目录现在有 {{POLICY_COUNT}} 条策略，一次全拉是整份目录的 JSON，
够把你自己的上下文吃光。`limit=0`（或不传）表示不限 —— 别这么用。

**策略名放在查询参数里（`policy=`），不要拼进路径。** 目录里的策略名有带空格和括号的
（"Amour Impossible"、"Kick (right foot)"），这种名字不是合法的路径段，
拼进 URL 会被 curl 直接拒绝：

```
curl: (3) URL rejected: Malformed input to a URL function
```

请求根本没离开机器。查询参数由客户端自己编码（`requests(params=...)`、`fetch`、
curl 的 `--get --data-urlencode`），你不用管转义。
拿到 slug 之后也可以用路径形式 `/api/policy/<slug>/install.json` —— slug 是全站唯一的。

`install.json` 是写给机器读的。**字段分两层**：`steps`、`same_name`、`safety`、
`manifest_problems`、`class_mismatch`、`verify`、`warnings` 在顶层；
`period_text`、`servos`、`variants`、`class` 在 `policy` 对象里 ——
也就是 `install.json["policy"]["period_text"]`。

| 字段 | 是什么 |
|---|---|
| `steps[]` | 顺序执行的步骤。`cmd` 是 **argv 数组**（`["sudo","robotctl",...]`），按数组执行，别拼成字符串再 `sh -c` |
| `steps[].needs` | 执行前必须成立的前置条件（比如 `policy.allow_community = true`） |
| `steps[].check` | 怎么算成功 |
| `steps[].on_fail` | 失败会长什么样 —— 先读它，别等失败了再猜 |
| `period_text` | 原地循环类策略要写进机器人配置的那个周期。**原样抄，一个字符都别改** |
| `servos` | 这条策略是**按哪种关节电机训的**（`xl330` 或 `hd1910`）。见下一节 |
| `variants` | 同一个动作、另一种电机的版本。非空就说明鸭子上的电机决定了装哪一条 |
| `same_name` | 跟这条策略**同名**的别人家的策略（目录里名字不唯一时才有）。**非空就先问用户要哪一条**，别自己挑 |
| `manifest_problems` | 真机读这份 manifest 会出什么问题。**非空就别装** —— 下一段说 |
| `class_mismatch` | manifest 自己前后不一致时是 true —— 这时候听 `class`，并且跟用户说一声 |
| `warnings` | 这条策略特有的坑（写错哪个键会怎样）。读它 |
| `verify` | 装完怎么验。每条有 `cmd`、`expect`、`expect_value` —— **第 5 节说** |
| `safety` | 安全提示，读它 |
| `class` | A / B / C / S，**站点判定的安装类别**，下一节。**别自己从 manifest 推** |

顶层的 `manifest_problems` 非空，说明这份 manifest 真机读不出来 —— 真机会把
**整个 manifest 读成空的**：策略照跑，但每个字段都悄悄没了，你会以为是策略的问题。
**这时候先别装**，把那几个问题跟用户说清楚。

顶层的 `class_mismatch` 是 true，说明 manifest 自己前后不一致 —— 这时候听
`class`，并且跟用户说一声。

## 2. 先弄清楚鸭子用的是哪种关节电机

同一只鸭子可以装两套关节电机：出厂的 **XL330**，或者换成 **飞特 Feetech HD-1910 M6**。
鸭子的身体（几何、质量、61 维观测、14 维动作、50 Hz）两套完全一样，
**但电机不一样** —— 固件刚度、电压下限、整套电机参数都不同。

所以**策略是按其中一种电机训的**。给另一种电机装上去，
命令不会报错，策略也不会被拒 —— 它只是跑出另一个样子。
装之前先对一下：

1. 读 `install.json` 的 `servos` 字段；
2. 跟鸭子上实际装的电机比一比；
3. 不一样的话，`variants` 里就是给鸭子那套电机训的那一条 —— 装**那一条**。

目录页也可以按电机筛：`/?servo=xl330`、`/?servo=hd1910`。
目录 JSON（`/api/catalogue`）里每条都有 `servos` 和 `variants`。

## 3. 类别是 manifest 说了算，不是你觉得像哪类就哪类

`manifest.json` 里的 `command.encoding` 和 `kind` 决定装法：

| 类 | 策略清单长什么样 | 装法 |
|---|---|---|
| **A** 一次性的动作 | `kind: episodic` + `duration_s` + `encoding: constant` | `sudo robotctl policy add <名字> <仓库>`，再 `robotctl robot do <名字>` |
| **B** 走路的动作 | `kind: perpetual`（带 `slot`，或仓库有 `microduck-slot:` 标签） | `sudo robotctl policy load <槽位> <仓库>` |
| **C** 原地循环的动作 | `kind: episodic` + `encoding: phase` | 先 `sudo robotctl policy load ground_pick <仓库>`，再设 `ground_pick_period` |
| **S** 坐下和站起 | `kind: scripted` + `encoding: posture_flag` | `sudo robotctl policy load sitstand <仓库>` |

**`policy add` 会拒收 phase 和 posture_flag** —— 那两类是机器人自己驱动相位/姿态标志的，
硬塞成一次性动作，它拿到的是一条没训过的指令序列。

## 4. 四条硬规则（比装上更重要）

1. **周期只认 manifest 里那个数。**
   C 类策略要设 `ground_pick_period`，用 `install.json` 的 `period_text`，原样写。
   真机对这个键**没有任何校验**：
   - `0` → 相位第一格就停，鸭子抽一下不动
   - 负数 → 动作永远不结束，鸭子锁在那个姿势里起不来
   - 偏大 → 策略收到没见过的相位样本，踉跄甚至摔倒

   不要自己算，不要四舍五入，不要"看着差不多"。

   **顺序：先 `policy load`，再设周期。** `policy load` 写完槽就换策略，
   它不重读配置 —— 先设周期的话，下载那几分钟里机器人自己的地面动作就按新周期跑，
   装失败的话那个周期还留在配置里。装完设周期时的那一次重读，会把槽和周期一起带起来。

2. **只改 `/var/lib/robot/robotd.toml`，绝不碰 `/etc/robot/robotd.toml`。**
   前者是**用户层**（写在基础层上面，键对键覆盖）；后者是**基础层**。
   用户层里任何一个键写坏了，**整层会被丢掉** —— 机器人静默退回基础层并报告 degraded。
   基础层里任何一个值写坏了，robotd 直接起不来。

3. **改完配置不要 `systemctl restart robotd`** —— 那会断电机控制，鸭子当场瘫下。
   用 `/run/robotd.sock` 上的 `robot.reloadPolicies` 让它重读配置，电机不断电。

4. **`allow_community` 没开就装不了。**
   真机默认只认 `pollen-robotics` 名下的仓库，别人的策略会拒收。
   查：`robotctl configure --list --json`，找 `policy.allow_community`，要 `true`。
   这个键也在用户层里。

## 5. 装完要验

**以安装计划里的 `verify` 为准** —— 那是这一条策略该验的东西。每条一个
`cmd`、一个 `expect`、一个 `expect_value`：

```
{"cmd": [...], "expect": "policy.ground_pick_period", "expect_value": "<period_text>"}
{"cmd": ["robotctl", "health"], "expect": "not degraded"}
```

相位类（C）那条的 `expect_value` 就是 `period_text` —— **要核对机器人上那个键
的字面量跟它一模一样**。真机对周期没有任何校验，差一位就是策略跑在错误的相位
速率上；`expect_value` 是 `null` 表示这条策略不设这个键。

下面这两条是最少要自己跑的：

```
robotctl policy list      # 动作表 / 槽位表里有它
robotctl health           # 不是 degraded
```

都过了才算装好。装完**不要**顺手触发一次动作 —— 让用户自己按手柄，
或者由用户明确说"跑一下"再跑。

## 6. 出错了怎么办

- **装失败不会顶掉原来在跑的那个。** 加载失败时旧策略还在。
  把错误原文报给用户，别自己重试到成功为止。
- `robotctl configure` 是**终端界面**，没有 TTY 会直接拒绝运行，也没有 `--set`。
  改不了就把手动步骤原样交给用户，**别假装改成了**。
- 真机只认 61 维观测 / 14 维动作的策略。形状不对它会直接拒收，不是装上再报错。
- 陌生人发布的东西没有任何人验证过。**第一次装务必放在支架上。**
  真正保护它的是关节限位、摔倒反射和形状检查，不是这段说明书。

## 7. 报告

做完跟我说清楚：装的哪一条（仓库名）、哪一类、周期设成了多少、
`robotctl policy list` 和 `robotctl health` 的结果、还剩什么没做。
没做成的事直接说没做成。
"""


# --------------------------------------------------------------------------- train


TRAIN_PROMPT = """\
# 帮 MicroDuck 训一条新策略

我要给 MicroDuck 小鸭训一条新策略，训完发布出去，别人装上就能用。
训练机是 Windows + NVIDIA GPU。

下面这段是给你的说明书。

## 0. 先对齐事实

- 上游训练栈：`pollen-robotics/microduck_rl`（Apache-2.0）
- 我们的 fork：`youttiao/microduck_rl`，分支 `develop` —— 多了 Windows 的 CUDA 路由、
  表达性/踏步环境、人体动作重定向工具链、CMU 动作库（22 个 CSV）
- **契约：观测固定 61 维（48 本体感知 + 13 指令），动作固定 14 维，控制 50 Hz。
  这套布局不能改。** 所有策略共享它，所以真机上走路 / 站立 / 把戏之间才能热切换。
- 任务板：{{SITE}}/tasks 上有 {{TASK_COUNT}} 个任务，每个都带一条能直接跑的命令。
  机器可读：`GET {{SITE}}/api/tasks`

## 1. 装环境

```
git clone https://github.com/youttiao/microduck_rl.git
cd microduck_rl
uv sync
uv run list-envs
```

**上游在 Windows 上是坏的**：PyPI 的 Windows torch wheel 是 CPU 版，
`uv sync` 装上之后训练第一步就崩（`IndexError`，`mjlab/utils/gpu.py:70`）。
我们的 fork 已经修好了 —— `pyproject.toml` 里给 win32 加了 cu128 索引路由。
**不要自己改 `pyproject.toml` 的 torch 路由**：删掉那条重定向，修复会静默失效，
而报错会变回那个 IndexError，看起来像"修好了其实没修"。

不需要装系统级 CUDA Toolkit：Warp 的 Windows wheel 自带 CUDA 12.9，
PyTorch cu128 wheel 自带 12.8，驱动覆盖得到。

## 2. 挑任务，然后**先冒烟**

从任务板挑一个（`GET {{SITE}}/api/tasks` 会给出任务 id、类别和现成的命令）。
一次只训一个。

```
.\\train.ps1 smoke <TASK_ID>
```

64 个环境、5 轮迭代，几十秒就跑完。
**约 95% 的配置错误在这一步就露出来了。别跳过这一步。**

## 3. 正式训

```
.\\train.ps1 train <TASK_ID> 4096 1000
```

一次性的动作约 1000 轮 @ 4096 环境；走路的动作和重度课程学习的任务要 4000–6000 轮。
产物在 `logs\\rsl_rl\\` 下面。

**盯日志的时候盯住这一条：每一轮的 `Episode_Reward/<惩罚项>` 必须都 ≤ 0。**
搞反了符号，策略会去刷分 —— 训得越久越废。
总 reward 涨了不算数，**主任务项本身在涨**才算数。

## 4. 导出 ONNX

归一化器**必须烤进图里**（`scripts/export.py` 做这件事）。
在仿真里 play 的时候归一化照样生效，所以这个 bug 在仿真里**看不出来** ——
只有真机会拒收。

```
uv run scripts/export.py <TASK_ID> --checkpoint-file <run 目录>/model_<N>.pt
```

## 5. 发布成一个仓库

```
uv run publish --from-run-dir logs\\rsl_rl\\<exp>\\<run> \\
  --repo <你的账号>/microduck-<名字> \\
  --kind episodic --duration-s 4.0
```

`publish` 会做 61 → 14 的形状检查和一次冒烟跑，然后写出 `policy.onnx`、
schema 2 的 `manifest.json` 和 README。**已有的 `policy.onnx` 不会被覆盖**，
要覆盖得显式加 `--force`。

参数按类别选：

| 类 | 参数 |
|---|---|
| A 一次性的动作 | `--kind episodic --duration-s <秒>` |
| B 走路的动作 | `--kind perpetual --slot walk` |
| C 原地循环的动作 | `--kind episodic --encoding phase --period-s <秒>` |

**原地循环的这几类有个坑**：真机给的进度窗口恒为 `[0, 0.7)`，动作必须在进度的 70% 处收尾站好。
参考采样是按 `phi * motion.period / dt` 来的，所以动作时长 T 要在 `phi = T / period`
处结束，于是 **`period = T / 0.7`**，manifest 的 `duration_s = T`。
`scripts/phase_recipe.py` 会把这套算给你 —— **用它算，别手算**。

## 6. 让它出现在策略站上

仓库里必须有：`policy.onnx`、`manifest.json`、`README.md`、`media/preview.mp4`。

站上现在**按标签扫描全站**：给仓库打上 `microduck` 标签
（Hub 标签或 README front matter 都行），它就会进目录。
槽位策略再加一个 `microduck-slot:<槽位>`。
标签是发现的线索，**准入条件是那两个文件齐全**。

manifest 要满足：

- `obs_len: 61`、`action_len: 14`、`model_api: 1`
- `robot.model: microduck`
- `command.idle` 正好三个数。**不是的话真机会把整个 manifest 读成空的**
  —— 策略照跑，但每个字段都悄悄没了，你会以为是策略的问题
- `command.encoding` 只认 `constant` / `phase` / `posture_flag`
- `entry_pose` 只认 `standing` / `seated`

`media/preview.mp4` 要用**真机自己的规则**渲染出来（相位类要按读者会设的周期驱动、
在 70% 处交还控制权）。训练时的 replay 展示的是真机不会做的事。

发布之前**先让真机读一遍 manifest**：读出来是空的，站点这边会显示成"有问题"，
而不是默默上架一条装不上的策略。

## 7. 许可，别搞错

- 上游代码（训练栈、真机运行时）：Apache-2.0。
- MicroDuck 的 3D 模型文件：**CC BY-NC-SA 4.0，非商用**。渲染的画面里就带着它。
- 每条策略自己的许可另算，写进 manifest 的 `eval.license` 或 README。
- **CMU 动捕是 free for all uses；AMASS / LAFAN1 派生的不能上架。**

## 8. 报告

训完或发完跟我说：训了哪个任务、多少轮、发布到哪个仓库、
manifest 的类别和周期是多少、预览视频有没有。

如果哪一步没跑通，或者结果不理想，直接说。
**不要把没训成说成训成了。**
"""


# --------------------------------------------------------------------------- dev


DEV_PROMPT = """\
# 帮我们把这个站做得更好

我要拉几个同事一起开发 MicroDuck 策略库：{SITE}

**代码在 GitHub 上：`{REPO}`**
（私有仓库，只有仓库主人能进。同事要先被加成 collaborator 才 clone 得动、
才推得了分支 —— 主人加人的地方：仓库的 Settings → Collaborators。
没权限的话，先跟主人说，别自己想办法绕过去。）

下面这段是给你的说明书。假设你已经在这个仓库的检出目录里，
手上有能改文件、能跑命令的终端。

## 0. 这是个什么站

给 MicroDuck 小鸭（25 cm 双足开源机器人）用的**策略目录**。
每条策略是 MuJoCo 里用 PPO 训出来的 ONNX，装在真机上用 `robotctl` 一行命令装完。

目录里现在有一千多条策略、一百多个发布者 —— 它是**从 Hugging Face 按标签扫出来的**，
不是手工维护的。所以这个站的活儿主要是：怎么把这么一堆东西**让人看得懂、
让 agent 抓得到**。网站本身是 FastAPI + Jinja2 + SQLite，没有前端构建步骤。

## 1. 先摸清楚地形

| 地方 | 是什么 |
|---|---|
| `app/main.py` | 所有路由。每个页面都有一个 JSON 双胞胎（`/api/*`） |
| `app/templates/` | Jinja2 模板。`base.html` 是骨架和页脚，`policy.html` 是策略页（最大的一页） |
| `app/static/style.css` | 全部样式。**手写的，没有构建步骤，没有 npm** |
| `app/static/app.js` | 筛选、复制按钮、视频滚到屏内才播。两百来行 |
| `app/static/replay-viewer.js` | 三维回放：把录制下来的位姿摆回机器人身上，能转、能拉、能拖时间轴 |
| `app/static/replay/` | 三维回放的数据（位姿、网格、索引） |
| `app/static/vendor/` | 第三方库（three.js）。别再引一份 |
| `app/static/i.sh` | 一行安装脚本，站上的 `/i.sh` 就是它 |
| `app/catalog.py` | 从 Hugging Face 发现策略、缓存、增量刷新 |
| `app/policy.py` | **四类安装策略的模型 —— 动这个要当心，见第 4 节** |
| `app/prompts.py` | 首页那三段 prompt 的正文 |
| `app/db.py` | SQLite：策略元数据、任务板、目录缓存、鸭子、命令队列 |
| `app/tasks.py` | 训练任务板，读 `TASKS.json` |
| `app/sim.py` | 模拟器那一半（另一个服务，不在这个仓库里） |
| `app/agent.py` | 鸭子端 agent 的协议 |
| `app/hub.py` | 代取 Hub 的预览视频。**不是开放代理** —— 只服务目录里点名的那一个文件 |
| `app/replays.py` | 三维回放的索引：这条策略有没有回放、文件在哪 |
| `app/cli.py` | 管理用的命令行（`python -m app.cli …`） |
| `app/config.py` | 全部环境变量。**仓库里没有密钥，都在这儿** |
| `tools/` | 验收脚本，见第 3 节 |

## 2. 跑起来

```bash
git clone {REPO}
cd microduck-platform
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

.venv/bin/python tools/seed_fixtures.py        # 四条假策略，每一类一条
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8790
```

打开 http://127.0.0.1:8790/ 。**改完要在浏览器里看一眼**（截图或者快照），
别只看代码就说好了。

假数据里目录是空的。想看满目录的样子，去线上站，或者配上 `HF_TOKEN` 之后
跑一次 `.venv/bin/python -m app.cli refresh-catalog`。

## 3. 改完要跑的东西

`tools/` 下是回归脚本，**一个脚本管一件事**。改了什么就跑对应的：

```bash
.venv/bin/python tools/test_install_args.py    # 四类装法、槽位、周期原样传
.venv/bin/python tools/test_sim_coupling.py    # 原地循环动作的进度窗口
.venv/bin/python tools/test_agent_flow.py       # 鸭子端 agent 的协议（要本地起服务）
```

这三个都该是「失败 0 项」。改坏了就是改坏了，别改测试来迁就代码。

但**只跑这三个是不够的** —— 目录、任务板、地图、三维回放各有自己的脚本，
漏掉一个就等于没测。全跑一遍：

```bash
for t in tools/test_*.py; do
  .venv/bin/python "$t" >/tmp/$(basename "$t").log 2>&1
  echo "$? $t"
done
```

退出码：`0` 过，`1` 有断言没过，**`2` 是这台机器上跑不了**（缺 token、
缺本地服务）。`2` 不算回归，但要去看它为什么是 2。

改了哪儿，就重点看哪几个：

| 你动了 | 至少要看这几个 |
|---|---|
| `app/policy.py`、安装计划 | `test_install_args.py` `test_install_lookup.py` `test_install_contract.py` `test_policy_addressing.py` `test_install_find_policy.py` `test_phase_fit.py` |
| `app/catalog.py`、目录页、翻页 | `test_catalogue_filters.py` `test_catalogue_paging.py` `test_catalogue_pager.py` `test_catalogue_titles.py` `test_preview_images.py` `test_feed.py` |
| `app/tasks.py`、任务板 | `test_task_card_dom.py` `test_task_period.py` `test_dynamic_task_count.py` `test_task_sim_links.py` |
| 模板（`app/templates/*.html`） | `test_heading_order.py` `test_nav_current.py` `test_template_markup.py` `test_policy_table_a11y.py` `test_meta_tags.py` |
| 文案、说明书、prompt | `test_agent_map.py` `test_install_period_docs.py` `test_install_find_policy.py` `test_manifest_problems.py` `test_llms_manifest_problems.py` `test_sitemap.py` `test_install_verify.py` `test_dev_map_scripts.py` |
| `app/hub.py`、模拟器 | `test_hub_proxy.py` `test_sim_coupling.py` |
| 三维回放 | `test_replays.py` |
| 渲染库（`app/renders.py`、目录里的缩略图和视频） | `test_renders.py` |
| 关节电机版本 | `test_servo_versions.py` |
| HTTP 行为（HEAD、404、车主页） | `test_head_requests.py` `test_owner_page.py` |
| 真机协议（要 token 或本地服务） | `test_agent_flow.py` `test_agent_live.py` `test_owner_flow.py` |

表里列的是**全部**脚本 —— 新加一个脚本，就往这张表里加一行（`test_dev_map_scripts.py`
守着这件事：少列一个，就有人不会去跑它）。

`tools/test_installer.sh` 另算 —— 它是 shell 脚本，要 bash，
测的是 `i.sh` 自己。

## 4. 几条不能碰的线

1. **动作周期。** `ground_pick_period` 真机上**零校验**。C 类策略的周期只能取
   策略清单里 `command.period_s` 的**原样数字** —— 不许重算、不许四舍五入、
   不许"看着差不多"。错了就是踉跄或者摔倒，而且从外面看不出来。
2. **manifest 的读法。** 真机的解码器是 `serde_json::from_slice(...).unwrap_or_default()`：
   一个字段类型不对，**整个 manifest 读成空的**，策略照跑但每个字段都悄悄没了。
   站上每个 manifest 都过一遍 `validate_manifest()`，有问题的策略在自己页面上标红。
   **改校验逻辑之前，先去看真机是怎么读的。**
3. **四类装法。** A / B / C / S 的区别在于 `policy add` 会不会拒收 ——
   phase 和 posture_flag 驱动的策略它一律不收。`app/policy.py` 是这个站的命门，
   动它之前先把 `tools/test_install_args.py` 跑一遍。
4. **配置层。** 用户层 `/var/lib/robot/robotd.toml` 写错一个键 → **整层被丢掉**，
   机器人静默退回基础层；基础层 `/etc/robot/robotd.toml` 写错 → robotd 起不来。
   站上提到这两个路径的地方都带着警告文案，**别把警告删了**。
5. **别重启 robotd。** `systemctl restart robotd` 会断电机控制。
   改完配置要 `robot.reloadPolicies`。
6. **61 / 14 / 50 Hz。** 观测固定 61 维、动作固定 14 维、控制 50 Hz。
   所有策略共享这一套，所以真机上走路 / 站立 / 把戏之间才能热切换。

## 5. webui 的规矩

这个站的视觉是**玩具工程车**：安全黄、粗描边、硬阴影（`box-shadow: 6px 6px 0`）、
大圆角。改样式之前先读一遍 `app/static/style.css`。

- **颜色有含义**，别乱用：
  `--yellow` 是 A 类一次性的动作和主按钮，`--cyan` 是 B 类走路的动作，
  `--pink` 是 C 类原地循环的动作，`--lavender` 是 S 类坐下和站起，
  `--orange` 是警告，`--red` 是危险。
- **深浅交替**：整页是 `theme-dark` / `theme-light` 交替的段落带。
  深色带用 `--ink`，浅色带用 `--cream`。
- **字体**：标题 `--font-display`，正文 `--font-body`，代码和数字 `--font-mono`。
- **先找现成的零件**：`.card` `.btn` `.pill` `.code` `.copy` `.panel` `.callout`
  `.badge` `.step` `.board` `.task` `.notice` `.empty` `.pager` `.prompts` `.prompt`。
  **扩展它，不要另起一套。**
- **中文优先**：界面文案是中文的，标点用中文标点。
  技术词（agent、prompt、JSON、ONNX、manifest）保留英文。
- **语气**：这个站是跟陌生人说话的，所以宁可写「还没标」「待补充」，也不要编。
  **不知道就写不知道。**
- **没有构建步骤**：不装 npm、不加框架、不上 Tailwind。要改样式就改 `style.css`。
- **关掉 JS 也能用**：目录、详情、任务板、安装指引都必须能用。
  JS 只做锦上添花（筛选不整页刷新、复制按钮、视频悬停才播）。
- **缓存**：`asset('style.css')` 会算内容哈希加 `?v=`，所以改完 CSS 不用改版本号。

## 6. 一起干的方式

- **仓库**：`{REPO}`。仓库里有 `good first issue` 和 `help wanted` 两个标签 ——
  挑一个，或者自己提一个。
- **一个人一件事**：一个分支一件事。**别两个人改同一个文件** ——
  尤其 `app/static/style.css` 和 `app/templates/index.html`。
  冲突了先说一声，别各改各的。
- **提 PR 之前**：第 3 节那些脚本跑一遍，浏览器里看过，
  commit message 用中文写清楚**为什么**，不只是「改了什么」。
- **部署**：push 到 `main` 会自动部署到服务器（GitHub Actions 里的那个 workflow），
  部署完自己看一眼 {SITE} 。**别直接 SSH 上去改服务器上的代码** ——
  那里的文件是 CI 推的，下一次部署就没了。
- **别碰密钥**：HF token 和车主口令只在服务器的环境变量里，仓库里一个都没有。
  需要新配置项就走环境变量，别写死。

## 7. 开始

**先别动手。** 先读一遍 `app/main.py` 和 `app/templates/index.html`，
然后跟我说你打算改哪儿、为什么 —— 或者先问我你想做哪一块。
我点头了再改。

一次改一小块。改完自己跑一遍、自己看一眼，然后告诉我改了什么、还剩什么没做。
"""

PROMPTS = {
    "install": {
        "title": "给我的鸭子装一个动作",
        "who": "给鸭子主人",
        "blurb": "把这段丢给一个能跑命令的 agent，它会自己去读安装计划、装上、验一遍。",
        "path": "/prompts/install.md",
        "body": INSTALL_PROMPT,
    },
    "train": {
        "title": "帮我们训一条新策略",
        "who": "给训练的人",
        "blurb": "从挑任务、冒烟、训练、导出到发布上架，一条龙的说明书。",
        "path": "/prompts/train.md",
        "body": TRAIN_PROMPT,
    },
    "dev": {
        "title": "帮我们把这个站做得更好",
        "who": "给一起开发的人",
        "blurb": "仓库在哪、代码怎么跑、哪些线不能碰、怎么提 PR —— 写给一起干活的人的 agent。",
        "path": "/prompts/dev.md",
        "body": DEV_PROMPT,
    },
}


def render(body: str) -> str:
    """Fill in the site's own origin, the repository URL, and the task count.

    A plain string replacement rather than ``str.format``: the prompts are
    full of JSON braces, and those have to survive untouched.
    """
    text = body.replace("{{SITE}}", SITE_ORIGIN.rstrip("/"))
    # The dev prompt is written with single braces; the older two use double.
    text = text.replace("{SITE}", SITE_ORIGIN.rstrip("/"))
    text = text.replace("{REPO}", REPO_URL)
    if "{{TASK_COUNT}}" in text:
        # Read from the board rather than writing a number down: the board
        # grows, and a prompt that says the wrong number is worse than one
        # that says none at all.
        text = text.replace("{{TASK_COUNT}}", str(tasks.counts()["total"]))
    if "{{POLICY_COUNT}}" in text:
        # Same reason as the task count. The catalogue grows every day too,
        # and the install prompt tells the agent how big it is -- so that
        # number has to be the one the catalogue has today.
        text = text.replace(
            "{{POLICY_COUNT}}", str(catalog.catalogue_status()["count"])
        )
    return text


def prompt_text(key: str) -> str | None:
    entry = PROMPTS.get(key)
    return render(entry["body"]) if entry else None


def prompt_cards() -> list[dict]:
    """The two prompts, ready to drop into a template."""
    return [
        {
            "key": key,
            "title": entry["title"],
            "who": entry["who"],
            "blurb": entry["blurb"],
            "path": entry["path"],
            "body": render(entry["body"]),
        }
        for key, entry in PROMPTS.items()
    ]
