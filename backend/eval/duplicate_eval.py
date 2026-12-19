"""Check duplicate detection on realistic reports (live AI calls for close calls; not part of the unit tests).

    cd backend/src && python ../eval/duplicate_eval.py           # with the AI (needs BACKUP_AI_KEY or AWS)
    cd backend/src && python ../eval/duplicate_eval.py --rules   # similarity scores only

Each case starts from the demo data plus a few extra open issues, drafts a report, and checks whether the
agent calls it the same problem as the right issue ("likely"/"possible") or a different problem ("new").
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("BEDROCK_REGION", "ap-south-1")

from wsh.api import load_locations  # noqa: E402
from wsh.llm import BedrockLLM, RuleBasedLLM, make_backup_model  # noqa: E402
from wsh.seed import seed  # noqa: E402
from wsh.service import HandoverService  # noqa: E402
from wsh.store import InMemoryStore  # noqa: E402

EXTRA = [  # more open issues, so some places have two of the same type
    ("x-pipe", "hostel-b-geysers", "plumbing", "Frozen pipe in Hostel B washroom, no water"),
    ("x-lamp", "main-walkway", "lighting", "Lamp post near the library is dead"),
    ("x-flick", "main-walkway", "lighting", "Lights flickering along the walkway at night"),
    ("x-door", "store-room", "other", "Store room door is jammed and won't open"),
]
CASES = [  # report, expected: issue title it duplicates, or None for a different problem
    ("North entrance steps slippery again this morning", "Ice on North Entrance steps"),
    ("north doors iced over, people slipping", "Ice on North Entrance steps"),
    ("Hostel B geysers still only lukewarm", "Hostel B geysers not heating"),
    ("Hostel B geyser keeps tripping the breaker and sparking", None),
    ("The tap in the Hostel B washroom is dripping non stop", None),
    ("Hostel B washroom pipe still frozen, no water since morning", "Frozen pipe in Hostel B washroom, no water"),
    ("Main walkway lights keep flickering on and off", "Lights flickering along the walkway at night"),
    ("The lamp post by the library on the main walkway is still not working", "Lamp post near the library is dead"),
    ("Store room door stuck again, can't get the salt out", "Store room door is jammed and won't open"),
    ("Store room window glass is cracked", None),
    ("Fog at the loading bay again, vans can't see", "Fog at the loading area"),
    ("Loading area floodlight broken", None),
]


def main() -> int:
    llm = RuleBasedLLM() if "--rules" in sys.argv else BedrockLLM(backup=make_backup_model())
    svc = HandoverService(InMemoryStore(), load_locations(), llm)
    seed(svc.store)
    for rid, loc, cat, obs in EXTRA:
        svc.confirm_update({"request_id": rid, "location_id": loc, "category": cat, "observation": obs,
                            "status": "open", "author": "Eval"})
    passed = 0
    for n, (text, want) in enumerate(CASES):
        if n and not isinstance(llm, RuleBasedLLM):
            time.sleep(4)  # a realistic pace for the free AI tier
        d = svc.draft_report(text)["duplicate"]
        got = d["title"] if d and d["decision"] in ("likely", "possible") else None
        ok = got == want
        passed += ok
        info = f"{d['decision']} {d['similarity']:.2f} via {d['method']}: {d['reason']}" if d else "no open issue of that type here"
        print(f"{'PASS' if ok else 'FAIL'}  {text[:60]:60s} -> {got or 'new issue'}  ({info})"[:220])
    print(f"\n{passed}/{len(CASES)} passed")
    return 0 if passed == len(CASES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
