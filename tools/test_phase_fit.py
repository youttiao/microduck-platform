#!/usr/bin/env python3
"""Will this move actually play on a robot?

The daemon drives the phase at the robot's `ground_pick_period` and takes the
controls back at `end_phase` (0.7). The phase advances by `dt / period` per
tick, so the robot drives it for `end_phase * period` seconds.

The manifest records the period the robot will be *configured* with. The
period the run was *trained* with is a different number, and when they do not
agree the move is still going when the controls come back: it is cut off, and
it looks like walking. Nothing on the robot complains.

So the site says so -- but only when the manifest says how it was trained.
Most of the catalogue does not, and a guess would be worse than quiet.

No server needed:

    .venv/bin/python tools/test_phase_fit.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.policy import phase_fit  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def manifest(trained=None, install=13.457143, duration=9.42, end_phase=0.7, where="training"):
    m = {
        "schema_version": 2,
        "model_api": 1,
        "obs_len": 61,
        "action_len": 14,
        "robot": {"model": "microduck"},
        "name": "pick",
        "kind": "episodic",
        "entry_pose": "standing",
        "command": {"encoding": "phase", "idle": [0.0, 0.0, 0.0]},
    }
    if install is not None:
        m["command"]["period_s"] = install
    if end_phase is not None:
        m["command"]["end_phase"] = end_phase
    if duration is not None:
        m["duration_s"] = duration
    if trained is not None:
        if where == "training":
            m["training"] = {"trained_period_s": trained}
        elif where == "top":
            m["trained_period_s"] = trained
        elif where == "training-period":
            m["training"] = {"period_s": trained}
    return m


def main() -> int:
    print("1. manifest 没说怎么训的 -> 不判")
    fit = phase_fit(manifest(trained=None))
    show("没有 trained_period_s 就不判", fit is None, str(fit))

    print("2. 训对了 -> 演得完")
    # Trained at the period the robot will drive: the move completes exactly
    # when the controls come back.
    fit = phase_fit(manifest(trained=13.457143, install=13.457143, duration=9.42))
    show("判了", fit is not None)
    show("演得完 100%", fit is not None and not fit.truncated, str(fit and fit.fraction))
    show("周期对得上", fit is not None and not fit.periods_differ)
    show("窗口是 0.7 x period", fit is not None and abs(fit.window_s - 9.42) < 1e-6,
         str(fit and fit.window_s))
    show("完整演完要 9.42 s", fit is not None and abs(fit.full_time_s - 9.42) < 1e-6,
         str(fit and fit.full_time_s))

    print("3. 训短了 -> 70% 处被掐断")
    # The real bug: the run was trained with a period of 9.42 (the motion's
    # own length) instead of 13.457143, so on the robot the move needs the
    # whole cycle and only gets 70% of it.
    fit = phase_fit(manifest(trained=9.42, install=13.457143, duration=9.42))
    show("判了", fit is not None)
    show("截断了", fit is not None and fit.truncated)
    show("只演得完 70%", fit is not None and fit.percent == 70, str(fit and fit.percent))
    show("周期对不上", fit is not None and fit.periods_differ)
    show("窗口 9.42 s", fit is not None and abs(fit.window_s - 9.42) < 1e-6, str(fit and fit.window_s))
    show("完整要 13.46 s", fit is not None and abs(fit.full_time_s - 13.457143) < 1e-5,
         str(fit and fit.full_time_s))

    print("4. 差得很少不算数")
    # 0.1% is the tolerance: a rounding difference is not a different period.
    fit = phase_fit(manifest(trained=13.457143 * 1.0005, install=13.457143, duration=9.42))
    show("0.05% 的差算对得上", fit is not None and not fit.periods_differ)
    fit = phase_fit(manifest(trained=13.457143 * 1.01, install=13.457143, duration=9.42))
    show("1% 的差算对不上", fit is not None and fit.periods_differ)

    print("5. 字段名定下来了：training.trained_period_s")
    fit = phase_fit(manifest(trained=9.42, where="training"))
    show("training.trained_period_s", fit is not None and fit.truncated)
    # The name is settled, so a lookalike must NOT be read as the trained
    # period -- a manifest that happens to carry `training.period_s` for
    # some other reason must not be judged on it.
    fit = phase_fit(manifest(trained=9.42, where="training-period"))
    show("training.period_s 不认", fit is None, str(fit))
    fit = phase_fit(manifest(trained=9.42, where="top"))
    show("顶层的 trained_period_s 不认", fit is None, str(fit))

    print("6. 缺数的时候不乱说")
    fit = phase_fit(manifest(trained=9.42, install=None, duration=9.42))
    show("没有安装周期：说对不上", fit is not None and fit.periods_differ)
    show("没有安装周期：不说窗口", fit is not None and fit.window_s is None)
    fit = phase_fit(manifest(trained=9.42, install=13.457143, duration=None))
    show("没有时长：算不出比例", fit is not None and fit.fraction is None)
    show("没有时长：不算截断", fit is not None and not fit.truncated)

    print("7. 两个方向是两种毛病")
    # Trained slower than the robot drives: the move is still going when
    # the controls come back, so it is cut off.
    fit = phase_fit(manifest(trained=9.42, install=13.457143, duration=9.42))
    show("方向是「慢」", fit.direction == "slower", str(fit.direction))
    show("只演得完 70%", fit.percent == 70, str(fit.percent))
    show("截断了", fit.truncated)
    show("相位只有训练时的 70%", fit.speed_percent == 70, str(fit.speed_percent))
    show("动作在 φ=1.0 才完（够不到 0.7）",
         fit.phase_end is not None and abs(fit.phase_end - 1.0) < 1e-6, str(fit.phase_end))
    show("没有多喂相位（是没演完，不是演完了还喂）",
         fit.overshoot == 0.0, str(fit.overshoot))

    # Trained faster than the robot drives: the move ends early, and the
    # daemon keeps pushing the phase afterwards -- so the policy is fed
    # phase samples it never saw. The move plays all the way; that is a
    # different fault, and clamping it to "100% fine" would hide it.
    fit = phase_fit(manifest(trained=15.0, install=13.457143, duration=9.42))
    show("方向是「快」", fit.direction == "faster", str(fit.direction))
    show("动作是演完了的（不是截断）", not fit.truncated)
    show("相位快 11%", fit.faster_percent == 11, str(fit.faster_percent))
    show("动作在 φ=0.63 完",
         fit.phase_end is not None and abs(fit.phase_end - 0.628) < 1e-3, str(fit.phase_end))
    show("多喂了 0.07 相位",
         fit.overshoot is not None and abs(fit.overshoot - 0.072) < 1e-6, str(fit.overshoot))

    # The same: nothing to say.
    fit = phase_fit(manifest(trained=13.457143, install=13.457143, duration=9.42))
    show("方向是「一样」", fit.direction == "same", str(fit.direction))
    show("没截断", not fit.truncated)
    show("速度就是训练时的 100%", fit.speed_percent == 100, str(fit.speed_percent))

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
