"""Terminal workflow outcomes for a known precondition or an expected no-work day."""
import time


TERMINAL = ("completed", "failed", "cancelled", "skipped", "blocked")


class RunOutcome(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code

    def finish(self, run):
        run["trigger"] = {**(run.get("trigger") or {}),
                          "outcome": {"code": self.code, "message": str(self)}}
        run.update(status=self.status, finished_at=time.time(), error=None)


class SkipRun(RunOutcome):
    """The source explicitly has no work for this run."""
    status = "skipped"


class BlockRun(RunOutcome):
    """An operator or a fresh input is needed before starting a new run."""
    status = "blocked"


class CancelRun(RunOutcome):
    status = "cancelled"

    def __init__(self):
        super().__init__("operator_cancelled", "The operator cancelled this run.")
