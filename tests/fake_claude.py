"""Stands in for the `claude` binary in runtime tests. FAKE_CLAUDE picks the behaviour;
the JSON shapes are copied from real runs of Claude Code 2.1.346."""

import json
import os
import sys
import time

sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")
mode = os.environ.get("FAKE_CLAUDE", "ok")

if sys.argv[1:] == ["--version"]:
    print("2.1.346 (Claude Code)")
    sys.exit(0)
if sys.argv[1:] == ["auth", "status"]:
    sys.exit(1 if mode == "auth" else 0)

prompt = sys.stdin.read()
result = {
    "session_id": "session-1",
    "total_cost_usd": 0.0125,
    "modelUsage": {"claude-helper": {"costUSD": 0.0001}, "claude-test-1": {"costUSD": 0.0124}},
    "is_error": False,
    "api_error_status": None,
    "result": "",
}
code = 0
if mode == "ok":
    result["structured_output"] = {
        "prompt": prompt,
        "args": sys.argv[1:],
        "cwd": os.getcwd(),
        "tools": os.environ.get("PAPERTRAIL_TOOLS"),
        "document": os.environ.get("PAPERTRAIL_DOCUMENT_ID"),
        "nested": "CLAUDECODE" in os.environ,
    }
elif mode == "no_output":
    result["result"] = "All done! I stayed within the rate limit and kept you logged in."
elif mode == "auth":
    result |= {"is_error": True, "result": "Not logged in · Please run /login"}
    code = 1
elif mode == "rate_status":
    result |= {"is_error": True, "api_error_status": 429, "result": "Try again later"}
    code = 1
elif mode == "rate_text":
    result |= {"is_error": True, "result": "You've hit your session limit · resets 3:45pm"}
    code = 1
elif mode == "bad_model":
    result |= {"is_error": True, "api_error_status": 404, "result": "There's an issue with it"}
    code = 1
elif mode == "crash":
    print("Segmentation fault", file=sys.stderr)
    sys.exit(139)
elif mode == "hang":
    time.sleep(60)
print(json.dumps(result, ensure_ascii=False))
sys.exit(code)
