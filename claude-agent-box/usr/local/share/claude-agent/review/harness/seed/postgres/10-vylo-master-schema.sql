\connect vylo_master
-- =====================================================
-- HEIMDALL MODULE - RECOMMENDED INDICES (by query usage)
-- =====================================================
--
-- identities:     idx_identities_email                    → findByEmail (login, admin onboard)
-- personas:       idx_personas_identity_id               → findByIdentityId (list personas)
-- personas:       idx_personas_identity_id_type          → findByIdentityIdAndType (login, admin)
-- profiles:       idx_profiles_name (UNIQUE)              → find by name / unique
-- profile_action_map: idx_profile_action_map_profile_id  → Profile actionMappings (OneToMany)
-- roles:          idx_roles_name (UNIQUE)                → find by name / unique
-- roles:          idx_roles_reports_to_role_id (UNIQUE, partial) → ladder format: one child per parent
-- scopes:         idx_scopes_type                        → findAllByType
-- scopes:         idx_scopes_type_value (UNIQUE)          → findByTypeAndValue (exact lookup)
-- employees:      idx_employees_name                     → list/search ORDER BY name, pagination
-- employees:      idx_employees_persona_id                → findByPersonaId (login → employee)
-- employees:      idx_employees_primary_scope_id         → findByPrimaryScope (filter by primary scope)
-- devices:        idx_devices_serial_number_unique       → UNIQUE serial_number; findBySerialNumber
-- devices:        idx_devices_identifier_type_value_unique → UNIQUE (identifier_type, identifier_value)
-- devices:        idx_devices_persona_id                 → Device.persona owner lookup
-- devices:        idx_devices_identifier_value           → findByIdentifierValue
-- employee_hierarchy: idx_employee_hierarchy_employee_id        → by employee (tree, attach/detach)
-- employee_hierarchy: idx_employee_hierarchy_descendant_employee_id → by descendant
-- employee_hierarchy: idx_employee_hierarchy_employee_id_level   → findByEmployeeIdAndLevel
-- employee_scope_map: idx_employee_scope_map_employee_id  → join Employee.scopeList
-- employee_scope_map: idx_employee_scope_map_scope_id     → reverse lookup
-- identity_providers: idx_identity_providers_provider_subject (UNIQUE) → findByProviderAndProviderSubject (login)
-- refresh_tokens: idx_refresh_tokens_token_hash           → findByTokenHash (refresh)
-- refresh_tokens: idx_refresh_tokens_identity_id         → findByIdentityIdAndRevokedFalse
-- refresh_tokens: idx_refresh_tokens_persona_id          → findByPersonaId
-- employee_counts: idx_employee_counts_entity (UNIQUE)   → findByEntityTypeAndEntityValue, list by type
-- alert_configurations: idx_alert_configurations_alert_name (UNIQUE) → findByAlertName (unique lookup)
-- alert_configurations: idx_alert_configurations_is_active → findByIsActive (list active configs)
-- alert_configurations: idx_alert_configurations_metric_key → findByMetricKey (group by metric)
-- alert_configurations: idx_alert_configurations_business_impact → findByBusinessImpact (filter by impact)
-- alert_config_scope_map: idx_alert_config_scope_map_alert_config_id → join AlertConfiguration.scopeList
-- alert_config_scope_map: idx_alert_config_scope_map_scope_id → reverse lookup
-- alertConfig_employee_map: idx_alertConfig_employee_map_alertConfig_id → join AlertConfiguration.targetEmployees
-- alertConfig_employee_map: idx_alertConfig_employee_map_employee_id → reverse lookup
--
-- =====================================================
-- DROP TABLE STATEMENTS (in reverse dependency order)
-- =====================================================

