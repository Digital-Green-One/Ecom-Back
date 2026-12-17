"""Demo data for local development: one customer pair and one staff user per role.

Everything goes through the identity services, so the seeded users get the same hashing,
phone normalisation and audit rows as real registrations. Seeding is idempotent: a user whose
(normalised) mobile already exists is left untouched.

Each future module adds its own seeder next to its code (catalog products, stock levels, ...);
`seed_dev_data` will call them in dependency order.
"""

from dataclasses import dataclass

from apps.identity import services
from apps.identity.models import StaffScope, User
from apps.identity.phone import normalize_mobile

DEFAULT_PASSWORD = "Demo-Pass-12345"  # dev only; seed_dev_data refuses to run unless DEBUG is on


@dataclass(frozen=True)
class SeedUser:
    mobile: str
    label: str
    role: str  # "customer" or a staff role
    email: str | None = None


SEED_USERS: tuple[SeedUser, ...] = (
    SeedUser("01700000001", "Admin", "admin", "admin@demo.local"),
    SeedUser("01700000002", "Manager", "manager", "manager@demo.local"),
    SeedUser("01700000003", "Finance", "finance", "finance@demo.local"),
    SeedUser("01700000004", "Support", "support", "support@demo.local"),
    SeedUser("01700000005", "Warehouse", "warehouse", "warehouse@demo.local"),
    SeedUser("01700000006", "Cashier", "cashier", "cashier@demo.local"),
    SeedUser("01711000001", "Customer 1", "customer", "customer1@demo.local"),
    SeedUser("01711000002", "Customer 2", "customer", "customer2@demo.local"),
)


@dataclass(frozen=True)
class SeedResult:
    seed: SeedUser
    mobile: str  # normalised E.164, what you type (in any format) at the login page
    created: bool


def seed_demo_users(password: str = DEFAULT_PASSWORD) -> list[SeedResult]:
    results: list[SeedResult] = []
    for seed in SEED_USERS:
        mobile = normalize_mobile(seed.mobile)
        if User.objects.filter(mobile=mobile).exists():
            results.append(SeedResult(seed, mobile, created=False))
            continue
        user = services.register_customer(seed.mobile, password, email=seed.email)
        if seed.role != "customer":
            services.assign_staff_role(user, seed.role, [])  # no stores exist yet
        results.append(SeedResult(seed, mobile, created=True))
    return results


# Store-scoped roles see nothing without stores, so the demo users get the seeded stores.
DEMO_STORE_SCOPES = {"warehouse": ("DHK-SHOP", "CTR-WH"), "cashier": ("DHK-SHOP",)}


def scope_demo_staff(store_ids_by_code: dict[str, object]) -> int:
    """Give the demo warehouse/cashier users their stores (idempotent); returns scopes changed."""
    changed = 0
    for role, codes in DEMO_STORE_SCOPES.items():
        ids = sorted(str(store_ids_by_code[c]) for c in codes if c in store_ids_by_code)
        mobiles = [normalize_mobile(s.mobile) for s in SEED_USERS if s.role == role]
        for scope in StaffScope.objects.filter(role__name=role, user__mobile__in=mobiles):
            if scope.store_ids != ids:
                scope.store_ids = ids
                scope.save(update_fields=["store_ids", "updated_at"])
                changed += 1
    return changed
