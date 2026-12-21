-- Local development only. Creates the tracker's roles and database on first start.
-- Every password here is fake and public. Never reuse this file or these passwords elsewhere.
-- In production, an admin does the same by hand (the step 10 runbook).
CREATE ROLE tracker_owner    LOGIN PASSWORD 'local-only-owner';
CREATE ROLE tracker_receiver LOGIN PASSWORD 'local-only-receiver';
CREATE ROLE tracker_screens  LOGIN PASSWORD 'local-only-screens';
CREATE ROLE tracker_worker   LOGIN PASSWORD 'local-only-worker';
CREATE ROLE tracker_cleanup  LOGIN PASSWORD 'local-only-cleanup';
CREATE ROLE tracker_readonly LOGIN PASSWORD 'local-only-readonly';
-- Owns the audit tables once `manage.py secure_database` has run. Nobody logs in as it.
CREATE ROLE tracker_audit_owner NOLOGIN;

-- Local only: the test run creates its own databases, and privilege tests act as each role
-- with SET ROLE in a rolled-back transaction. INHERIT FALSE: the owner gains no privileges.
-- There is deliberately no membership in tracker_audit_owner.
ALTER ROLE tracker_owner CREATEDB;
GRANT tracker_receiver, tracker_screens, tracker_worker, tracker_cleanup, tracker_readonly
    TO tracker_owner WITH INHERIT FALSE, SET TRUE;

-- The admin owns the database, so the migration role can't drop it or its schema.
CREATE DATABASE tracker;
\connect tracker
GRANT USAGE, CREATE ON SCHEMA public TO tracker_owner;
REVOKE ALL ON DATABASE tracker FROM PUBLIC;
GRANT CONNECT ON DATABASE tracker
    TO tracker_owner, tracker_receiver, tracker_screens, tracker_worker, tracker_cleanup, tracker_readonly;