DROP TABLE IF EXISTS employee_scope_map CASCADE;
DROP TABLE IF EXISTS identity_providers CASCADE;
DROP TABLE IF EXISTS refresh_tokens CASCADE;
DROP TABLE IF EXISTS employee_counts CASCADE;
DROP TABLE IF EXISTS employee_hierarchy CASCADE;
DROP TABLE IF EXISTS profile_action_map CASCADE;
DROP TABLE IF EXISTS alert_config_scope_map CASCADE;
DROP TABLE IF EXISTS alertConfig_employee_map CASCADE;
DROP TABLE IF EXISTS alert_configurations CASCADE;
DROP TABLE IF EXISTS devices CASCADE;
DROP TABLE IF EXISTS users CASCADE;
DROP TABLE IF EXISTS employees CASCADE;
DROP TABLE IF EXISTS personas CASCADE;
DROP TABLE IF EXISTS identities CASCADE;
DROP TABLE IF EXISTS profiles CASCADE;
DROP TABLE IF EXISTS roles CASCADE;
DROP TABLE IF EXISTS scopes CASCADE;

-- =====================================================
-- CREATE TABLE STATEMENTS
-- =====================================================

-- Table: identities
CREATE TABLE identities (
    id UUID NOT NULL PRIMARY KEY,
    email VARCHAR(255) NOT NULL UNIQUE,
    phone_no VARCHAR(255) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    status VARCHAR(50) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL
);

CREATE INDEX idx_identities_email ON identities(email);

-- Table: personas
CREATE TABLE personas (
    id UUID NOT NULL PRIMARY KEY,
    identity_id UUID,
    type VARCHAR(50) NOT NULL,
    status VARCHAR(50) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL,
    FOREIGN KEY (identity_id) REFERENCES identities(id)
);

CREATE INDEX idx_personas_identity_id ON personas(identity_id);
CREATE INDEX idx_personas_identity_id_type ON personas(identity_id, type);

-- Table: users (B2C individual users)
CREATE TABLE users (
    id UUID NOT NULL PRIMARY KEY,
    persona_id UUID,
    email VARCHAR(255) NOT NULL UNIQUE,
    name VARCHAR(255),
    phone_number VARCHAR(255),
    user_code VARCHAR(255) UNIQUE,
    template_code VARCHAR(64) NOT NULL DEFAULT 'auto',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL,
    FOREIGN KEY (persona_id) REFERENCES personas(id)
);

CREATE UNIQUE INDEX idx_users_email ON users(email);
CREATE UNIQUE INDEX idx_users_user_code ON users(user_code) WHERE user_code IS NOT NULL;
CREATE INDEX idx_users_persona_id ON users(persona_id);

-- Table: profiles
CREATE TABLE profiles (
    id UUID NOT NULL PRIMARY KEY,
    name VARCHAR(255) NOT NULL UNIQUE,
    display_name VARCHAR(255) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL
);

CREATE UNIQUE INDEX idx_profiles_name ON profiles(name);

-- Table: profile_action_map
CREATE TABLE profile_action_map (
    id UUID NOT NULL PRIMARY KEY,
    profile_id UUID NOT NULL,
    action_id VARCHAR(255) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL,
    FOREIGN KEY (profile_id) REFERENCES profiles(id)
);

CREATE INDEX idx_profile_action_map_profile_id ON profile_action_map(profile_id);

-- Table: roles
CREATE TABLE roles (
    id UUID NOT NULL PRIMARY KEY,
    name VARCHAR(255) NOT NULL UNIQUE,
    reports_to_role_id UUID,
    metadata JSONB,
    description TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL,
    FOREIGN KEY (reports_to_role_id) REFERENCES roles(id)
);

CREATE UNIQUE INDEX idx_roles_name ON roles(name);
CREATE UNIQUE INDEX idx_roles_reports_to_role_id ON roles(reports_to_role_id) WHERE reports_to_role_id IS NOT NULL AND deleted = FALSE;

-- Table: scopes
CREATE TABLE scopes (
    id UUID NOT NULL PRIMARY KEY,
    type VARCHAR(255) NOT NULL,
    value VARCHAR(255) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL
);

CREATE INDEX idx_scopes_type ON scopes(type);
CREATE UNIQUE INDEX idx_scopes_type_value ON scopes(type, value);

