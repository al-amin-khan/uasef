"""Read-only Model Context Protocol stdio interface to one assignment snapshot."""
import json
import sys

from . import builder, cli


def tool(name, desc, fields):
    return {"name": name, "description": desc, "annotations": {"readOnlyHint": True},
            "inputSchema": {"type": "object", "properties": fields,
                            "required": list(fields), "additionalProperties": False}}


TOOLS = [tool("assignment_plan", "List the proposed tasks and their dependencies.", {}),
         tool("role_brief", "Read acceptance criteria, role and skill for a proposed task.",
              {"task_id": {"type": "string"}})]


def serve(data, source=None, target=None):
    source, target = source or sys.stdin, target or sys.stdout
    if hasattr(target, "reconfigure"):
        target.reconfigure(encoding="utf-8", newline="\n")
    if hasattr(source, "reconfigure"):
        source.reconfigure(encoding="utf-8")
    state = "start"
    for line in source:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            req = json.loads(line)
            if not (isinstance(req, dict) and req.get("jsonrpc") == "2.0"
                    and isinstance(req.get("method"), str)):
                raise ValueError
            method = req["method"]
            if "id" not in req:
                if method == "notifications/initialized" and state == "waiting":
                    state = "ready"
                continue
            reply["id"] = req["id"]
            params = req.get("params", {})
            if not isinstance(params, dict):
                raise ValueError
            if method == "ping":
                result = {}
            elif method == "initialize" and state == "start":
                result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                          "serverInfo": {"name": "uasef-builder", "version": cli.VERSION}}
                state = "waiting"
            elif state != "ready":
                raise ValueError
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                args = params.get("arguments", {})
                if not isinstance(args, dict):
                    raise ValueError
                if params.get("name") == "assignment_plan" and not args:
                    text = json.dumps(data)
                elif params.get("name") == "role_brief" and set(args) == {"task_id"}:
                    text = builder.brief(data, args["task_id"])
                else:
                    raise ValueError
                result = {"content": [{"type": "text", "text": text}]}
            else:
                reply["error"] = {"code": -32601, "message": "Method not found"}
            if "error" not in reply:
                reply["result"] = result
        except json.JSONDecodeError:
            reply["error"] = {"code": -32700, "message": "Invalid JSON"}
        except (ValueError, OSError, RecursionError):
            reply["error"] = {"code": -32602, "message": "Invalid request, arguments or task"}
        print(json.dumps(reply), file=target, flush=True)
