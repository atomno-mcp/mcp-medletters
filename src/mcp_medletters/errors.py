"""Errors safe to send through MCP to a client."""

from __future__ import annotations


class DeliveryError(Exception):
    """A local validation failure or a failed gateway request."""
