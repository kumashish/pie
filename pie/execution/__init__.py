"""Read-only / shadow-mode execution simulators (no live broker writes)."""

from pie.execution.paper import PaperExecutionSimulator, PaperOrderResult

__all__ = ["PaperExecutionSimulator", "PaperOrderResult"]
