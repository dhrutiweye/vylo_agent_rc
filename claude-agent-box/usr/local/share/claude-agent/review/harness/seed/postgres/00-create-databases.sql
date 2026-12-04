-- Runs once on an empty pg_data volume (docker-entrypoint-initdb.d).
CREATE DATABASE stt_pipeline;
CREATE DATABASE vylo_master;
CREATE DATABASE vylo_tenant_te000;
-- Ask Vylo v2's control plane (threads, messages, runs, checkpoints, audit). Its OWN
-- database: it must never share storage with tenant data (D-D). Deliberately not the
-- pre-existing `langgraph_askvylo`, which holds the superseded apps/ask-vylo
-- prototype's langgraph-api schema and defines `checkpoints` too.
CREATE DATABASE vylo_chat;

-- stt expects its own role/creds (matches stt-platform compose defaults).
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'sttuser') THEN
    CREATE ROLE sttuser LOGIN PASSWORD 'sttpassword';
  END IF;
END $$;
GRANT ALL PRIVILEGES ON DATABASE stt_pipeline TO sttuser;
-- Allow sttuser to create objects in the public schema (required for alembic migrations).
\connect stt_pipeline
GRANT ALL ON SCHEMA public TO sttuser;
