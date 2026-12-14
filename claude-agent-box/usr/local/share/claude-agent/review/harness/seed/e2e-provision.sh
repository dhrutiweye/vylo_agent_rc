#!/usr/bin/env bash
# seed/e2e-provision.sh (vendored from the dev-env harness; targets the prreview-* containers)
# Idempotent provisioning for end-to-end testing. Captures every DB fix discovered while
# wiring the full pipeline (tenant-DB routing, schema drift, RBAC, the test user, mongo auth).
# Safe to re-run. Invoked by `make provision`. Run AFTER `make up`.
set -euo pipefail
cd "$(dirname "$0")/.."

PG="docker exec -i prreview-postgres-1 psql -U vylo -d vylo_master"
# Run mongosh INSIDE the mongo container so a host `mongod` listening on
# 127.0.0.1:27017 can't shadow the dockerized one (this exact clash landed all
# seed writes on the wrong mongo, and voicelog saw an unseeded tenant DB).
MONGO_EXEC="docker exec -i prreview-mongo-1 mongosh --quiet"

echo "[provision] Postgres (vylo_master): tenant routing + schema drift + RBAC + test user"
$PG <<'SQL'
-- ── Tenant DB routing: one row per (service); module looks up by multiverse.service.name ──
-- heimdall (identities/personas/employees) → vylo_master ; web/admin (recordings) → mongo
INSERT INTO tenant_databases (id,tenant_id,service,db_engine,db_host,db_port,db_name,db_username,db_password_secret,is_default) VALUES
 ('te000dbh-0000-0000-0000-000000000000','te000000-0000-0000-0000-000000000000','heimdall','postgresql','postgres',5432,'vylo_master','vylo','vylo',false),
 ('te000dbw-0000-0000-0000-000000000000','te000000-0000-0000-0000-000000000000','web','mongodb','mongo',27017,'vylo_tenant_te000','vylo','vylo',false),
 ('te000dba-0000-0000-0000-000000000000','te000000-0000-0000-0000-000000000000','admin','mongodb','mongo',27017,'vylo_tenant_te000','vylo','vylo',false)
ON CONFLICT (tenant_id, service) DO UPDATE SET db_engine=EXCLUDED.db_engine, db_host=EXCLUDED.db_host, db_port=EXCLUDED.db_port, db_name=EXCLUDED.db_name;

-- ── Schema drift: columns the live JPA entities expect but the seeded SQL lacked ──
ALTER TABLE modules   ADD COLUMN IF NOT EXISTS code VARCHAR(255);
ALTER TABLE employees ADD COLUMN IF NOT EXISTS template_code VARCHAR(64) DEFAULT 'auto';
ALTER TABLE devices   ADD COLUMN IF NOT EXISTS persona_id UUID,
                      ADD COLUMN IF NOT EXISTS nickname varchar(255),
                      ADD COLUMN IF NOT EXISTS device_family varchar(255),
                      ADD COLUMN IF NOT EXISTS identifier_type varchar(255),
                      ADD COLUMN IF NOT EXISTS identifier_value varchar(255),
                      ADD COLUMN IF NOT EXISTS serial_number varchar(255),
                      ADD COLUMN IF NOT EXISTS status varchar(50),
                      ADD COLUMN IF NOT EXISTS tenant_code varchar(255),
                      ADD COLUMN IF NOT EXISTS created_at timestamp DEFAULT CURRENT_TIMESTAMP,
                      ADD COLUMN IF NOT EXISTS updated_at timestamp DEFAULT CURRENT_TIMESTAMP,
                      ADD COLUMN IF NOT EXISTS deleted boolean DEFAULT false;
ALTER TABLE actions   ALTER COLUMN bit_index TYPE integer USING (NULLIF(bit_index,'')::integer);
-- heimdall's User entity maps users.metadata (json). Without it every individual (USER persona)
-- sign-up and /info 500s with "column u1_0.metadata does not exist".
ALTER TABLE users     ADD COLUMN IF NOT EXISTS metadata json;

-- ── RBAC: module RECORDING + actions, mapped to the TE000 default profile (JWT carries RECORDING:*) ──
INSERT INTO modules (id,name,code) VALUES ('aaaa0000-0000-0000-0000-000000000001','RECORDING','RECORDING') ON CONFLICT (id) DO NOTHING;
INSERT INTO actions (id,module_id,name,code,bit_index) VALUES
 ('bbbb0000-0000-0000-0000-000000000001','aaaa0000-0000-0000-0000-000000000001','CREATE','CREATE',1),
 ('bbbb0000-0000-0000-0000-000000000002','aaaa0000-0000-0000-0000-000000000001','READ','READ',2),
 ('bbbb0000-0000-0000-0000-000000000003','aaaa0000-0000-0000-0000-000000000001','UPDATE','UPDATE',3)
