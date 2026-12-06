"""The two prompts the site hands out.

Both are meant to be pasted into an agent (Claude Code, or anything else that
can run shell commands). They are written as instructions *to the agent*, not
as prose for a human reader — the human's job is to paste and step back.

The site keeps the canonical copy here and serves it three ways:

  · ``/prompts/install.md`` — raw markdown, stable URL, what an agent fetches
  · ``/prompts/train.md``   — raw markdown, stable URL
  · the homepage cards     — the same text, with a one-click copy button

``{{SITE}}`` is replaced with the site's own origin at render time, and
``{{TASK_COUNT}}`` with the number of tasks actually on the board -- a number
that moves every time a task is added, so it must not be written into the
text. It is a plain string replacement rather than ``str.format`` because the
prompts are full of JSON braces.
"""

from __future__ import annotations

from . import tasks
from .config import SITE_ORIGIN

# --------------------------------------------------------------------------- install


INSTALL_PROMPT = """\
# 给 MicroDuck 装一条策略

我有一台 MicroDuck 小鸭（25 cm、14 个 XL330 舵机、50 Hz 控制）。
我要给它装一条别人训好的策略。**鸭子现在放在支架上。**

下面这段是给你的说明书。照着做，别自作主张。

## 1. 先取计划，不要自己拼命令

这个站是策略目录：{{SITE}}

它给你两个机器可读的接口，**先读 JSON 再动手**：

```
GET {{SITE}}/api/catalogue                          # 目录：有哪些策略、各属哪一类
GET {{SITE}}/api/policy/install.json?policy=<名字>   # 这一条具体怎么装
```

**策略名放在查询参数里（`policy=`），不要拼进路径。** 目录里的策略名有带空格和括号的
（"Amour Impossible"、"Kick (right foot)"），这种名字不是合法的路径段，
拼进 URL 会被 curl 直接拒绝：

```
curl: (3) URL rejected: Malformed input to a URL function
```

请求根本没离开机器。查询参数由客户端自己编码（`requests(params=...)`、`fetch`、
curl 的 `--get --data-urlencode`），你不用管转义。
拿到 slug 之后也可以用路径形式 `/api/policy/<slug>/install.json` —— slug 是全站唯一的。

`install.json` 是写给机器读的：

| 字段 | 是什么 |
|---|---|
| `steps[]` | 顺序执行的步骤。`cmd` 是 **argv 数组**（`["sudo","robotctl",...]`），按数组执行，别拼成字符串再 `sh -c` |
| `steps[].needs` | 执行前必须成立的前置条件（比如 `policy.allow_community = true`） |
| `steps[].check` | 怎么算成功 |
| `steps[].on_fail` | 失败会长什么样 —— 先读它，别等失败了再猜 |
| `period_text` | 相位类策略要写进机器人配置的那个周期。**原样抄，一个字符都别改** |
| `same_name` | 跟这条策略**同名**的别人家的策略（目录里名字不唯一时才有）。**非空就先问用户要哪一条**，别自己挑 |
| `safety` | 安全提示，读它 |
| `class` | A / B / C / S，下一节 |

## 2. 类别是 manifest 说了算，不是你觉得像哪类就哪类

`manifest.json` 里的 `command.encoding` 和 `kind` 决定装法：

| 类 | manifest 长什么样 | 装法 |
|---|---|---|
| **A** 一次性技巧 | `kind: episodic` + `duration_s` + `encoding: constant` | `sudo robotctl policy add <名字> <仓库>`，再 `robotctl robot do <名字>` |
| **B** 步态 | `kind: perpetual`（带 `slot`，或仓库有 `microduck-slot:` 标签） | `sudo robotctl policy load <槽位> <仓库>` |
| **C** 相位把戏 | `kind: episodic` + `encoding: phase` | 先 `sudo robotctl policy load ground_pick <仓库>`，再设 `ground_pick_period` |
| **S** 官方槽位 | `kind: scripted` + `encoding: posture_flag` | `sudo robotctl policy load sitstand <仓库>` |

**`policy add` 会拒收 phase 和 posture_flag** —— 那两类是机器人自己驱动相位/姿态标志的，
硬塞成一次性技能，它拿到的是一条没训过的指令序列。

## 3. 四条硬规则（比装上更重要）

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

## 4. 装完要验

```
robotctl policy list      # 技能表 / 槽位表里有它
robotctl health           # 不是 degraded
```

两条都过了才算装好。装完**不要**顺手触发一次动作 —— 让用户自己按手柄，
或者由用户明确说"跑一下"再跑。

## 5. 出错了怎么办

- **装失败不会顶掉原来在跑的那个。** 加载失败时旧策略还在。
  把错误原文报给用户，别自己重试到成功为止。
- `robotctl configure` 是**终端界面**，没有 TTY 会直接拒绝运行，也没有 `--set`。
  改不了就把手动步骤原样交给用户，**别假装改成了**。
- 真机只认 61 维观测 / 14 维动作的策略。形状不对它会直接拒收，不是装上再报错。
- 陌生人发布的东西没有任何人验证过。**第一次装务必放在支架上。**
  真正保护它的是关节限位、摔倒反射和形状检查，不是这段说明书。

## 6. 报告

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

一次性技巧约 1000 轮 @ 4096 环境；步态和重度课程学习的任务要 4000–6000 轮。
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
| A 一次性技巧 | `--kind episodic --duration-s <秒>` |
| B 步态 | `--kind perpetual --slot walk` |
| C 相位把戏 | `--kind episodic --encoding phase --period-s <秒>` |

**相位类有个坑**：相位窗口恒为 `[0, 0.7)`，动作必须在相位的 70% 处收尾站好。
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


PROMPTS = {
    "install": {
        "title": "给我的鸭子装一个技能",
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
}


def render(body: str) -> str:
    """Fill in the site's own origin, and the board's current task count."""
    text = body.replace("{{SITE}}", SITE_ORIGIN.rstrip("/"))
    if "{{TASK_COUNT}}" in text:
        # Read from the board rather than writing a number down: the board
        # grows, and a prompt that says the wrong number is worse than one
        # that says none at all.
        text = text.replace("{{TASK_COUNT}}", str(tasks.counts()["total"]))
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
