"""Structured failures shared by the CLI and evaluation runners."""


class BenchmarkError(Exception):
    def __init__(self, exit_code, code, message, *, retryable=False, details=None, model_observation=None, trace_steps=None):
        super().__init__(message)
        self.exit_code = exit_code
        self.code = code
        self.retryable = retryable
        self.details = details
        self.model_observation = model_observation
        self.trace_steps = trace_steps
