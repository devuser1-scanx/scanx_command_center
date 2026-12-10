from __future__ import annotations

import os
from collections.abc import Generator

import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

load_dotenv()

TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg://postgres:admin@localhost:5432/test_db",
    ),
)

os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault(
    "JWT_SECRET_KEY",
    "test-secret-key-that-is-long-enough-for-validation",
)
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("DEBUG", "false")
os.environ.setdefault(
    "AUTH_MAX_FAILED_LOGIN_ATTEMPTS",
    "5",
)
os.environ.setdefault(
    "AUTH_ACCOUNT_LOCK_MINUTES",
    "15",
)
os.environ.setdefault(
    "PASSWORD_RESET_TOKEN_EXPIRE_MINUTES",
    "30",
)

from app.core.security import hash_password  # noqa: E402
from app.db.session import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models.auth import (  # noqa: E402
    CCPermission,
    CCRole,
    CCRolePermission,
    CCUser,
    CCUserRole,
)

test_engine = create_engine(
    TEST_DATABASE_URL,
    pool_pre_ping=True,
)

PERMISSIONS = [
    ("users.view", "users", "View Users"),
    ("users.create", "users", "Create Users"),
    ("users.update", "users", "Update Users"),
    ("users.activate", "users", "Activate Users"),
    ("users.deactivate", "users", "Deactivate Users"),
    ("users.assign_role", "users", "Assign User Roles"),
    ("users.assign_clinic", "users", "Assign User Clinics"),
    ("users.delete", "users", "Delete Users"),
    ("roles.view", "roles", "View Roles"),
    ("roles.manage", "roles", "Manage Roles"),
    ("clinics.view", "clinics", "View Clinics"),
    ("clinics.assign", "clinics", "Assign Clinics"),
    ("patients.search", "patients", "Search Patients"),
    ("patients.view", "patients", "View Patients"),
    ("dashboard.view", "dashboard", "View Dashboard"),
    ("appointments.view", "appointments", "View Appointments"),
    ("appointments.update", "appointments", "Update Appointments"),
    ("messages.view", "messages", "View Messages"),
    ("messages.send", "messages", "Send Messages"),
    ("calls.view", "calls", "View Calls"),
    ("calls.create", "calls", "Create Calls"),
    ("reports.view", "reports", "View Reports"),
    ("reports.manage", "reports", "Manage Reports"),
    ("cases.view", "cases", "View Cases"),
    ("cases.manage", "cases", "Manage Cases"),
    ("tasks.view", "tasks", "View Tasks"),
    ("tasks.manage", "tasks", "Manage Tasks"),
    ("settings.view", "settings", "View Settings"),
    ("settings.manage", "settings", "Manage Settings"),
    ("audit.view", "audit", "View Audit Logs"),
    ("patients.fax", "patients", "Send Patient Faxes"),
    ("patients.mail", "patients", "Send Patient Emails"),
    ("patients.sms", "patients", "Send Patient SMS"),
    ("patients.image_invoice", "patients", "Send Ultrasound Image Invoice"),
    ("patients.image_request", "patients", "Notify Sonographer To Send Images"),
    ("fax_portal.access", "fax_portal", "Access FAX Portal"),
]

# The module permissions each non-admin role holds - mirrors migration 0019
# (Admin holds every permission).
MODULE_PERMISSIONS = {
    "dashboard": ["dashboard.view", "clinics.view"],
    "messages": ["messages.view", "messages.send"],
    "calls": ["calls.view", "calls.create"],
    "reports": ["reports.view", "reports.manage"],
    "patients": [
        "patients.search",
        "patients.view",
        "patients.fax",
        "patients.mail",
        "patients.sms",
        "patients.image_invoice",
        "patients.image_request",
        "appointments.view",
        "appointments.update",
        "clinics.view",
    ],
    "fax_portal": ["fax_portal.access"],
}

ROLE_MODULES = {
    "sales": ["dashboard", "messages", "calls", "reports", "patients", "fax_portal"],
    "sonographer": ["dashboard", "messages", "calls", "reports", "patients"],
}


def ensure_role(
    db: Session,
    *,
    code: str,
    name: str,
) -> CCRole:
    role = db.scalar(select(CCRole).where(CCRole.code == code))

    if role is None:
        role = CCRole(
            code=code,
            name=name,
            description=f"{name} test role.",
            is_system_role=True,
            is_active=True,
        )
        db.add(role)
        db.flush()

    return role


def ensure_permission(
    db: Session,
    *,
    code: str,
    module: str,
    name: str,
) -> CCPermission:
    permission = db.scalar(select(CCPermission).where(CCPermission.code == code))

    if permission is None:
        permission = CCPermission(
            code=code,
            module=module,
            name=name,
            description=f"{name} test permission.",
            is_active=True,
        )
        db.add(permission)
        db.flush()

    return permission


def ensure_role_permission(
    db: Session,
    *,
    role: CCRole,
    permission: CCPermission,
) -> None:
    mapping = db.scalar(
        select(CCRolePermission).where(
            CCRolePermission.role_id == role.id,
            CCRolePermission.permission_id == permission.id,
        )
    )

    if mapping is None:
        db.add(
            CCRolePermission(
                role_id=role.id,
                permission_id=permission.id,
            )
        )


