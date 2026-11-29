// seed/mongo/seed-mongo.js
// Idempotent. Run against LOCAL mongo: seeds TE000 pipeline config + tenant collections/indexes.
// TE000 resolves to DB vylo_tenant_te000 (see Postgres tenant_databases wiring).

const t = db.getSiblingDB("vylo_tenant_te000");

// ── TE000 pipeline config — mirrors PRODUCTION TE004 (vylo_tenant_004.tenant_pipeline_config,
// tenant_code "TE004") as of 2026-10-13. Pipeline fields (model, graph, knowledge_blocks,
// summary_canary_employee_ids, summary_notes_merged) are copied from prod; feature_map and
// min_call_processing_duration_seconds stay harness-specific (e2e needs the wider statusAllowed
// list and short clips).
//   * Canary list: prod's list includes the "*" wildcard, so every employee is canaried; only
//     "*" is kept here (same routing, no prod employee ids in this repo). An unmarked call
//     therefore routes classification_v2 -> ui_summary_v4_canary, exactly as in prod.
//   * Prod's TE004 graph has no email node, so nothing needs stripping.
//   * Model choice is NOT in this doc: select_model gives the INDIVIDUAL_TENANT Sonnet 4.6 and
//     every other tenant gpt-5. Prod TE004 IS the individual tenant (INDIVIDUAL_TENANT=TE004):
//     confirmed 2026-10-14 from LangSmith trace 01a1355b, where TE004's classification_v2 ran
//     model=sonnet46 via LiteLLM (bedrock-global-anthropic-claude-sonnet-4-6). So TE000 must be
//     the individual tenant here too: env/ai_work_flow.env sets INDIVIDUAL_TENANT=TE000, and
//     AudioVerse's sanity runner keeps it (its override no longer clears it).
// To refresh: read the prod doc (read-only) and copy these fields again.
t.tenant_pipeline_config.updateOne(
  { tenant_code: "TE000" },
  { $set: {
      tenant_code: "TE000",
      model: "gpt-5.4-mini",
      graph: {
        nodes: ["classification_v2", "ui_summary_v4", "add_summary_to_db_v2",
                "build_mongo_doc_speaker_mappings_v2", "ui_summary_v3", "ui_summary_v4_canary",
                "ui_summary_v3_canary", "persist_summary_commitments", "crisp_owed_refs"],
        edges: [
          { from: "START", to: "classification_v2" },
          { from: "classification_v2", condition: "route_summary_canary",
            branches: { ui_summary_v3: "ui_summary_v3", ui_summary_v4: "ui_summary_v4",
                        ui_summary_v4_canary: "ui_summary_v4_canary",
                        ui_summary_v3_canary: "ui_summary_v3_canary" } },
          { from: "ui_summary_v4", to: "add_summary_to_db_v2" },
          { from: "ui_summary_v4", to: "build_mongo_doc_speaker_mappings_v2" },
          { from: "ui_summary_v4_canary", to: "add_summary_to_db_v2" },
          { from: "ui_summary_v4_canary", to: "build_mongo_doc_speaker_mappings_v2" },
          { from: "ui_summary_v3_canary", to: "add_summary_to_db_v2" },
          { from: "ui_summary_v3_canary", to: "build_mongo_doc_speaker_mappings_v2" },
          { from: "ui_summary_v3", to: "add_summary_to_db_v2" },
          { from: "ui_summary_v3", to: "build_mongo_doc_speaker_mappings_v2" },
          { from: "build_mongo_doc_speaker_mappings_v2", to: "END" },
          { from: "add_summary_to_db_v2", to: "persist_summary_commitments" },
          { from: "persist_summary_commitments", to: "crisp_owed_refs" },
          { from: "crisp_owed_refs", to: "END" }
        ]
      },
      knowledge_blocks: {
        product_catalogue: { company: "WheelsEye", products: [] },
        competitor_list: [], pricing_schemes: {}, icp_definitions: {}
      },
      summary_canary_employee_ids: ["*"],
      summary_notes_merged: true,
      min_call_processing_duration_seconds: 5,
      feature_map: { viewClient: true, recordingOnHome: true, viewCommitments: true,
                     statusAllowed: ["UPLOADED","COMPLETED","PROCESSING","CANCELED","DENIED"] }
  } },
  { upsert: true }
);

// ── TE000 tenant collections + indexes the pipeline expects ──
t.createCollection("unprocessed_calls");
t.createCollection("user_notes");
t.createCollection("audio_recordings");
t.unprocessed_calls.createIndex({ stt_job_id: 1 });
t.unprocessed_calls.createIndex({ s3_key: 1 });
t.user_notes.createIndex({ audio_id: 1, deleted: 1 }, { name: "audio_id_deleted_idx" });

print("mongo seed complete: vylo_tenant_te000 pipeline config (prod TE004 graph) + collections/indexes");
