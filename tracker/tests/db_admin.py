"""Admin chores for the test harness, kept free of model imports so conftest can use them early."""

import psycopg
from psycopg import sql


def hand_back_leftover_database(admin: psycopg.Connection, name: str, owner: str) -> bool:
    """A killed run can leave the test database owned by the admin. Give it back to the
    migration role so pytest-django can drop and recreate it. True if anything changed."""
    row = admin.execute("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = %s", [name]).fetchone()
    if row is None or row[0] == owner:
        return False
    admin.execute(sql.SQL("ALTER DATABASE {} OWNER TO {}").format(sql.Identifier(name), sql.Identifier(owner)))
    return True
