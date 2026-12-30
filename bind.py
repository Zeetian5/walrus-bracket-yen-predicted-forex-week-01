#!/usr/bin/env python3
"""Recompute the bind nonce and verify PREDICTED.json matches it."""
import base64
import hashlib
import json
import os

SLUG = "predicted-forex-week-01"
MAKEFUN_ACCOUNT_ID = "01a22307-dc05-701c-9c9a-a7b3ac58a8a2"
AGENT_ID = "agt_xsae3ookzx7ak4jxgmwevsbrzq"


def bind_nonce(slug=SLUG, account_id=MAKEFUN_ACCOUNT_ID, agent_id=AGENT_ID):
    digest = hashlib.sha256(
        f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
        .encode()).digest()
    return "mf1:" + base64.b32encode(digest).decode().lower().rstrip("=")[:40]


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    bound = json.load(open(os.path.join(here, "PREDICTED.json")))
    nonce = bind_nonce()
    assert bound["handle"] == "walrus-bracket-yen"
    assert bound["order"]["client_order_id"] == nonce, nonce
    assert bound["receipt"]["signature"]
    print("bind ok", nonce)
