-- Local development only. Creates the tracker's roles and database on first start.
-- Every password here is fake. In production, ops create the roles (step 10 runbook).
CREATE ROLE tracker_owner    LOGIN CREATEDB PASSWORD 'local-only-owner';
CREATE ROLE tracker_receiver LOGIN PASSWORD 'local-only-receiver';
CREATE ROLE tracker_screens  LOGIN PASSWORD 'local-only-screens';
CREATE ROLE tracker_worker   LOGIN PASSWORD 'local-only-worker';
CREATE ROLE tracker_cleanup  LOGIN PASSWORD 'local-only-cleanup';
CREATE ROLE tracker_readonly LOGIN PASSWORD 'local-only-readonly';
CREATE DATABASE tracker OWNER tracker_owner;

-- Local only: lets tests act as each role with SET ROLE inside a rolled-back transaction.
-- INHERIT FALSE, so the owner gains none of their privileges by default.
GRANT tracker_receiver, tracker_screens, tracker_worker, tracker_cleanup, tracker_readonly
    TO tracker_owner WITH INHERIT FALSE, SET TRUE;
