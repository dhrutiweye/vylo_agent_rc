\connect vylo_master
-- =====================================================
-- TE000 Tenant Wiring — local dev environment
-- =====================================================
-- Idempotent: safe to re-run on every initdb.
-- Stable IDs are used so upserts always converge to
-- the same rows.
-- =====================================================

-- =====================================================
-- 1. TENANT ROW
--    tenants.id is VARCHAR(36) so any 36-char string works.
-- =====================================================
INSERT INTO tenants (id, tenant_name, tenant_code, status, plan, retention_days)
VALUES (
    'te000000-0000-0000-0000-000000000000',
    'TE000 Local Dev Tenant',
    'TE000',
    'ACTIVE',
    'enterprise',
    365
)
ON CONFLICT (tenant_code) DO UPDATE
    SET tenant_name    = EXCLUDED.tenant_name,
        status         = EXCLUDED.status,
        plan           = EXCLUDED.plan,
        retention_days = EXCLUDED.retention_days,
        updated_at     = CURRENT_TIMESTAMP,
        deleted        = FALSE;

-- =====================================================
-- 2. TENANT_DATABASES — MongoDB (primary service)
-- =====================================================
-- AudioVerse / voiceLog resolve the tenant via service='primary',
-- db_engine='mongodb'.  For local dev the container is 'mongo:27017'.
-- db_password_secret is stored as a plain string; TenantSecretResolver
-- falls back to treating a non-JSON value as the literal password.
INSERT INTO tenant_databases (
    id, tenant_id, service,
    db_engine, db_host, db_port, db_name,
    db_username, db_password_secret,
    is_default, deleted
)
VALUES (
    'te000db1-0000-0000-0000-000000000000',
    'te000000-0000-0000-0000-000000000000',
    'primary',
    'mongodb', 'mongo', 27017, 'vylo_tenant_te000',
    'vylo', 'vylo',
    TRUE, FALSE
)
ON CONFLICT (tenant_id, service) DO UPDATE
    SET db_engine          = EXCLUDED.db_engine,
        db_host            = EXCLUDED.db_host,
        db_port            = EXCLUDED.db_port,
        db_name            = EXCLUDED.db_name,
        db_username        = EXCLUDED.db_username,
        db_password_secret = EXCLUDED.db_password_secret,
        is_default         = EXCLUDED.is_default,
        updated_at         = CURRENT_TIMESTAMP,
        deleted            = FALSE;

-- =====================================================
-- 3. TENANT_DATABASES — PostgreSQL (postgres service)
-- =====================================================
-- voiceLog may also open a JDBC connection to the tenant shard.
-- For local dev the shared Postgres container handles it.
INSERT INTO tenant_databases (
    id, tenant_id, service,
    db_engine, db_host, db_port, db_name,
    db_username, db_password_secret,
    is_default, deleted
)
VALUES (
    'te000db2-0000-0000-0000-000000000000',
    'te000000-0000-0000-0000-000000000000',
    'postgres',
    'postgresql', 'postgres', 5432, 'vylo_tenant_te000',
    'vylo', 'vylo',
    FALSE, FALSE
)
ON CONFLICT (tenant_id, service) DO UPDATE
    SET db_engine          = EXCLUDED.db_engine,
        db_host            = EXCLUDED.db_host,
        db_port            = EXCLUDED.db_port,
        db_name            = EXCLUDED.db_name,
        db_username        = EXCLUDED.db_username,
        db_password_secret = EXCLUDED.db_password_secret,
        is_default         = EXCLUDED.is_default,
        updated_at         = CURRENT_TIMESTAMP,
        deleted            = FALSE;

-- =====================================================
-- 4. PROFILE — required FK for the TE000 employee row
--    profiles.id is UUID; use a valid fixed UUID.
-- =====================================================
INSERT INTO profiles (id, name, display_name, tenant_code)
VALUES (
    'e0000000-0000-0000-0000-000000000001',
    'te000-default',
    'TE000 Default Profile',
    'TE000'
)
ON CONFLICT (name) DO UPDATE
    SET display_name = EXCLUDED.display_name,
        updated_at   = CURRENT_TIMESTAMP,
        deleted      = FALSE;

-- =====================================================
-- 5. ROLE — required FK for the TE000 employee row
--    roles.id is UUID; use a valid fixed UUID.
-- =====================================================
INSERT INTO roles (id, name, tenant_code)
VALUES (
    'e0000000-0000-0000-0000-000000000002',
    'te000-default',
    'TE000'
)
ON CONFLICT (name) DO UPDATE
    SET updated_at = CURRENT_TIMESTAMP,
        deleted    = FALSE;

-- =====================================================
-- 6. EMPLOYEE — TE000 system employee
-- =====================================================
-- This employee will be referenced by templates.employee_id
-- when the 'auto' template is seeded in a later task.
-- employees.id is UUID; use a valid fixed UUID.
INSERT INTO employees (
    id, name, employee_code, designation,
    join_date, profile_id, role_id,
    tenant_code, deleted
)
VALUES (
    'e0000000-0000-0000-0000-000000000003',
    'TE000 System Employee',
    'TE000-SYS-001',
    'System',
    CURRENT_TIMESTAMP,
    'e0000000-0000-0000-0000-000000000001',
    'e0000000-0000-0000-0000-000000000002',
    'TE000',
    FALSE
)
ON CONFLICT (id) DO UPDATE
    SET name         = EXCLUDED.name,
        designation  = EXCLUDED.designation,
        profile_id   = EXCLUDED.profile_id,
        role_id      = EXCLUDED.role_id,
        tenant_code  = EXCLUDED.tenant_code,
        updated_at   = CURRENT_TIMESTAMP,
        deleted      = FALSE;
