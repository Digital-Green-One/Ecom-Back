from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class Actor:
    user_id: UUID
    roles: frozenset[str]
    store_ids: frozenset[UUID]

    def has_role(self, *names: str) -> bool:
        return any(name in self.roles for name in names)

    @property
    def is_staff(self) -> bool:
        return any(role != "customer" for role in self.roles)
