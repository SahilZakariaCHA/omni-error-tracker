"""Who is acting, for the audit log. Set once per request transaction from the logged-in session.

The audit_log insert trigger copies these into the row; the screens role can't write the
actor columns itself. Step 8's middleware calls set_actor from the authenticated Identity
session, never from request input.
"""

ACTOR_SETTINGS = ("tracker.actor_subject", "tracker.actor_name", "tracker.actor_role")


def set_actor(cursor, *, subject: str, name: str, role: str) -> None:
    """Applies until the end of the current transaction only."""
    cursor.execute(
        "SELECT set_config(%s, %s, true), set_config(%s, %s, true), set_config(%s, %s, true)",
        [ACTOR_SETTINGS[0], subject, ACTOR_SETTINGS[1], name, ACTOR_SETTINGS[2], role],
    )
