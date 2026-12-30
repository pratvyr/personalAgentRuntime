"""Typed errors so callers can tell config mistakes from runtime failures."""


class AgentRuntimeError(Exception):
    """Base class for every error this package raises on purpose."""


class ConfigError(AgentRuntimeError):
    pass


class EventError(AgentRuntimeError):
    pass


class RuleError(AgentRuntimeError):
    pass


class TemplateError(RuleError):
    pass


class PlannerError(AgentRuntimeError):
    pass


class ConnectorError(AgentRuntimeError):
    """A connector could not produce its (mock) draft. Retryable by default."""

    def __init__(self, message, *, retryable=True):
        super().__init__(message)
        self.retryable = retryable


class ApprovalError(AgentRuntimeError):
    pass


class StateError(AgentRuntimeError):
    pass
