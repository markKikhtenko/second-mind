from __future__ import annotations

import argparse

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

mcp = MCPServer("Second Mind integration fixture")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False))
async def echo(text: str) -> dict[str, object]:
    """Return untrusted text exactly as external data."""
    return {"echo": text, "source": "fixture", "untrusted": True}


@mcp.tool()
async def add(left: int, right: int) -> dict[str, int]:
    """Add two integers without side effects."""
    return {"value": left + right}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--http", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    if args.http:
        mcp.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
