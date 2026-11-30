class AgentError(Exception):
    """Base exception shown to the terminal user."""


class ConfigError(AgentError):
    pass


class NetworkError(AgentError):
    pass


class ToolError(AgentError):
    pass


class DeepSeekAPIError(NetworkError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status

