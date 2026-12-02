"""Language model providers and the JARVIS reasoning loop.

The Agent instance is deliberately not re-exported here: binding the name
``agent`` in this package would shadow the ``core.llm.agent`` submodule. Import
it explicitly with ``from core.llm.agent import agent``.
"""

from .base import Chunk, Provider, ProviderError, ToolCall

__all__ = ["Provider", "ProviderError", "Chunk", "ToolCall"]
