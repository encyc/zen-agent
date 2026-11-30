"""Agent Client Protocol transport primitives (stdlib only).

The adapter lives in ``zenagent.cli.acp``; this package knows nothing about
ZenAgent's runtime. It is deliberately small: JSON-RPC envelopes, an NDJSON
connection, and the request-correlation future map.
"""

from zenagent.acp.connection import Connection
from zenagent.acp.jsonrpc import RpcError

__all__ = ["Connection", "RpcError"]
