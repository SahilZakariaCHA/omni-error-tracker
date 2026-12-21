"""The admin step run after every `migrate`: what the migration role must not be able to undo.

- The audit tables and their trigger functions move to a NOLOGIN owner. The migration
  role then can't drop or disable the triggers, replace the functions or drop the tables.
- Only the tracker's roles may connect to the database, and nobody may create temp tables.
- The migration role keeps CREATE on schema public, so later migrations still run.

It needs an admin connection (a superuser, or the host's admin role) because the database
must be owned by the admin, not by the migration role: a schema or database owner could
otherwise drop the audit tables along with everything else.
"""

import psycopg
from psycopg import sql

AUDIT_TABLES = ("audit_log", "audit_exports")
AUDIT_FUNCTIONS = ("audit_append_only()", "audit_actor_from_session()")


class SecureDatabaseError(RuntimeError):
    pass


def secure_database(admin: psycopg.Connection, *, owner: str, roles: list[str], audit_owner: str) -> None:
    """Idempotent. `admin` is connected to the tracker database itself."""
    with admin.transaction():
        db_owner = admin.execute(
            "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()"
        ).fetchone()[0]
        if db_owner == owner:
            raise SecureDatabaseError(
                f"The database is owned by the migration role {owner}; make an admin role its owner first."
            )
        database = sql.Identifier(admin.execute("SELECT current_database()").fetchone()[0])
        logins = sql.SQL(", ").join(sql.Identifier(name) for name in [owner, *roles])
        admin.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(sql.Identifier(owner)))
        admin.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(database))
        admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, logins))
        for table in AUDIT_TABLES:
            admin.execute(sql.SQL("ALTER TABLE {} OWNER TO {}").format(sql.Identifier(table),
                                                                       sql.Identifier(audit_owner)))
        for function in AUDIT_FUNCTIONS:
            admin.execute(sql.SQL("ALTER FUNCTION {} OWNER TO {}").format(sql.SQL(function),
                                                                          sql.Identifier(audit_owner)))
