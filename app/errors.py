"""The four error codes the contract allows, and nothing else."""


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def forbidden(message: str) -> ToolError:
    return ToolError("forbidden", message)


def not_found(message: str) -> ToolError:
    return ToolError("not_found", message)


def invalid(message: str) -> ToolError:
    return ToolError("invalid_request", message)


def clarify(message: str) -> ToolError:
    return ToolError("needs_clarification", message)
