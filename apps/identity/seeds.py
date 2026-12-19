"""Demo data for local development: one customer pair and one staff user per role.

Everything goes through the identity services, so the seeded users get the same hashing,
phone normalisation and audit rows as real registrations. Seeding is idempotent: a user whose
(normalised) mobile already exists is left untouched.

Each module adds its own seeder next to its code (catalog products, stock levels, ...);
`seed_dev_data` calls them in dependency order, through each module's `contracts`.

`seed_demo_people` adds the richer demo cast: more customers (verified / unverified / no email /
suspended) with saved addresses and measurement profiles, and a second staff user for every role.
Everything is keyed by a deterministic mobile and a `demo-...@example.test` email, so a re-run
creates nothing new. Dev only; the password is `DEFAULT_PASSWORD`.
"""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from apps.identity import addresses, credentials, measurements, services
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


# --- the richer demo cast ---------------------------------------------------------------------

# Legacy seed users are addressed by role (staff) or "customer1" / "customer2".
LEGACY_KEYS = {
    s.mobile: (s.role if s.role != "customer" else s.label.lower().replace(" ", ""))
    for s in SEED_USERS
}


@dataclass(frozen=True)
class DemoPerson:
    key: str
    mobile: str
    name: str
    role: str = "customer"  # "customer" or a staff role
    email: str | None = None
    verified: bool = False  # email verified (customers only; staff are left as registered)
    suspended: bool = False
    stores: tuple[str, ...] = ()  # staff: store codes the scope covers (empty = every store)


DEMO_PEOPLE: tuple[DemoPerson, ...] = (
    DemoPerson("manager2", "01700000011", "Shirin Akter", "manager", "demo-manager2@example.test"),
    DemoPerson("finance2", "01700000013", "Abdul Karim", "finance", "demo-finance2@example.test"),
    DemoPerson("support2", "01700000014", "Mitali Das", "support", "demo-support2@example.test"),
    DemoPerson(
        "warehouse2",
        "01700000015",
        "Rubel Mia",
        "warehouse",
        "demo-warehouse2@example.test",
        stores=("CTR-WH", "CTG-SHOP"),
    ),
    DemoPerson(
        "cashier2",
        "01700000016",
        "Sumi Khatun",
        "cashier",
        "demo-cashier2@example.test",
        stores=("CTG-SHOP",),
    ),
    DemoPerson(
        "cashier3",
        "01700000017",
        "Nayeem Hasan",
        "cashier",
        "demo-cashier3@example.test",
        stores=("DHK-POP",),
    ),
    DemoPerson(
        "c01", "01711100001", "Tahmina Akter", email="demo-tahmina@example.test", verified=True
    ),
    DemoPerson("c02", "01711100002", "Rafiq Hasan", email="demo-rafiq@example.test", verified=True),
    DemoPerson(
        "c03", "01711100003", "Nusrat Jahan", email="demo-nusrat@example.test", verified=True
    ),
    DemoPerson("c04", "01711100004", "Sabbir Ahmed", email="demo-sabbir@example.test"),
    DemoPerson(
        "c05", "01711100005", "Farzana Yasmin", email="demo-farzana@example.test", verified=True
    ),
    DemoPerson("c06", "01711100006", "Imran Khan"),
    DemoPerson("c07", "01711100007", "Mitu Rahman", email="demo-mitu@example.test", verified=True),
    DemoPerson("c08", "01711100008", "Arif Chowdhury", email="demo-arif@example.test"),
    DemoPerson(
        "c09", "01711100009", "Sharmin Sultana", email="demo-sharmin@example.test", verified=True
    ),
    DemoPerson("c10", "01711100010", "Kamal Uddin"),
    DemoPerson("c11", "01711100011", "Lipi Begum", email="demo-lipi@example.test", verified=True),
    DemoPerson("c12", "01711100012", "Tanvir Hossain", email="demo-tanvir@example.test"),
    DemoPerson(
        "c13", "01711100013", "Rumana Islam", email="demo-rumana@example.test", verified=True
    ),
    DemoPerson("c14", "01711100014", "Jahid Alam", email="demo-jahid@example.test", suspended=True),
)