def seed_auth_catalog(
    db: Session,
) -> None:
    admin_role = ensure_role(
        db,
        code="admin",
        name="Admin",
    )

    roles = {
        "sonographer": ensure_role(
            db,
            code="sonographer",
            name="Sonographer",
        ),
        "sales": ensure_role(
            db,
            code="sales",
            name="Sales Agent",
        ),
    }

    permission_map: dict[
        str,
        CCPermission,
    ] = {}

    for code, module, name in PERMISSIONS:
        permission = ensure_permission(
            db,
            code=code,
            module=module,
            name=name,
        )

        permission_map[code] = permission

        ensure_role_permission(
            db,
            role=admin_role,
            permission=permission,
        )

    for role_code, modules in ROLE_MODULES.items():
        # A set: clinics.view belongs to more than one module, and the session
        # does not autoflush, so a repeat would queue a duplicate row.
        codes = {code for module in modules for code in MODULE_PERMISSIONS[module]}

        for code in sorted(codes):
            ensure_role_permission(
                db,
                role=roles[role_code],
                permission=permission_map[code],
            )

    db.flush()


def create_test_user(
    db: Session,
    *,
    email: str,
    password: str,
    role_code: str,
    first_name: str = "Test",
    last_name: str = "User",
    is_active: bool = True,
    must_change_password: bool = False,
) -> CCUser:
    role = db.scalar(select(CCRole).where(CCRole.code == role_code))

    if role is None:
        raise RuntimeError(f"Required test role '{role_code}' does not exist.")

    user = CCUser(
        email=email.strip().lower(),
        first_name=first_name,
        last_name=last_name,
        phone=None,
        password_hash=hash_password(password),
        is_active=is_active,
        must_change_password=must_change_password,
        failed_login_attempts=0,
    )

    db.add(user)
    db.flush()

    db.add(
        CCUserRole(
            user_id=user.id,
            role_id=role.id,
        )
    )

    db.flush()

    return user


@pytest.fixture(
    scope="session",
    autouse=True,
)
def verify_test_database() -> Generator[
    None,
    None,
    None,
]:
    database_url = TEST_DATABASE_URL.lower()

    if "test" not in database_url:
        raise RuntimeError(
            "Tests must run against a database "
            "whose URL contains 'test'. "
            "Set TEST_DATABASE_URL to a "
            "dedicated test database."
        )

    yield


@pytest.fixture
def db_connection() -> Generator[
    Connection,
    None,
    None,
]:
    connection = test_engine.connect()
    transaction = connection.begin()

    try:
        yield connection
    finally:
        if transaction.is_active:
            transaction.rollback()

        connection.close()


@pytest.fixture
def db_session(
    db_connection: Connection,
) -> Generator[
    Session,
    None,
    None,
]:
    session = Session(
        bind=db_connection,
        autoflush=False,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    seed_auth_catalog(session)
    session.commit()

    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def no_report_cache_warmup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Starting the app lists the real reports bucket in the background to warm
    its cache; every TestClient would do that against Google Cloud Storage."""
    monkeypatch.setattr("app.main.list_report_groups", lambda: [])


@pytest.fixture
def client(
    db_session: Session,
) -> Generator[
    TestClient,
    None,
    None,
]:
    def override_get_db() -> Generator[
        Session,
        None,
        None,
    ]:
        yield db_session

    app.dependency_overrides[get_db] = override_get_db

    try:
        # base_url must be https:// so the test transport's cookie jar
        # actually resends the Secure-flagged refresh/CSRF cookies on
        # subsequent requests - matching real deployment (Cloud Run is
        # HTTPS-only) rather than weakening the Secure flag for tests.
        with TestClient(app, base_url="https://testserver") as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def admin_password() -> str:
    return "AdminPassword@123"


@pytest.fixture
def sales_password() -> str:
    return "SalesAgentPass@123"


@pytest.fixture
def sonographer_password() -> str:
    return "Sonographer@123"


@pytest.fixture
def admin_user(
    db_session: Session,
    admin_password: str,
) -> CCUser:
    user = create_test_user(
        db_session,
        email="admin@example.com",
        password=admin_password,
        role_code="admin",
        first_name="Admin",
        last_name="User",
    )

    db_session.commit()

    return user


@pytest.fixture
def sonographer_user(
    db_session: Session,
    sonographer_password: str,
) -> CCUser:
    user = create_test_user(
        db_session,
        email="sonographer@example.com",
        password=sonographer_password,
        role_code="sonographer",
        first_name="Sono",
        last_name="Grapher",
    )

    db_session.commit()

    return user


@pytest.fixture
def sales_user(
    db_session: Session,
    sales_password: str,
) -> CCUser:
    user = create_test_user(
        db_session,
        email="sales@example.com",
        password=sales_password,
        role_code="sales",
        first_name="Sales",
        last_name="Agent",
    )

    db_session.commit()

    return user


@pytest.fixture
def admin_tokens(
    client: TestClient,
    admin_user: CCUser,
    admin_password: str,
) -> dict[str, str]:
    response = client.post(
        "/auth/login",
        json={
            "email": admin_user.email,
            "password": admin_password,
        },
    )

    assert response.status_code == 200

    payload = response.json()

    # The refresh token is no longer in the body - it's set as an
    # HttpOnly cookie on `client` directly, available to any later
    # request made through the same TestClient instance.
    return {
        "access_token": payload["access_token"],
    }


@pytest.fixture
def admin_auth_headers(
    admin_tokens: dict[str, str],
) -> dict[str, str]:
    return {"Authorization": (f"Bearer {admin_tokens['access_token']}")}


@pytest.fixture
def sonographer_tokens(
    client: TestClient,
    sonographer_user: CCUser,
    sonographer_password: str,
) -> dict[str, str]:
    response = client.post(
        "/auth/login",
        json={
            "email": sonographer_user.email,
            "password": sonographer_password,
        },
    )

    assert response.status_code == 200

    payload = response.json()

    return {
        "access_token": payload["access_token"],
    }


@pytest.fixture
def sonographer_auth_headers(
    sonographer_tokens: dict[str, str],
) -> dict[str, str]:
    return {"Authorization": (f"Bearer {sonographer_tokens['access_token']}")}
