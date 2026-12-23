-- Runs after docker/postgres/init/01-roles.sql, on the end-to-end stack's empty volume.
-- Takes away what that file grants for local development only, and replaces its public
-- passwords with this run's own. Roles nothing here logs in as get no password at all.
\getenv owner_password E2E_OWNER_PASSWORD
\getenv receiver_password E2E_RECEIVER_PASSWORD
REVOKE tracker_receiver, tracker_screens, tracker_worker, tracker_cleanup, tracker_readonly FROM tracker_owner;
ALTER ROLE tracker_owner NOCREATEDB PASSWORD :'owner_password';
ALTER ROLE tracker_receiver PASSWORD :'receiver_password';
ALTER ROLE tracker_screens  PASSWORD NULL;
ALTER ROLE tracker_worker   PASSWORD NULL;
ALTER ROLE tracker_cleanup  PASSWORD NULL;
ALTER ROLE tracker_readonly PASSWORD NULL;
