-- Runs once, when the Postgres volume is first created.

-- Read/write role: owns the databases, used by the API, worker and MCP write tools.
CREATE ROLE papertrail_app LOGIN PASSWORD 'papertrail';

-- Read-only role: used only by query_database and Ask. Table grants (SELECT on an
-- explicit list) are issued by the Alembic migrations.
CREATE ROLE papertrail_reader LOGIN PASSWORD 'reader';
ALTER ROLE papertrail_reader SET default_transaction_read_only = on;
ALTER ROLE papertrail_reader SET statement_timeout = '5s';

CREATE DATABASE papertrail OWNER papertrail_app;
CREATE DATABASE papertrail_test OWNER papertrail_app;
CREATE DATABASE papertrail_eval OWNER papertrail_app;

\connect papertrail
CREATE EXTENSION IF NOT EXISTS pg_trgm;
\connect papertrail_test
CREATE EXTENSION IF NOT EXISTS pg_trgm;
\connect papertrail_eval
CREATE EXTENSION IF NOT EXISTS pg_trgm;
