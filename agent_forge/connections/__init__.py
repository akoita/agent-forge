"""Connections: services and tools the user connected for their agents (RFC 012).

A connection is one service set up once, with its sign-in and its limits. The
CLI, Studio and both of its agents use this package, so a connection behaves the
same everywhere.
"""

from agent_forge.connections.model import Connection, ConnectionSetupError, load_catalog
from agent_forge.connections.session import (
    ConnectionOptions,
    ConnectionSession,
    attach_connections,
)
from agent_forge.connections.store import ConnectionStore

__all__ = [
    "Connection",
    "ConnectionOptions",
    "ConnectionSession",
    "ConnectionSetupError",
    "ConnectionStore",
    "attach_connections",
    "load_catalog",
]
