#!/usr/bin/env python3
"""Atria X Bridge MCP server (stdio, JSON-RPC 2.0, stdlib only).

Wraps x_bridge.py CLI commands as MCP tools. Read-only, no login, no API key.
Usage: python3 bin/x_bridge_mcp.py   (speaks MCP over stdin/stdout)
"""
import json
import os
import subprocess
import sys

CLI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "x_bridge.py")

TOOLS = [
    ("status", "Read one X post by URL/ID (full text, media, metrics, receipt)",
     {"target": "string"}),
    ("thread", "Read a post thread plus replies", {"target": "string", "count": "integer"}),
    ("replies", "Read replies to a post", {"target": "string", "count": "integer"}),
    ("quotes", "Read quote posts of a post", {"target": "string", "count": "integer"}),
    ("profile", "Profile metadata plus latest posts", {"handle": "string", "count": "integer"}),
    ("analyze", "Account analysis: engagement stats, cadence, hashtags, top posts",
     {"handle": "string", "count": "integer"}),
    ("search", "Keyword search (relevance-ranked, shallow index)",
     {"query": "string", "count": "integer"}),
    ("reactions", "Aggregate reactions to a keyword or post, optional date filter",
     {"target": "string", "count": "integer", "since": "string", "until": "string"}),
    ("batch", "Batch-read many post URLs/IDs", {"targets": "array"}),
    ("trends", "Current trends (region not selectable)", {"count": "integer"}),
    ("list", "Public list timeline", {"list_id": "string", "count": "integer"}),
    ("doctor", "Probe every route and report alive/dead", {}),
]


def tool_schema(props):
    types = {"string": {"type": "string"}, "integer": {"type": "integer"},
             "array": {"type": "array", "items": {"type": "string"}}}
    required = [k for k in props if k in ("target", "handle", "query", "list_id", "targets")]
    return {"type": "object",
            "properties": {k: types[v] for k, v in props.items()},
            "required": required}


def run_tool(name, args):
    cmd = [sys.executable, CLI]
    positional = {"status": "target", "thread": "target", "replies": "target",
                  "quotes": "target", "profile": "handle", "analyze": "handle",
                  "search": "query", "reactions": "target", "list": "list_id"}
    if name == "batch":
        cmd += ["batch"] + [str(t) for t in args.get("targets", [])] + ["--json"]
    elif name in positional:
        cmd += [name, str(args[positional[name]]), "--json"]
        if args.get("count"):
            cmd += ["--count", str(int(args["count"]))]
        for opt in ("since", "until"):
            if args.get(opt):
                cmd += [f"--{opt}", str(args[opt])]
    elif name in ("trends", "doctor"):
        cmd += [name, "--json"]
        if name == "trends" and args.get("count"):
            cmd += ["--count", str(int(args["count"]))]
    else:
        return {"error": f"unknown tool: {name}"}
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    out = proc.stdout.strip()
    try:
        return {"exit_code": proc.returncode, "result": json.loads(out)}
    except ValueError:
        return {"exit_code": proc.returncode, "result": out,
                "stderr": proc.stderr.strip()[:500]}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        method, rid = req.get("method"), req.get("id")
        if rid is None:  # notification
            continue
        if method == "initialize":
            result = {"protocolVersion": "2024-11-05",
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "atria-x-bridge", "version": "3.0"}}
        elif method == "tools/list":
            result = {"tools": [{"name": n, "description": d,
                                 "inputSchema": tool_schema(p)} for n, d, p in TOOLS]}
        elif method == "tools/call":
            params = req.get("params") or {}
            payload = run_tool(params.get("name"), params.get("arguments") or {})
            result = {"content": [{"type": "text",
                                   "text": json.dumps(payload, ensure_ascii=False)}],
                      "isError": payload.get("exit_code", 0) not in (0, 10)}
        elif method == "ping":
            result = {}
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": rid,
                              "error": {"code": -32601, "message": f"unknown method {method}"}}),
                  flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result},
                         ensure_ascii=False), flush=True)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        pass
