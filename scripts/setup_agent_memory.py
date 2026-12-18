"""Create (or find) the Amazon Bedrock AgentCore Memory resource the agent uses, and print its id.

    python scripts/setup_agent_memory.py            # region ap-south-1

Short-term memory only (events), so it needs no foundation model. Idempotent: reuses an
existing memory with the same name. Put the printed id in the AgentMemoryId stack parameter.
"""
from __future__ import annotations

import sys
import time

import boto3

NAME = "WinterShiftHandoverMemory"
REGION = sys.argv[1] if len(sys.argv) > 1 else "ap-south-1"


def main() -> int:
    ctl = boto3.client("bedrock-agentcore-control", region_name=REGION)
    existing = [m for m in ctl.list_memories().get("memories", []) if m.get("id", "").startswith(NAME)]
    if existing:
        memory_id = existing[0]["id"]
        print(f"Using existing memory {memory_id}", file=sys.stderr)
    else:
        memory_id = ctl.create_memory(
            name=NAME,
            description="Place names crews use, learned from confirmed shift reports",
            eventExpiryDuration=90,  # days
        )["memory"]["id"]
        print(f"Created memory {memory_id}", file=sys.stderr)
    for _ in range(60):
        status = ctl.get_memory(memoryId=memory_id)["memory"]["status"]
        if status == "ACTIVE":
            print(memory_id)
            return 0
        if status == "FAILED":
            print("Memory creation FAILED", file=sys.stderr)
            return 1
        time.sleep(5)
    print("Timed out waiting for ACTIVE", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