-- Table: employees
CREATE TABLE employees (
    id UUID NOT NULL PRIMARY KEY,
    persona_id UUID,
    name VARCHAR(255) NOT NULL,
    employee_code VARCHAR(255) NOT NULL,
    department VARCHAR(255),
    designation VARCHAR(255) NOT NULL,
    join_date TIMESTAMP NOT NULL,
    exit_date TIMESTAMP,
    metadata JSONB,
    reports_to_user_id UUID,
    profile_id UUID NOT NULL,
    role_id UUID NOT NULL,
    primary_scope_id UUID,
    updated_by VARCHAR(255),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL,
    FOREIGN KEY (persona_id) REFERENCES personas(id),
    FOREIGN KEY (reports_to_user_id) REFERENCES employees(id),
    FOREIGN KEY (profile_id) REFERENCES profiles(id),
    FOREIGN KEY (role_id) REFERENCES roles(id),
    FOREIGN KEY (primary_scope_id) REFERENCES scopes(id)
);

CREATE INDEX idx_employees_name ON employees(name);
CREATE INDEX idx_employees_persona_id ON employees(persona_id);
CREATE INDEX idx_employees_primary_scope_id ON employees(primary_scope_id);

-- Table: devices
CREATE TABLE devices (
    id UUID NOT NULL PRIMARY KEY,
    serial_number VARCHAR(255) NOT NULL,
    identifier_type VARCHAR(50) NOT NULL,
    identifier_value VARCHAR(255) NOT NULL,
    device_family VARCHAR(50) NOT NULL,
    status VARCHAR(50) NOT NULL,
    persona_id UUID,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL,
    FOREIGN KEY (persona_id) REFERENCES personas(id)
);

CREATE UNIQUE INDEX idx_devices_serial_number_unique ON devices(serial_number);
CREATE UNIQUE INDEX idx_devices_identifier_type_value_unique ON devices(identifier_type, identifier_value);
CREATE INDEX idx_devices_persona_id ON devices(persona_id);
CREATE INDEX idx_devices_identifier_value ON devices(identifier_value);

-- Table: employee_hierarchy
CREATE TABLE employee_hierarchy (
    id UUID NOT NULL PRIMARY KEY,
    employee_id UUID,
    descendant_employee_id UUID,
    level INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL,
    FOREIGN KEY (employee_id) REFERENCES employees(id),
    FOREIGN KEY (descendant_employee_id) REFERENCES employees(id)
);

CREATE INDEX idx_employee_hierarchy_employee_id ON employee_hierarchy(employee_id);
CREATE INDEX idx_employee_hierarchy_descendant_employee_id ON employee_hierarchy(descendant_employee_id);
CREATE INDEX idx_employee_hierarchy_employee_id_level ON employee_hierarchy(employee_id, level);

-- Table: employee_scope_map (Join Table)
CREATE TABLE employee_scope_map (
    employee_id UUID NOT NULL,
    scope_id UUID NOT NULL,
    PRIMARY KEY (employee_id, scope_id),
    FOREIGN KEY (employee_id) REFERENCES employees(id),
    FOREIGN KEY (scope_id) REFERENCES scopes(id)
);

CREATE INDEX idx_employee_scope_map_employee_id ON employee_scope_map(employee_id);
CREATE INDEX idx_employee_scope_map_scope_id ON employee_scope_map(scope_id);

-- Table: identity_providers (links OAuth provider subject IDs to identities)
CREATE TABLE identity_providers (
    id UUID NOT NULL PRIMARY KEY,
    identity_id UUID NOT NULL,
    provider VARCHAR(50) NOT NULL,
    provider_subject VARCHAR(255) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL,
    FOREIGN KEY (identity_id) REFERENCES identities(id)
);

CREATE UNIQUE INDEX idx_identity_providers_provider_subject ON identity_providers(provider, provider_subject);

