#!/usr/bin/env python3
"""Two policies, one action, two servos -- and the site has to say so.

The duck's body is the same for the XL330 and the Feetech HD-1910: same
geometry, same masses, same 61-D observation, same 14-D action, same 50 Hz.
But the PLANT is not, and a policy trained against one servo is not the same
policy on a duck with the other one. The reader cannot see that in the
weights, so the site has to say it -- on the card, on the policy's page, and
in the JSON an agent installs from.

What has to hold:

  * a manifest that names a servo nobody knows is reported, not rounded to the
    default: "xl-330" is a typo of something real, "xl330" is a spelling of
    something real, and "xl-1910" is a servo this duck does not have;
  * the same policy trained against another servo is found as the same policy
    -- the task id says `...-MicroDuck` and `...-MicroDuck-HD1910`, the name
    says `flamingo-cycle` and `flamingo-cycle-hd1910`, and both say the same
    thing;
  * the catalogue can be filtered by servo, the policy page names the other
    version, and the install plan says which servo it is for.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_servo_versions.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, db  # noqa: E402
from app.main import app  # noqa: E402
from app.policy import (  # noqa: E402
    DEFAULT_SERVOS,
    SERVOS,
    normalise_servos,
    servo_of,
    servo_problem,
    strip_servo_suffix,
    validate_manifest,
    version_of,
)

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def _manifest(servos: str | None, name: str, task: str) -> dict:
    robot: dict = {"model": "microduck", "hw_rev": 1, "control_hz": 50}
    if servos is not None:
        robot["servos"] = servos
    return {
        "schema_version": 2,
        "model_api": 1,
        "obs_len": 61,
        "action_len": 14,
        "robot": robot,
        "name": name,
        "kind": "episodic",
        "duration_s": 4.0,
        "entry_pose": "standing",
        "description": "Stands on one foot and comes back.",
        "command": {
            "encoding": "constant",
            "idle": [0.0, 0.0, 0.0],
            "twist": "flag: 0 = stand on two feet, 1 = stand on one foot",
            "head": "unused (zeros)",
            "body": "unused (zeros)",
        },
        "training": {"task_id": task},
        "eval": {"install_class": "a"},
    }


def test_the_vocabulary() -> None:
    print("1. 舵机的名字")
    show("xl330 认得", normalise_servos("xl330") == "xl330")
    show("HD1910 大写也认得", normalise_servos("HD1910") == "hd1910")
    show("xl-330 是拼写，不是另一种舵机", normalise_servos("xl-330") == "xl330")
    show("HD-1910 是拼写，不是另一种舵机", normalise_servos("HD-1910") == "hd1910")
    show("xl-1910 是这只鸭子没有的舵机", normalise_servos("xl-1910") is None)
    show("空的当没说", normalise_servos("") is None and normalise_servos(None) is None)

    show("manifest 没写舵机 -> 出厂那套", servo_of({}) == DEFAULT_SERVOS)
    show(
        "manifest 写了就照它说",
        servo_of(_manifest("hd1910", "x", "t")) == "hd1910",
    )


def test_the_manifest_check() -> None:
    print("2. manifest 里的舵机")
    show(
        "写了不认识的舵机要单独报出来",
        servo_problem(_manifest("xl-1910", "x", "t")) is not None,
    )
    show(
        "认识的就不要报",
        servo_problem(_manifest("hd1910", "x", "t")) is None,
    )
    show(
        "这不是真机的问题 —— 真机根本不读这个字段",
        not any("servos" in p for p in validate_manifest(_manifest("xl-1910", "x", "t"))),
    )


def test_the_family_key() -> None:
    print("3. 同一个动作，换个舵机")
    show(
        "任务 id 去掉舵机后缀就是同一个动作",
        strip_servo_suffix("Mjlab-FlamingoCycleHard-Flat-MicroDuck-HD1910")
        == strip_servo_suffix("Mjlab-FlamingoCycleHard-Flat-MicroDuck"),
    )
    show(
        "名字去掉舵机后缀也是同一个动作",
        strip_servo_suffix("flamingo-cycle-hd1910") == strip_servo_suffix("flamingo-cycle"),
    )


def test_the_version_label() -> None:
    print("3b. 同一个动作的第几版")
    show("HD-1910 的第二版认得出来", version_of("flamingo-cycle-hard-hd1910-v2") == "v2")
    show("没有版本号就是没有", version_of("flamingo-cycle-hard-hd1910") is None)
    show(
        "Tremendous-V3 是它自己的一族，不是 V3 版",
        version_of("expressive-tremendous-v3") is None,
    )
    show(
        "带舵机后缀的 V3 仍然是它自己的一族",
        version_of("expressive-tremendous-v3-hd1910") is None,
    )


def _entry(repo_id: str, manifest: dict):
    return catalog.PolicyEntry(repo_id=repo_id, manifest=manifest, meta={})


def test_the_linking() -> None:
    print("4. 两个版本要互相找得到")
    xl = _entry("tester/microduck-flamingo-cycle", _manifest("xl330", "flamingo-cycle",
                                                              "Mjlab-FlamingoCycleHard-Flat-MicroDuck"))
    hd = _entry("tester/microduck-flamingo-cycle-hd1910",
                _manifest("hd1910", "flamingo-cycle-hd1910",
                          "Mjlab-FlamingoCycleHard-Flat-MicroDuck-HD1910"))
    stranger = _entry("somebody-else/microduck-flamingo-cycle",
                      _manifest("xl330", "flamingo-cycle",
                                "Mjlab-FlamingoCycleHard-Flat-MicroDuck"))
    catalog._link_variants([xl, hd, stranger])

    show("XL330 那条找得到 HD-1910 那条", [v.servos for v in xl.variants] == ["hd1910"])
    show("HD-1910 那条找得到 XL330 那条", [v.servos for v in hd.variants] == ["xl330"])
    show("别人家的不算版本", stranger.variants == [])
    show(
        "同一个舵机的两条不算版本",
        _entry("a/x", _manifest("xl330", "n", "t")).variants == [],
    )


def test_a_second_version() -> None:
    print("4b. 同一个动作的第二个版本")
    xl = _entry("tester/microduck-flamingo-cycle",
                _manifest("xl330", "flamingo-cycle-hard",
                          "Mjlab-FlamingoCycleHard-Flat-MicroDuck"))
    hd1 = _entry("tester/microduck-flamingo-cycle-hd1910",
                 _manifest("hd1910", "flamingo-cycle-hard-hd1910",
                           "Mjlab-FlamingoCycleHard-Flat-MicroDuck-HD1910"))
    hd2 = _entry("tester/microduck-flamingo-cycle-hd1910-v2",
                 _manifest("hd1910", "flamingo-cycle-hard-hd1910-v2",
                           "Mjlab-FlamingoCycleHard-Flat-MicroDuck-HD1910"))
    catalog._link_variants([xl, hd1, hd2])

    show(
        "XL330 那条找得到两个 HD-1910 版",
        [v.name for v in xl.variants]
        == ["flamingo-cycle-hard-hd1910", "flamingo-cycle-hard-hd1910-v2"],
        str([v.name for v in xl.variants]),
    )
    show("第一版标着 HD-1910", hd1.servo_label == "HD-1910", hd1.servo_label)
    show("第二版标着 HD-1910 v2", hd2.servo_label == "HD-1910 v2", hd2.servo_label)
    show(
        "同一舵机的两版之间不算「别的舵机版本」",
        [v.name for v in hd1.variants] == ["flamingo-cycle-hard"]
        and [v.name for v in hd2.variants] == ["flamingo-cycle-hard"],
        f"v1={[v.name for v in hd1.variants]} v2={[v.name for v in hd2.variants]}",
    )


# -- the site itself ---------------------------------------------------------------

FIXTURE_OWNER = "servo-test-fixture"
XL_REPO = f"{FIXTURE_OWNER}/microduck-flamingo-cycle"
HD_REPO = f"{FIXTURE_OWNER}/microduck-flamingo-cycle-hd1910"


def _seed() -> None:
    db.cache_put(
        XL_REPO,
        _manifest("xl330", "flamingo-cycle", "Mjlab-FlamingoCycleHard-Flat-MicroDuck"),
        {"files": [], "tags": [], "front_matter_tags": [], "slot_hint": None,
         "kind": "model", "preview": None, "sha": "fixture-xl", "fp": "fixture-xl"},
    )
    db.cache_put(
        HD_REPO,
        _manifest("hd1910", "flamingo-cycle-hd1910",
                  "Mjlab-FlamingoCycleHard-Flat-MicroDuck-HD1910"),
        {"files": [], "tags": [], "front_matter_tags": [], "slot_hint": None,
         "kind": "model", "preview": None, "sha": "fixture-hd", "fp": "fixture-hd"},
    )
    catalog.invalidate_cache()


def _unseed() -> None:
    with db.db() as conn:
        conn.execute(
            "DELETE FROM catalog_cache WHERE repo_id IN (?, ?)", (XL_REPO, HD_REPO)
        )
    catalog.invalidate_cache()


def test_the_site(client) -> None:
    print("5. 站点上看得出来")
    entries = {e.repo_id: e for e in catalog.load_catalogue()}

    xl = entries.get(XL_REPO)
    hd = entries.get(HD_REPO)
    show("两条 fixture 都在目录里", xl is not None and hd is not None)
    if xl is None or hd is None:
        return

    show("目录认得出舵机", xl.servos == "xl330" and hd.servos == "hd1910")

    # The filter.
    r = client.get("/?servo=hd1910")
    show("?servo=hd1910 -> 200", r.status_code == 200, f"got {r.status_code}")
    # The exact href, not a prefix of it: one slug can be another one's
    # prefix ("...-flamingo-cycle" and "...-flamingo-cycle-hd1910"), and a
    # substring test then finds the one that was filtered out inside the one
    # that was not.
    show("HD-1910 那条在里面", f'href="/p/{hd.slug}"' in r.text)
    show("XL330 那条不在里面", f'href="/p/{xl.slug}"' not in r.text)
    show("筛选条件写在地址里", "servo=hd1910" in r.text)

    r = client.get("/?servo=xl330")
    show("?servo=xl330 -> XL330 那条在里面", f'href="/p/{xl.slug}"' in r.text)
    show("?servo=xl330 -> HD-1910 那条不在里面", f'href="/p/{hd.slug}"' not in r.text)

    r = client.get("/?servo=xl-1910")
    show("不认识的舵机不是筛选条件，回全部目录", r.status_code == 200
         and f'href="/p/{xl.slug}"' in r.text and f'href="/p/{hd.slug}"' in r.text)

    # The card.
    r = client.get("/")
    show("卡片上写着它是按哪种舵机训的", "card__servo" in r.text)
    show("卡片上点出另一个版本", "card__variant" in r.text)

    # The policy page.
    r = client.get(f"/p/{xl.slug}")
    show("策略页 -> 200", r.status_code == 200, f"got {r.status_code}")
    show("策略页写着这条是给哪种电机的", "关节电机版本" in r.text)
    show("策略页链到另一个版本", f"/p/{hd.slug}" in r.text)

    r = client.get(f"/p/{hd.slug}")
    show("另一个版本的页面链回来", f"/p/{xl.slug}" in r.text)
    show("HD-1910 的页面把话说清楚", "HD-1910" in r.text)

    # The JSON an agent installs from.
    r = client.get(f"/api/policy/{xl.slug}/install.json")
    show("安装计划 -> 200", r.status_code == 200, f"got {r.status_code}")
    payload = r.json()
    show("安装计划写了舵机", payload["policy"].get("servos") == "xl330",
         str(payload["policy"].get("servos")))
    variants = payload["policy"].get("variants") or []
    show("安装计划列出了另一个版本",
         any(v.get("servos") == "hd1910" for v in variants), json.dumps(variants))
    show("安装说明里提到了电机",
         any("电机" in note for note in payload.get("notes", [])))

    r = client.get("/api/catalogue?limit=0")
    show("目录 JSON -> 200", r.status_code == 200, f"got {r.status_code}")
    policies = r.json().get("policies", [])
    found = {p["repo"]: p for p in policies}
    show("目录 JSON 里有舵机", found.get(XL_REPO, {}).get("servos") == "xl330")
    show("目录 JSON 里有另一个版本",
         any(v.get("servos") == "hd1910" for v in found.get(XL_REPO, {}).get("variants", [])))

    # The JSON twin has to filter like the page does, or it drifts: the page
    # filters by servo, so the twin has to filter by servo too.
    api = client.get("/api/catalogue", params={"servo": "hd1910"}).json()
    show("目录 JSON 能按舵机筛", api["total"] > 0, f"total={api['total']}")
    show("筛出来的全是 HD-1910", all(p["servos"] == "hd1910" for p in api["policies"]))
    show("filters 里记着舵机", api["filters"].get("servo") == "hd1910")

    page = client.get("/", params={"servo": "hd1910"}).text
    m = re.search(r"<h2>策略目录</h2>.*?(\d+)\s*条（共", page, re.S)
    page_total = int(m.group(1)) if m else -1
    show("页面和它的 JSON 双胞胎说同样的条数", page_total == api["total"],
         f"页面={page_total} JSON={api['total']}")


def main() -> int:
    db.init_db()
    test_the_vocabulary()
    test_the_manifest_check()
    test_the_family_key()
    test_the_version_label()
    test_the_linking()
    test_a_second_version()

    _seed()
    try:
        with TestClient(app) as client:
            test_the_site(client)
    finally:
        _unseed()

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
