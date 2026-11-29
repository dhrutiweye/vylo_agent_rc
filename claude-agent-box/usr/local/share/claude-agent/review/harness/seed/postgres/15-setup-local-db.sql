\connect vylo_master
-- =====================================================
-- Local Test Database Setup Script for Multiverse
-- =====================================================
-- This script creates all required tables for the multiverse module
-- Run this script on your local PostgreSQL database
-- =====================================================

-- Create database (run this separately if needed)
-- CREATE DATABASE vylo_weye;
-- \c vylo_weye;

-- =====================================================
-- 1. TENANTS TABLE
-- =====================================================
CREATE TABLE IF NOT EXISTS tenants (
    id VARCHAR(36) PRIMARY KEY,
    tenant_name VARCHAR(255) NOT NULL,
    tenant_code VARCHAR(255) NOT NULL UNIQUE,
    status VARCHAR(20) NOT NULL,
    plan VARCHAR(20),
    retention_days INT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN NOT NULL DEFAULT FALSE
);

-- Indexes for tenants table
CREATE INDEX IF NOT EXISTS idx_tenant_status ON tenants(status);
CREATE INDEX IF NOT EXISTS idx_tenant_code ON tenants(tenant_code);
CREATE INDEX IF NOT EXISTS idx_tenant_created ON tenants(created_at);
CREATE INDEX IF NOT EXISTS idx_tenants_deleted ON tenants(deleted);

-- =====================================================
-- 2. TENANT_DATABASES TABLE
-- =====================================================
CREATE TABLE IF NOT EXISTS tenant_databases (
    id VARCHAR(36) PRIMARY KEY,
    tenant_id VARCHAR(36) NOT NULL,
    service VARCHAR(50) NOT NULL DEFAULT 'primary',
    db_engine VARCHAR(20) NOT NULL,
    db_host VARCHAR(255) NOT NULL,
    db_port INT NOT NULL,
    db_name VARCHAR(255) NOT NULL,
    db_username VARCHAR(100) NOT NULL,
    db_password_secret VARCHAR(255) NOT NULL,
    is_default BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN NOT NULL DEFAULT FALSE,
    CONSTRAINT fk_tenant_db_tenant FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE CASCADE,
    CONSTRAINT uk_tenant_service UNIQUE (tenant_id, service)
);

-- Indexes for tenant_databases table
CREATE INDEX IF NOT EXISTS idx_tenant_db_tenant_id ON tenant_databases(tenant_id);
CREATE INDEX IF NOT EXISTS idx_tenant_db_host ON tenant_databases(db_host);
CREATE INDEX IF NOT EXISTS idx_tenant_db_service ON tenant_databases(tenant_id, service);
CREATE INDEX IF NOT EXISTS idx_tenant_databases_deleted ON tenant_databases(deleted);