-- Table: refresh_tokens
CREATE TABLE refresh_tokens (
    id UUID NOT NULL PRIMARY KEY,
    identity_id UUID,
    persona_id UUID,
    token_hash VARCHAR(255),
    issued_at TIMESTAMP,
    expires_at TIMESTAMP,
    revoked BOOLEAN,
    revoked_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL,
    FOREIGN KEY (identity_id) REFERENCES identities(id),
    FOREIGN KEY (persona_id) REFERENCES personas(id)
);

CREATE INDEX idx_refresh_tokens_identity_id ON refresh_tokens(identity_id);
CREATE INDEX idx_refresh_tokens_persona_id ON refresh_tokens(persona_id);
CREATE INDEX idx_refresh_tokens_token_hash ON refresh_tokens(token_hash);

-- Table: employee_counts (denormalized count per entity type for profiles, roles, scopes, etc.)
CREATE TABLE employee_counts (
    id UUID NOT NULL PRIMARY KEY,
    count INTEGER NOT NULL,
    entity_type VARCHAR(50) NOT NULL,
    entity_value VARCHAR(255) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL
);

CREATE UNIQUE INDEX idx_employee_counts_entity ON employee_counts(entity_type, entity_value);

-- Table: alert_configurations
CREATE TABLE alert_configurations (
    id UUID NOT NULL PRIMARY KEY,
    alert_name VARCHAR(255) NOT NULL UNIQUE,
    metric_key VARCHAR(255) NOT NULL,
    threshold_value DOUBLE PRECISION NOT NULL,
    threshold_type VARCHAR(50) NOT NULL,
    aggregation_type VARCHAR(50) NOT NULL,
    time_period_days INTEGER NOT NULL DEFAULT 7,
    minimum_sample INTEGER NOT NULL DEFAULT 1,
    business_impact VARCHAR(50) NOT NULL,
    propagate_to_managers BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN DEFAULT FALSE,
    tenant_code VARCHAR(255) NOT NULL
);

CREATE UNIQUE INDEX idx_alert_configurations_alert_name ON alert_configurations(alert_name);
CREATE INDEX idx_alert_configurations_is_active ON alert_configurations(is_active);
CREATE INDEX idx_alert_configurations_metric_key ON alert_configurations(metric_key);
CREATE INDEX idx_alert_configurations_business_impact ON alert_configurations(business_impact);

-- Table: alert_config_scope_map (Join Table)
CREATE TABLE alert_config_scope_map (
    alert_config_id UUID NOT NULL,
    scope_id UUID NOT NULL,
    PRIMARY KEY (alert_config_id, scope_id),
    FOREIGN KEY (alert_config_id) REFERENCES alert_configurations(id),
    FOREIGN KEY (scope_id) REFERENCES scopes(id)
);

CREATE INDEX idx_alert_config_scope_map_alert_config_id ON alert_config_scope_map(alert_config_id);
CREATE INDEX idx_alert_config_scope_map_scope_id ON alert_config_scope_map(scope_id);

-- Table: alertConfig_employee_map (Join Table)
CREATE TABLE alert_config_employee_map (
    alert_config_id UUID NOT NULL,
    employee_id UUID NOT NULL,
    PRIMARY KEY (alert_config_id, employee_id),
    FOREIGN KEY (alert_config_id) REFERENCES alert_configurations(id),
    FOREIGN KEY (employee_id) REFERENCES employees(id)
);

CREATE INDEX idx_alertConfig_employee_map_alertConfig_id ON alert_config_employee_map(alert_config_id);
CREATE INDEX idx_alertConfig_employee_map_employee_id ON alert_config_employee_map(employee_id);

-- =====================================================
-- TRIGGER FOR UPDATED_AT (PostgreSQL)
-- =====================================================

-- Function to update updated_at timestamp
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ language 'plpgsql';

