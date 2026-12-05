"""List the policies this site published, with the slug the site addresses them by.

The replay exporter runs in the training checkout's environment (it needs MuJoCo
and the BAM actuator), which is a different interpreter from the website's. So
the mapping from repo to slug is produced here, once, and read there.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import catalog  # noqa: E402

entries = catalog.load_catalogue()
ours = [e for e in entries if e.ours]
print(f"catalogue {len(entries)} · ours {len(ours)}")

out = []
for e in sorted(ours, key=lambda x: x.slug):
    rec = {
        "slug": e.slug,
        "repo_id": e.repo_id,
        "name": e.name,
        "klass": e.klass,
        "preview_url": e.preview_url,
        "task_id": e.task_id,
    }
    out.append(rec)
    print(f"  {e.slug:28s} {e.repo_id:44s} class={e.klass} preview={e.preview_url or '-'}")

# Written into the simulator's repository, where the exporter reads it: a
# recording can then be reproduced from what is in version control.
dest = Path("D:/duck/repos/microduck-sim/tools/replay_targets.json")
dest.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
print(f"\nwrote {dest}")
