from . import (  # noqa: F401  (importing a module registers its tools)
    actions,
    faqs,
    records,
    students,
)
from .registry import TOOLS, call_tool, describe_tools  # noqa: F401

__all__ = ["TOOLS", "call_tool", "describe_tools"]
