#!/usr/bin/env python3
"""Stands in for ``root-ev`` in tests: same CLI, same output shape, no solve.

    stub_root_ev.py <flop> <out_dir> <ranges.json>

Behaviour is steered by environment variables so a test can make one flop
misbehave while the others succeed:

    STUB_ROOT_EV_SLEEP      seconds to sleep before writing (default 0)
    STUB_ROOT_EV_FAIL       comma-separated flops that exit 101 with no file
    STUB_ROOT_EV_CORRUPT    comma-separated flops that exit 0 with truncated JSON
    STUB_ROOT_EV_LOG        file to append "<subgame> <flop>" to on every run
                            (so a test can prove nothing was solved twice)
    STUB_ROOT_EV_ENV_LOG    file to append "<flop> <RAYON_NUM_THREADS or '-'>" to
                            (so a test can see the thread count each solve got)
"""

import json
import os
import sys
import time


def main() -> int:
    if len(sys.argv) < 4:
        print("usage: root-ev <flop> <out_dir> <ranges.json>", file=sys.stderr)
        return 2
    flop, out_dir, cfg_path = sys.argv[1:4]
    with open(cfg_path) as f:
        cfg = json.load(f)
    log_path = os.environ.get("STUB_ROOT_EV_LOG")
    if log_path:
        with open(log_path, "a") as f:
            f.write(f"{cfg.get('spot', '?')} {flop}\n")
    env_log = os.environ.get("STUB_ROOT_EV_ENV_LOG")
    if env_log:
        with open(env_log, "a") as f:
            f.write(f"{flop} {os.environ.get('RAYON_NUM_THREADS', '-')}\n")
    time.sleep(float(os.environ.get("STUB_ROOT_EV_SLEEP", "0")))
    if flop in os.environ.get("STUB_ROOT_EV_FAIL", "").split(","):
        print(f"thread 'main' panicked solving {flop}", file=sys.stderr)
        return 101
    player = {"hands": ["AhKh", "2d2c"], "ev": [12.5, -3.25], "weight": [0.5, 0.5]}
    doc = {
        "flop": flop,
        "pot": cfg["pot"],
        "stack": cfg["stack"],
        "exploitability": 0.1,
        "players": [player, dict(player)],
    }
    data = json.dumps(doc).encode()
    if flop in os.environ.get("STUB_ROOT_EV_CORRUPT", "").split(","):
        data = data[: len(data) // 2]
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, f"{flop}.ev.json"), "wb") as f:
        f.write(data)
    print(f"[{flop}] solved: exploitability 0.100 (0.20% pot) in 0s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
