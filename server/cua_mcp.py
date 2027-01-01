#!/usr/bin/env python3
"""Optional, newline-delimited MCP adapter for clients of the original plugin."""

import base64
import json
import sys

import objc

if __package__:
    from . import automation, commands
else:
    import automation
    import commands


TOOLS = [{"name": name, **spec} for name, spec in commands.SPECS.items()]


class Connection:
    def __init__(self):
        self.snapshot = None

    def expand_index(self, args):
        if "index" not in args:
            return args
        # No cross-process numeric lookup. Resolve the original ref, then check
        # the live PID, window, expiry, path, role, frame and value in the core.
        if not self.snapshot:
            raise ValueError("Index unavailable. Observe again and prefer ref.")
        nodes, limits = self.snapshot
        index = args["index"]
        if type(index) is not int or not 0 <= index < len(nodes) or "ref" not in nodes[index]:
            raise ValueError("No actionable control for that index.")
        expanded = {**limits, **args, "ref": nodes[index]["ref"]}
        del expanded["index"]
        return expanded

    def call(self, name, args):
        try:
            commands.validate(name, args)
            if name == "batch":
                commands.batch_steps(args)
                args = {**args, "steps": [{"tool": step["tool"], "args": self.expand_index(step.get("args", {}))}
                                          for step in args["steps"]]}
            else:
                args = self.expand_index(args)
            if name in {"observe", "ax_snapshot", "batch"} | commands.MUTATIONS:
                self.snapshot = None
            receipt, png = automation.execute(name, args)
            if receipt["ok"] and name in {"observe", "ax_snapshot"}:
                self.snapshot = (receipt["nodes"], {k: args[k] for k in commands.SCAN if k in args})
        except (TypeError, ValueError, KeyError, IndexError, RecursionError) as exc:
            receipt, png = automation.failure(exc), None
        content = [{"type": "text", "text": json.dumps(receipt, ensure_ascii=False, separators=(",", ":"))}]
        if png is not None:
            content.append({"type": "image", "data": base64.b64encode(png).decode("ascii"), "mimeType": "image/png"})
        return {"content": content, "isError": not receipt["ok"]}

    def handle(self, msg):
        if not isinstance(msg, dict) or "id" not in msg:
            return None
        if type(msg["id"]) not in (int, str):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request ID"}}
        method, params = msg.get("method"), msg.get("params", {})
        reply = {"jsonrpc": "2.0", "id": msg["id"]}
        if not isinstance(params, dict):
            return {**reply, "error": {"code": -32602, "message": "Invalid params"}}
        if method == "initialize":
            result = {
                "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "computer-use-agy", "version": automation.VERSION},
                "instructions": (
                    "Inspect one named window with observe. Prefer short-lived refs and AX actions. "
                    "Verify dispatched actions with wait_for. No global pointer, auto-focus or keyboard fallback."
                ),
            }
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            result = self.call(params.get("name"), params.get("arguments", {}))
        elif method == "ping":
            result = {}
        else:
            return {**reply, "error": {"code": -32601, "message": "Method not found"}}
        return {**reply, "result": result}


def main():
    connection = Connection()
    for line in sys.stdin:
        if not line.strip():
            continue
        with objc.autorelease_pool():
            try:
                payload = commands.parse_json(line)
                if isinstance(payload, list):
                    reply = [r for msg in payload if (r := connection.handle(msg)) is not None]
                else:
                    reply = connection.handle(payload)
            except (ValueError, TypeError, RecursionError):
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            if reply:
                print(json.dumps(reply, ensure_ascii=False, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
