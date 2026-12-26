"""Rules for registering a contract and calculating its status."""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class ContractPolicy:
    """A standalone policy can be used by forms, reports and offline jobs."""

    expiry_days: int
    contract_types: tuple[str, ...]

    @classmethod
    def from_profile(cls, profile):
        return cls(profile.expiry_days, profile.contract_types)

    def validate_type(self, value: str, *, previous: str | None = None) -> None:
        # A retired type can stay on an existing contract while other fields change.
        if value not in self.contract_types and value != previous:
            raise ValueError("Select a configured contract type.")

    def status_on(self, start: date, end: date | None, today: date) -> str:
        if start > today:
            return "Pending"
        if end is None:
            return "Active"
        if end < today:
            return "Expired"
        if (end - today).days <= self.expiry_days:
            return "Expiring Soon"
        return "Active"
