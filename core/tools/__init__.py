"""Every tool JARVIS can invoke.

Importing this package is what populates the registry — each module registers
its callables on import.
"""

from . import (  # noqa: F401  (imported for the registration side effect)
    app_tools,
    assistant_tools,
    circuit_tools,
    code_tools,
    conversation_tools,
    desktop_tools,
    document_tools,
    file_tools,
    memory_tools,
    system_tools,
    time_tools,
    web_tools,
)
from .registry import Tool, registry

__all__ = ["registry", "Tool"]
