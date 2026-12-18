from . import actions, faqs, records, students  # noqa: F401  (importing a module registers its tools)
from .registry import TOOLS, call_tool, describe_tools  # noqa: F401

__all__ = ["TOOLS", "call_tool", "describe_tools"]