-- =====================================================
-- 3. MODULES TABLE
-- =====================================================
-- Modules can have many Actions (one-to-many relationship)
CREATE TABLE IF NOT EXISTS modules (
    id VARCHAR(36) PRIMARY KEY,
    name VARCHAR(255),
    bit_index integer,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_modules_deleted ON modules(deleted);
-- idx_modules_code removed: 'code' column not present in modules table DDL above

-- =====================================================
-- 4. ACTIONS TABLE
-- =====================================================
-- Actions have a many-to-one relationship with Module
-- One Module can have many Actions
CREATE TABLE IF NOT EXISTS actions (
    id VARCHAR(36) PRIMARY KEY,
    module_id VARCHAR(36) NOT NULL,
    name VARCHAR(255),
    code VARCHAR(255),
    bit_index VARCHAR(255),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN NOT NULL DEFAULT FALSE,
    CONSTRAINT fk_actions_module FOREIGN KEY (module_id) REFERENCES modules(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_actions_deleted ON actions(deleted);
CREATE INDEX IF NOT EXISTS idx_actions_code ON actions(code);
CREATE INDEX IF NOT EXISTS idx_actions_module_id ON actions(module_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ux_modules_bit_index ON actions(module_id, bit_index);


-- =====================================================
-- COMMENTS FOR DOCUMENTATION
-- =====================================================
COMMENT ON TABLE tenants IS 'Master table storing tenant metadata';
COMMENT ON COLUMN tenants.tenant_code IS 'Unique tenant identifier';
COMMENT ON COLUMN tenants.status IS 'Tenant status: ACTIVE, SUSPENDED, READ_ONLY, MIGRATING, INACTIVE';

COMMENT ON TABLE tenant_databases IS 'Database connection details for tenants';
COMMENT ON COLUMN tenant_databases.service IS 'Service identifier: primary, analytics, logging, etc.';
COMMENT ON COLUMN tenant_databases.db_password_secret IS 'AWS Secrets Manager reference - NEVER store actual passwords';
COMMENT ON COLUMN tenant_databases.is_default IS 'Whether this is the default database for the tenant';

COMMENT ON TABLE modules IS 'Module entities - one module can have many actions';
-- COMMENT ON COLUMN modules.code IS 'Unique module code identifier'; -- removed: 'code' column not present in modules DDL

COMMENT ON TABLE actions IS 'Action entities - many actions belong to one module';
COMMENT ON COLUMN actions.module_id IS 'Foreign key to modules table';
COMMENT ON COLUMN actions.bit_index IS 'Bit index for permission/capability management';

-- =====================================================
-- SAMPLE DATA (Optional - for testing)
-- =====================================================
-- Uncomment below to insert sample test data

/*
-- Sample tenant
INSERT INTO tenants (id, tenant_name, tenant_code, status, plan, retention_days, created_at, updated_at, deleted)
VALUES (
    gen_random_uuid()::VARCHAR,
    'Test Tenant',
    'test-tenant',
    'ACTIVE',
    'enterprise',
    365,
    CURRENT_TIMESTAMP,
    CURRENT_TIMESTAMP,
    FALSE
) ON CONFLICT (tenant_code) DO NOTHING;

-- Sample database for test tenant
INSERT INTO tenant_databases (
    id, tenant_id, service, db_engine, db_host, db_port, 
    db_name, db_username, db_password_secret, is_default,
    created_at, updated_at, deleted
)
SELECT 
    gen_random_uuid()::VARCHAR,
    t.id,
    'primary',
    'postgresql',
    'localhost',
    5432,
    'test_tenant_db',
    'test_user',
    'test-secret-reference',
    TRUE,
    CURRENT_TIMESTAMP,
    CURRENT_TIMESTAMP,
    FALSE
FROM tenants t
WHERE t.tenant_code = 'test-tenant'
ON CONFLICT (tenant_id, service) DO NOTHING;

-- Sample module
INSERT INTO modules (id, name, code, created_at, updated_at, deleted)
VALUES (
    gen_random_uuid()::VARCHAR,
    'User Management',
    'USER_MGMT',
    CURRENT_TIMESTAMP,
    CURRENT_TIMESTAMP,
    FALSE
) ON CONFLICT (code) DO NOTHING;

-- Sample actions for User Management module
INSERT INTO actions (id, module_id, name, code, bit_index, created_at, updated_at, deleted)
SELECT 
    gen_random_uuid()::VARCHAR,
    m.id,
    'Create User',
    'CREATE',
    '0',
    CURRENT_TIMESTAMP,
    CURRENT_TIMESTAMP,
    FALSE
FROM modules m
WHERE m.code = 'USER_MGMT'
ON CONFLICT DO NOTHING;

INSERT INTO actions (id, module_id, name, code, bit_index, created_at, updated_at, deleted)
SELECT 
    gen_random_uuid()::VARCHAR,
    m.id,
    'Update User',
    'UPDATE',
    '1',
    CURRENT_TIMESTAMP,
    CURRENT_TIMESTAMP,
    FALSE
FROM modules m
WHERE m.code = 'USER_MGMT'
ON CONFLICT DO NOTHING;

INSERT INTO actions (id, module_id, name, code, bit_index, created_at, updated_at, deleted)
SELECT 
    gen_random_uuid()::VARCHAR,
    m.id,
    'Delete User',
    'DELETE',
    '2',
    CURRENT_TIMESTAMP,
    CURRENT_TIMESTAMP,
    FALSE
FROM modules m
WHERE m.code = 'USER_MGMT'
ON CONFLICT DO NOTHING;
*/

-- =====================================================
-- VERIFICATION QUERIES
-- =====================================================
-- Run these to verify tables were created:

-- SELECT table_name FROM information_schema.tables 
-- WHERE table_schema = 'public' 
-- AND table_name IN ('tenants', 'tenant_databases', 'modules', 'actions');

-- SELECT COUNT(*) FROM tenants;
-- SELECT COUNT(*) FROM tenant_databases;
-- SELECT COUNT(*) FROM modules;
-- SELECT COUNT(*) FROM actions;

-- Verify relationships
-- SELECT m.name as module_name, COUNT(a.id) as action_count 
-- FROM modules m 
-- LEFT JOIN actions a ON m.id = a.module_id AND a.deleted = false 
-- WHERE m.deleted = false 
-- GROUP BY m.id, m.name;