ON CONFLICT (id) DO NOTHING;
INSERT INTO profile_action_map (id,profile_id,action_id,tenant_code) VALUES
 (gen_random_uuid(),'e0000000-0000-0000-0000-000000000001','bbbb0000-0000-0000-0000-000000000001','TE000'),
 (gen_random_uuid(),'e0000000-0000-0000-0000-000000000001','bbbb0000-0000-0000-0000-000000000002','TE000'),
 (gen_random_uuid(),'e0000000-0000-0000-0000-000000000001','bbbb0000-0000-0000-0000-000000000003','TE000')
ON CONFLICT DO NOTHING;

-- ── RBAC: module MEMBER + READ, mapped to the TE000 default profile ──
-- The desktop app's login calls GET /web/api/v1/info, which resolves the
-- employee via heimdall GET /api/v1/employees/get — and that endpoint requires
-- @Authenticate(MEMBER:READ). Without this grant the JWT carries only
-- RECORDING:*, heimdall 403s the employee lookup, and desktop login fails on
-- /info ("Forbidden: Permission denied") even though every RECORDING endpoint
-- works. (The mobile/pipeline E2E never hits /info, so it didn't surface there.)
INSERT INTO modules (id,name,code) VALUES ('aaaa0000-0000-0000-0000-000000000002','MEMBER','MEMBER') ON CONFLICT (id) DO NOTHING;
INSERT INTO actions (id,module_id,name,code,bit_index) VALUES
 ('bbbb0000-0000-0000-0000-000000000011','aaaa0000-0000-0000-0000-000000000002','READ','READ',2)
ON CONFLICT (id) DO NOTHING;
INSERT INTO profile_action_map (id,profile_id,action_id,tenant_code) VALUES
 (gen_random_uuid(),'e0000000-0000-0000-0000-000000000001','bbbb0000-0000-0000-0000-000000000011','TE000')
ON CONFLICT DO NOTHING;

-- ── Test user: test@wheelseye.com / test  (bcrypt strength 12) — identity + EMPLOYEE persona + employee + scope ──
INSERT INTO identities (id,email,phone_no,password_hash,status,tenant_code) VALUES
 ('11110000-0000-0000-0000-000000000001','test@wheelseye.com','9000000002','$2b$12$95B2IyW7VxG8.rrmJ8qYme2ITaL/NLK3Bkn3WmYDJp1MogGbbGlx2','ACTIVE','TE000')
ON CONFLICT (id) DO UPDATE SET password_hash=EXCLUDED.password_hash, status='ACTIVE';
INSERT INTO personas (id,identity_id,type,status,tenant_code) VALUES
 ('22220000-0000-0000-0000-000000000001','11110000-0000-0000-0000-000000000001','EMPLOYEE','ACTIVE','TE000') ON CONFLICT (id) DO NOTHING;
INSERT INTO scopes (id,type,value,tenant_code) VALUES
 ('33330000-0000-0000-0000-000000000001','REGION','maharastra','TE000') ON CONFLICT (id) DO NOTHING;
INSERT INTO employees (id,persona_id,name,employee_code,designation,join_date,profile_id,role_id,primary_scope_id,tenant_code,template_code) VALUES
 ('44440000-0000-0000-0000-000000000001','22220000-0000-0000-0000-000000000001','Test User','TE000-TEST-001','Sales Rep',NOW(),
  'e0000000-0000-0000-0000-000000000001','e0000000-0000-0000-0000-000000000002','33330000-0000-0000-0000-000000000001','TE000','auto')
ON CONFLICT (id) DO NOTHING;
SQL

echo "[provision] Mongo: auth user (web/admin connect as vylo/vylo) + low min-duration for short test clips"
$MONGO_EXEC --eval '
["vylo_tenant_te000","tenant_000","admin"].forEach(function(dbn){
  try { db.getSiblingDB(dbn).createUser({user:"vylo",pwd:"vylo",roles:[{role:"readWrite",db:dbn},{role:"dbAdmin",db:dbn}]}); }
  catch(e){ /* already exists */ }
});
// int, not string — voicelog `TenantPipelineConfig.minCallProcessingDurationSeconds`
// is Java Integer; a string here fails Spring Data binding, service falls back
// to DEFAULT_MIN_DURATION_SECONDS=60, and every short test clip gets DENIED.
db.getSiblingDB("vylo_tenant_te000").tenant_pipeline_config.updateOne(
  {tenant_code:"TE000"}, {$set:{min_call_processing_duration_seconds: NumberInt(5)}});
print("mongo provision done");
'
echo "[provision] complete."