# (district, city, line1, postal) cycled over the customers; phones reuse the customer's mobile.
PLACES = (
    ("Dhaka", "Dhaka", "House 12, Road 5, Dhanmondi", "1205"),
    ("Dhaka", "Dhaka", "Flat 4B, 22 Gulshan Avenue", "1212"),
    ("Dhaka", "Dhaka", "45 Mirpur Road, Pallabi", "1216"),
    ("Chattogram", "Chattogram", "18 Agrabad Commercial Area", "4100"),
    ("Sylhet", "Sylhet", "7 Zindabazar Main Road", "3100"),
    ("Rajshahi", "Rajshahi", "31 Shaheb Bazar", "6100"),
    ("Khulna", "Khulna", "9 KDA Avenue", "9100"),
    ("Gazipur", "Gazipur", "Chandona Chowrasta", "1700"),
)
PROFILES = (
    ("Everyday fit", {"chest": "88.0", "waist": "70.0", "hip": "94.0", "length": "100.0"}),
    (
        "Occasion wear",
        {
            "chest": "90.0",
            "waist": "72.0",
            "hip": "96.0",
            "shoulder": "38.0",
            "sleeve": "58.0",
            "length": "110.0",
            "neck": "35.0",
        },
    ),
    ("Kurti fit", {"chest": "92.0", "waist": "76.0", "hip": "98.0", "length": "95.0"}),
)


def _all_people() -> list[DemoPerson]:
    legacy = [
        DemoPerson(LEGACY_KEYS[s.mobile], s.mobile, s.label, s.role, s.email) for s in SEED_USERS
    ]
    return legacy + list(DEMO_PEOPLE)


def _verify(user) -> None:
    raw = credentials.issue(
        user, credentials.Purpose.VERIFY_EMAIL, credentials.VERIFY_TTL, user.email
    )
    if raw:
        services.verify_email(raw)


def seed_demo_people(
    store_ids_by_code: dict[str, UUID], password: str = DEFAULT_PASSWORD
) -> dict[str, int]:
    made = dict.fromkeys(("users", "staff_scopes", "addresses", "measurement_profiles"), 0)
    all_stores = [str(v) for v in store_ids_by_code.values()]
    for person in _all_people():
        mobile = normalize_mobile(person.mobile)
        user = User.objects.filter(mobile=mobile).first()
        if user is None:
            user = services.register_customer(person.mobile, password, email=person.email)
            made["users"] += 1
            if person.role != "customer":
                codes = person.stores or tuple(store_ids_by_code)
                stores = [str(store_ids_by_code[c]) for c in codes if c in store_ids_by_code]
                services.assign_staff_role(
                    user,
                    person.role,
                    stores if person.role in ("warehouse", "cashier") else all_stores,
                )
                made["staff_scopes"] += 1
            if person.suspended:
                services.suspend_user(user)
        if not user.name:
            services.update_profile(user, name=person.name)
        if person.verified and user.email and user.email_verified_at is None:
            _verify(user)
        if person.role == "customer" and person.key.startswith(("c", "customer")):
            made["addresses"] += _seed_addresses(user, person)
            made["measurement_profiles"] += _seed_profiles(user, person)
    return made


def _index(person: DemoPerson) -> int:
    digits = "".join(ch for ch in person.key if ch.isdigit())
    return int(digits or 0)


def _seed_addresses(user, person: DemoPerson) -> int:
    if addresses.list_for(user):
        return 0
    n = _index(person)
    home = PLACES[n % len(PLACES)]
    other = PLACES[(n + 3) % len(PLACES)]
    rows = [("Home", home, True)] + ([("Office", other, False)] if n % 2 == 0 else [])
    for label, (district, city, line1, postal), default in rows:
        addresses.create(
            user,
            {
                "label": label,
                "recipient_name": user.name or person.name,
                "phone": user.mobile,
                "line1": line1,
                "city": city,
                "district": district,
                "postal_code": postal,
                "is_default": default,
            },
        )
    return len(rows)


def _seed_profiles(user, person: DemoPerson) -> int:
    if measurements.list_for(user):
        return 0
    n = _index(person)
    if n % 3 == 0 and n != 0:
        return 0  # not every customer has a profile
    picks = PROFILES[: 1 + n % 3]
    for name, values in picks:
        measurements.create(
            user,
            {
                "name": name,
                "unit": "cm",
                **{k: Decimal(v) for k, v in values.items()},
                "notes": "Demo profile.",
            },
        )
    return len(picks)


def demo_account_ids() -> dict[str, UUID]:
    """Account id by demo key ("admin", "manager", ..., "customer1", "c01", ...)."""
    out: dict[str, UUID] = {}
    for person in _all_people():
        user = User.objects.filter(mobile=normalize_mobile(person.mobile)).first()
        if user is not None:
            out[person.key] = user.id
    return out