-- Create triggers for all tables
CREATE TRIGGER update_identities_updated_at BEFORE UPDATE ON identities FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
CREATE TRIGGER update_personas_updated_at BEFORE UPDATE ON personas FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
CREATE TRIGGER update_profiles_updated_at BEFORE UPDATE ON profiles FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
CREATE TRIGGER update_profile_action_map_updated_at BEFORE UPDATE ON profile_action_map FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
CREATE TRIGGER update_roles_updated_at BEFORE UPDATE ON roles FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
CREATE TRIGGER update_scopes_updated_at BEFORE UPDATE ON scopes FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
CREATE TRIGGER update_employees_updated_at BEFORE UPDATE ON employees FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
CREATE TRIGGER update_devices_updated_at BEFORE UPDATE ON devices FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
CREATE TRIGGER update_employee_hierarchy_updated_at BEFORE UPDATE ON employee_hierarchy FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
CREATE TRIGGER update_identity_providers_updated_at BEFORE UPDATE ON identity_providers FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
CREATE TRIGGER update_refresh_tokens_updated_at BEFORE UPDATE ON refresh_tokens FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
CREATE TRIGGER update_employee_counts_updated_at BEFORE UPDATE ON employee_counts FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
CREATE TRIGGER update_alert_configurations_updated_at BEFORE UPDATE ON alert_configurations FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

-- Central master inventory (multiverse master DB only; not tenant shards).
-- Table names: devices, device_history

DROP TABLE IF EXISTS device_history CASCADE;
DROP TABLE IF EXISTS devices CASCADE;

-- Legacy names from earlier iterations (safe if present)
DROP TABLE IF EXISTS master_device_history CASCADE;
DROP TABLE IF EXISTS master_devices CASCADE;

DROP FUNCTION IF EXISTS master_inventory_set_updated_at();

CREATE OR REPLACE FUNCTION master_inventory_set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at := CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TABLE devices (
    id UUID NOT NULL PRIMARY KEY,
    serial_number VARCHAR(255) NOT NULL,
    identifier_type VARCHAR(50) NOT NULL,
    identifier_value VARCHAR(255) NOT NULL,
    device_family VARCHAR(50) NOT NULL,
    device_state VARCHAR(50) NOT NULL,
    owner VARCHAR(255),
    owner_type VARCHAR(50),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN NOT NULL DEFAULT FALSE,
    CONSTRAINT uk_master_inventory_devices_serial UNIQUE (serial_number)
    );

CREATE INDEX idx_master_inventory_devices_identifier ON devices (identifier_type, identifier_value) WHERE deleted = FALSE;

CREATE TABLE device_history (
    id UUID NOT NULL PRIMARY KEY,
    device_id UUID NOT NULL REFERENCES devices (id),
    event_type VARCHAR(50) NOT NULL,
    owner VARCHAR(255),
    owner_type VARCHAR(50),
    updated_by VARCHAR(512) NOT NULL DEFAULT 'ADMIN',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN NOT NULL DEFAULT FALSE
   );

CREATE INDEX idx_device_history_device_updated ON device_history (device_id, updated_at DESC);

CREATE TRIGGER trg_devices_updated_at
    BEFORE UPDATE ON devices
    FOR EACH ROW
    EXECUTE PROCEDURE master_inventory_set_updated_at();

CREATE TRIGGER trg_device_history_updated_at
    BEFORE UPDATE ON device_history
    FOR EACH ROW
    EXECUTE PROCEDURE master_inventory_set_updated_at();

-- =====================================================
-- templates table (derived from multiverse Template JPA entity)
-- Used by AudioVerse ai_work_flow for extractor system prompts.
-- =====================================================
DROP TABLE IF EXISTS templates CASCADE;

CREATE TABLE templates (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    template_code VARCHAR(64) NOT NULL,
    display_name VARCHAR(255) NOT NULL,
    description TEXT,
    what_it_shows TEXT,
    how_generated TEXT,
    extractor_system_prompt TEXT NOT NULL,
    display_hints JSONB,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    version NUMERIC(5, 2) NOT NULL DEFAULT 1.00,
    employee_id UUID,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX ix_templates_code_enabled_deleted ON templates (template_code, enabled, deleted);
