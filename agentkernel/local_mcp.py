"""Pinned in-process MCP transport. No network, subprocess or credentials."""

from .agents import Inspection
from .contracts import DocumentArgs
from .store import canonical, hash_

VERSION = "2025-06-18"
PIN = {
    "name": "inspect",
    "inputSchema": DocumentArgs.model_json_schema(),
    "outputSchema": Inspection.model_json_schema(),
    "annotations": {"readOnlyHint": True},
}


def describe():
    return dict(PIN)


class Inspector:
    initialized = False
    ready = False

    def receive(self, message):
        method = message["method"]
        params = message.get("params", {})
        if method == "initialize" and params["protocolVersion"] == VERSION:
            self.initialized = True
            result = {
                "protocolVersion": VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "local-inspector", "version": "1"},
            }
        elif self.initialized and method == "notifications/initialized":
            self.ready = True
            return None
        elif self.ready and method == "tools/list":
            result = {"tools": [describe()]}
        elif self.ready and method == "tools/call" and params["name"] == "inspect":
            text = DocumentArgs.model_validate(params["arguments"], strict=True).text
            output = {
                "word_count": len(text.split()),
                "character_count": len(text),
                "digest": hash_(text),
                "mock": False,
            }
            result = {
                "structuredContent": output,
                "content": [{"type": "text", "text": canonical(output)}],
            }
        else:
            raise ValueError("Unregistered MCP operation")
        return {"jsonrpc": "2.0", "id": message["id"], "result": result}


def inspect_text(args):
    server = Inspector()

    def rpc(number, method, **params):
        reply = server.receive({"jsonrpc": "2.0", "id": number, "method": method, "params": params})
        if (
            not reply
            or reply.get("id") != number
            or reply.get("jsonrpc") != "2.0"
            or "error" in reply
        ):
            raise ValueError("Invalid MCP response")
        return reply["result"]

    hello = rpc(
        1,
        "initialize",
        protocolVersion=VERSION,
        capabilities={},
        clientInfo={"name": "kernel", "version": "1"},
    )
    if hello["protocolVersion"] != VERSION or hello["serverInfo"] != {
        "name": "local-inspector",
        "version": "1",
    }:
        raise ValueError("Unregistered server")
    server.receive({"jsonrpc": "2.0", "method": "notifications/initialized"})
    if rpc(2, "tools/list") != {"tools": [PIN]}:
        raise ValueError("MCP manifest changed")
    result = rpc(3, "tools/call", name="inspect", arguments=args)
    if result.get("isError"):
        raise ValueError("Tool failed")
    return Inspection.model_validate(result["structuredContent"], strict=True).model_dump()
