"""The four error codes the contract allows, and nothing else."""


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def forbidden(message):
    return ToolError("forbidden", message)


def not_found(message):
    return ToolError("not_found", message)


def invalid(message):
    return ToolError("invalid_request", message)


def clarify(message):
    return ToolError("needs_clarification", message)
