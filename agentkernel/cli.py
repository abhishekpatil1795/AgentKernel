"""AgentKernel terminal interface. Login tokens printed only when explicitly requested."""

import argparse
import getpass
import json
import os
import sys

import httpx

from .contracts import Agent, RunRequest, Workflow
from .sdk import Client
from .store import id_


def main():
    p = argparse.ArgumentParser(prog="agentkernel")
    p.add_argument("--url", default=os.getenv("AGENTKERNEL_URL", "http://127.0.0.1:8000"))
    sub = p.add_subparsers(dest="command", required=True)
    for command in ["login", "register"]:
        a = sub.add_parser(command)
        a.add_argument("organization")
        a.add_argument("username")
    sub.add_parser("logout")
    for command in [
        "agents",
        "workflows",
        "runs",
        "approvals",
        "workers",
        "audit-events",
        "dashboard",
        "budgets",
    ]:
        sub.add_parser(command)
    for command in ["create-agent", "create-workflow"]:
        a = sub.add_parser(command)
        a.add_argument("json_file")
    a = sub.add_parser("run")
    a.add_argument("workflow_id")
    a.add_argument("--budget", type=int, default=100)
    a.add_argument("--key", default=None)
    for command in ["inspect", "cancel", "replay", "approve", "reject"]:
        a = sub.add_parser(command)
        a.add_argument("id")
    args = p.parse_args()
    try:
        with Client(args.url, os.getenv("AGENTKERNEL_TOKEN")) as client:
            cmd = args.command
            if cmd in ("login", "register"):
                result = client.request(
                    "POST",
                    "/auth/" + cmd,
                    json={
                        "organization": args.organization,
                        "username": args.username,
                        "password": getpass.getpass(),
                    },
                )
            elif cmd == "logout":
                result = client.logout()
            elif cmd == "create-agent":
                with open(args.json_file) as f:
                    result = client.create_agent(Agent.model_validate_json(f.read()))
            elif cmd == "create-workflow":
                with open(args.json_file) as f:
                    result = client.create_workflow(Workflow.model_validate_json(f.read()))
            elif cmd == "run":
                result = client.submit(
                    args.workflow_id, RunRequest(budget=args.budget), args.key or id_()
                )
            elif cmd == "inspect":
                result = client.run(args.id)
            elif cmd in ("approve", "reject"):
                result = client.request("POST", f"/approvals/{args.id}/{cmd}")
            elif cmd == "cancel":
                result = client.request("POST", f"/runs/{args.id}/cancel")
            elif cmd == "replay":
                result = client.request("GET", f"/runs/{args.id}/replay")
            else:
                result = client.request("GET", "/" + cmd)
            print(json.dumps(result, indent=2))
    except httpx.HTTPStatusError as exc:
        print(f"HTTP {exc.response.status_code}: {exc.response.text}", file=sys.stderr)
        raise SystemExit(1)
    except (ValueError, OSError, httpx.RequestError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
