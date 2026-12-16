"""A verified, idempotent transition for an installed app driver.

The driver supplies an item-scoped observation, a single change, and a fresh
postcondition. A worker records durable intent before the change and confirms
it only when the target state and the original phone connection are verified.
"""
from dataclasses import dataclass

from devicekit.services.run_outcomes import BlockRun
from devicekit.services.workflow_screen import observe_action, verified_effect


class LayoutChanged(ValueError):
    """A reviewed control was missing or ambiguous. Only the static reason is retained."""
    reason = "App controls changed"


@dataclass(frozen=True)
class Observation:
    state: str
    control: str | None = None


@dataclass(frozen=True)
class StateAction:
    action: str
    name: str
    package: str
    initial: str
    target: str
    versions: tuple[int, int] | None = None

    def __post_init__(self):
        if not self.initial or not self.target or self.initial == self.target:
            raise ValueError("Define distinct initial and target states.")
        if self.versions is not None:
            low, high = self.versions
            if type(low) is not int or type(high) is not int or not 1 <= low <= high:
                raise ValueError("Define an inclusive range of positive Android version codes.")

    def run(self, device, item, revision, version_code, *, open_item, inspect, apply, rehearsal=False, missing_outcome=None):
        """Inspect twice around at most one change. inspect(True) waits for the postcondition.

        inspect returns an Observation for the exact item in the current account.
        apply receives the original observation, including its unique control.
        Implementations may poll for a stable observation within their timeout.
        A (code, message) missing_outcome makes this an assertion and prevents the change.
        """
        with observe_action(device, self.action, revision, self.package, name=self.name) as evidence:
            evidence["version_code"] = version_code
            if self.versions and (type(version_code) is not int or not self.versions[0] <= version_code <= self.versions[1]):
                evidence["reason"] = "App version outside the reviewed range"
                raise BlockRun("app_version_unsupported", f"{self.name} requires Android app version codes {self.versions[0]}–{self.versions[1]}.")
            open_item()
            try:
                before = inspect(False)
            except LayoutChanged as exc:
                evidence["reason"] = exc.reason
                raise
            if not isinstance(before, Observation) or before.state not in (self.initial, self.target):
                evidence["reason"] = "Unrecognized initial state"
                raise BlockRun("action_state_unknown", f"{self.name} could not confirm the initial state.")
            needs_change = before.state == self.initial
            if needs_change and missing_outcome is not None:
                evidence["reason"] = "Required state absent"
                raise BlockRun(*missing_outcome)
            after = before
            changed = False
            if needs_change and not rehearsal:
                with verified_effect(device, self.action, item, revision):
                    apply(before)
                    after = inspect(True)
                    if not isinstance(after, Observation) or after.state != self.target:
                        evidence["reason"] = "Target state unconfirmed"
                        raise ValueError(f"{self.name} could not confirm the target state for this item.")
                    changed = True
            return {"before": before.state, "after": after.state, "changes": int(changed), "would_change": needs_change}
