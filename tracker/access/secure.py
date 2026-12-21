"""The admin step run after every `migrate`: what the migration role must not be able to undo.

- The audit tables and their trigger functions move to a NOLOGIN owner. The migration
  role then can't drop or disable the triggers, replace the functions or drop the tables.
- Only the tracker's roles may connect to the database, and nobody may create temp tables.
- The migration role keeps CREATE on schema public, so later migrations still run.

It needs an admin connection because the database must be owned by the admin, not by the
migration role: a schema or database owner could otherwise drop the audit tables along with
everything else. A superuser works. A non-superuser admin (a hosted database's admin role)
also needs membership in both the migration role and the audit owner, because
`ALTER ... OWNER` requires it; that setup is part of the step 10 runbook and isn't tested here.

Before changing anything it checks every assumption the protection rests on, and refuses
with all the problems listed if any fails.
"""

import psycopg
from psycopg import sql

AUDIT_TABLES = ("audit_log", "audit_exports")
AUDIT_FUNCTIONS = ("audit_append_only()", "audit_actor_from_session()")


class SecureDatabaseError(RuntimeError):
    pass


ROLE_SQL = "SELECT rolcanlogin, rolsuper, rolcreaterole FROM pg_roles WHERE rolname = %s"


def premise_problems(admin: psycopg.Connection, *, owner: str, roles: list[str], audit_owner: str) -> list[str]:
    """Everything that would make the audit protection hollow. Empty when it's safe to go on."""
    problems = []
    db_owner, schema_owner = admin.execute(
        """SELECT pg_get_userbyid(d.datdba), pg_get_userbyid(n.nspowner)
             FROM pg_database d, pg_namespace n
            WHERE d.datname = current_database() AND n.nspname = 'public'"""
    ).fetchone()
    if db_owner == owner:
        problems.append(f"The database is owned by the migration role {owner}; make an admin role its owner.")
    if schema_owner not in ("pg_database_owner", db_owner):
        problems.append(f"Schema public is owned by {schema_owner}, not by the database owner.")
    if audit_owner == owner or audit_owner in roles:
        problems.append("The audit owner must be its own role, not the migration role or an app role.")
    audit = admin.execute(ROLE_SQL, [audit_owner]).fetchone()
    if audit is None:
        problems.append(f"The audit owner role {audit_owner} doesn't exist.")
    elif audit[0]:
        problems.append(f"The audit owner {audit_owner} can log in; it must be NOLOGIN.")
    migrator = admin.execute(ROLE_SQL, [owner]).fetchone()
    if migrator is None:
        problems.append(f"The migration role {owner} doesn't exist.")
    elif migrator[1] or migrator[2]:
        problems.append(f"The migration role {owner} is a superuser or can create roles.")
    if audit is not None and migrator is not None and audit_owner != owner:
        for login in [owner, *roles]:
            reach = admin.execute(
                "SELECT pg_has_role(%s, %s, 'MEMBER') OR pg_has_role(%s, %s, 'SET')",
                [login, audit_owner, login, audit_owner],
            ).fetchone()[0]
            if reach:
                problems.append(f"{login} is a member of the audit owner {audit_owner}; revoke it.")
    return problems


def secure_database(admin: psycopg.Connection, *, owner: str, roles: list[str], audit_owner: str) -> None:
    """Idempotent. `admin` is connected to the tracker database itself."""
    with admin.transaction():
        problems = premise_problems(admin, owner=owner, roles=roles, audit_owner=audit_owner)
        if problems:
            raise SecureDatabaseError("Not secured: " + " ".join(problems))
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
