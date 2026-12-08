"""Result object shared by the browser and API implementations."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class RunResult:
    target_week: str = ""
    counts: dict[str, int] = field(default_factory=dict)
    details: list[str] = field(default_factory=list)
    dry_run: bool = False
    schedule_found: bool = True
    error: str = ""
    skipped: bool = False

    @property
    def failed(self) -> int:
        return int(self.counts.get("FAILED", 0)) + int(self.counts.get("UNCERTAIN", 0))

    @property
    def confirmed(self) -> int:
        return int(self.counts.get("SUCCESS", 0)) + int(self.counts.get("ALREADY_RESERVED", 0))

    @property
    def success(self) -> bool:
        """A weekly booking is complete only when nothing is unconfirmed.

        Dry runs never count as a completed week.  A schedule that never became
        available, or a run with only unavailable meals, also stays incomplete so
        Wednesday can retry.
        """
        if self.dry_run or self.error or not self.schedule_found:
            return False
        return self.failed == 0 and self.confirmed > 0

    @property
    def summary(self) -> str:
        return ", ".join(f"{key}={value}" for key, value in sorted(self.counts.items()))
