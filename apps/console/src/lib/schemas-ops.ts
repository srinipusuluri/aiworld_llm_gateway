// zod schemas for the operations/governance admin endpoints (limits, tools, RAG, BYOK, secrets, governance,
// config management, billing analytics, alerts, HA). Shapes mirror apps/gateway/gateway/contracts + routers.
// Intentionally tolerant of additive backend fields (objects are not .strict()).
import { z } from "zod";

const opt = <T extends z.ZodTypeAny>(t: T) => t.nullable().optional();
const rec = z.record(z.unknown());
const lim = z.union([z.number(), z.boolean(), z.null()]);
export const ok = z.object({ ok: z.boolean() });

// ---------------------------------------------------------------- limits & safety
export const LIMIT_SCOPES = ["tenant", "app", "key"] as const;
export const PAUSE_KINDS = ["global", "tenant", "app", "key", "model", "provider"] as const;
export const LimitFieldsZ = z.record(lim);
export const LimitPolicy = z.object({
  id: z.string(), tenant_id: z.string(), scope: z.enum(LIMIT_SCOPES), scope_id: z.string(), name: z.string(),
  enabled: z.boolean(), locked: z.boolean(), created_at: opt(z.string()), updated_at: opt(z.string()),
}).catchall(lim);
export const EffectiveLimits = z.object({
  scopes: z.record(LimitFieldsZ), flat: LimitFieldsZ, sources: z.array(z.string()),
  locked_sources: z.array(z.string()), defaults_applied: z.array(z.string()),
});
export const Meter = z.object({
  control: z.string(), scope: z.string(), window: z.string(), used: z.number(), limit: z.number(), pct: z.number(), remaining: z.number(),
  resets_in_s: opt(z.number()), state: z.enum(["ok", "warning", "exceeded"]),
});
export const PauseRecord = z.object({
  id: z.string(), kind: z.enum(PAUSE_KINDS), target: z.string(), tenant_id: opt(z.string()), reason: z.string(), created_by: z.string(),
  locked: z.boolean(), created_at: z.string(), expires_at: opt(z.string()),
});
export const UsageMeters = z.object({
  tenant_id: z.string(), application_id: opt(z.string()), api_key_id: opt(z.string()), user: opt(z.string()),
  meters: z.array(Meter), paused: z.array(rec), throttled: z.boolean(),
});
export const TripRecord = z.object({
  id: z.string(), kind: z.enum(["run", "consumer"]), tenant_id: z.string(), application_id: opt(z.string()), subject: z.string(),
  details: rec, tripped_at: z.string(), expires_at: z.string(), cleared_at: opt(z.string()), cleared_by: opt(z.string()),
});
export const LimitStatus = z.object({
  pauses: z.array(PauseRecord), tripped_runs: z.array(TripRecord), tripped_consumers: z.array(TripRecord),
  top_consumers_today: z.array(z.object({ key: z.string(), requests: z.number(), errors: z.number(), cost_usd: z.number() })),
  generated_at: z.string(),
});

// ---------------------------------------------------------------- tools & MCP
export const ToolRecord = z.object({
  tenant_id: z.string(), name: z.string(), description: z.string(), input_schema: rec, kind: z.string(), config: rec, enabled: z.boolean(),
  allowed_roles: z.array(z.string()), allowed_apps: z.array(z.string()), requires_approval: z.boolean(), rate_limit_per_min: z.number(),
  risk_level: z.string(), created_at: opt(z.string()), updated_at: opt(z.string()),
});
export const Approval = z.object({
  id: z.string(), tenant_id: z.string(), tool_name: z.string(), args_hash: z.string(), requested_by: z.string(), application_id: opt(z.string()),
  status: z.string(), approved_by: opt(z.string()), created_at: z.string(), expires_at: z.string(),
});
export const Invocation = z.object({
  id: z.string(), created_at: z.string(), tenant_id: z.string(), application_id: opt(z.string()), subject: z.string(), tool_name: z.string(),
  args_hash: z.string(), status: z.string(), error_code: opt(z.string()), latency_ms: z.number().nullable().optional(), output_bytes: z.number().nullable().optional(),
  pii_redactions: z.record(z.number()).optional(), request_id: opt(z.string()),
});
export const ApprovalDecision = z.object({ approval_id: z.string(), status: z.string(), approval_token: z.string().optional(), expires_at: z.string().optional(), tool: z.string().optional() });

// ---------------------------------------------------------------- RAG
export const RagCollection = z.object({ id: z.string(), tenant_id: z.string(), name: z.string(), description: opt(z.string()), created_at: z.string(), document_count: z.number().optional() });
export const RagCollections = z.object({ object: z.string().optional(), data: z.array(RagCollection) });
export const RagDocument = z.object({
  id: z.string(), tenant_id: z.string(), collection_id: z.string(), title: z.string(), metadata: rec, chunk_count: z.number(), char_count: z.number(), created_at: z.string(),
  pii_redactions: z.record(z.number()).optional(),
});
export const RagDocuments = z.object({ object: z.string().optional(), collection: z.string().optional(), data: z.array(RagDocument) });
export const RagSearch = z.object({ collection: z.string(), data: z.array(z.object({ id: z.string(), chunk: z.number(), title: z.string(), text: z.string(), score: z.number() })) });

// ---------------------------------------------------------------- BYOK & secrets
export const ByokKey = z.object({
  tenant_id: z.string(), provider: z.string(), label: z.string(), masked: z.string(), key_id: z.string(), status: z.string(), extra: rec,
  created_at: z.string(), updated_at: z.string(), rotated_at: opt(z.string()),
});
export const SecretRef = z.object({ name: z.string(), scheme: z.string(), reference: z.string(), cached: z.boolean(), age_s: opt(z.number()), version: z.number() });
export const ResolveResult = z.object({ ok: z.boolean(), scheme: z.string(), reference: z.string(), error: opt(z.string()), version: opt(z.number()) });
export const BYOK_PROVIDERS = ["openai", "anthropic", "gemini", "mistral", "groq", "together", "azure_openai"] as const;

// ---------------------------------------------------------------- governance
export const RETENTION_KINDS = ["request_logs", "audit_events", "batch_jobs", "eval_runs", "rag_docs", "cache"] as const;
export const GovPolicy = z.object({
  tenant_id: z.string().optional(), retention_days: z.record(z.number().nullable()), legal_hold: z.boolean(), allowed_regions: z.array(z.string()),
  allow_unknown_region: z.boolean(), encrypt_logs: z.boolean(),
});
export const PurgeResult = z.object({
  dry_run: z.boolean(), tenants: z.number(),
  results: z.array(z.object({ tenant_id: z.string(), dry_run: z.boolean().optional(), legal_hold: z.boolean().optional(), blocked: z.unknown().optional(), counts: z.record(z.number()), cutoffs: rec.optional(), skipped: rec.optional(), ran_at: z.string().optional() })),
});
export const Receipt = z.object({
  receipt_id: z.string(), kind: z.string(), tenant_id: z.string(), subject_hash: opt(z.string()), mode: z.string(), counts: z.record(z.number()),
  timestamp: z.string(), dry_run: z.boolean().optional(), receipt_hash: z.string(),
}).passthrough();
export const ErasureResult = z.object({ receipt: Receipt, total: z.number() });
export const OffboardResult = z.object({ tenant_id: z.string(), manifest: opt(rec), bundle: z.unknown().optional(), receipt: Receipt.optional() });
export const GovRegions = z.object({ models: z.array(z.object({ alias: z.string(), provider: z.string(), region: opt(z.string()) })) });

// ---------------------------------------------------------------- config management
export const ConfigKinds = ["policy", "guardrails", "limit", "model", "route"] as const;
export const ConfigVersion = z.object({
  id: z.string(), tenant_id: z.string(), kind: z.string(), resource_id: z.string(), version: z.number(), action: z.string(), content_hash: z.string(),
  diff: z.array(rec).optional(), actor: opt(z.string()), reason: opt(z.string()), source_version: opt(z.number()), created_at: z.string(), content: z.unknown().optional(),
});
export const DiffOp = z.object({ op: z.string(), path: z.string(), text: z.string().optional() }).passthrough();
export const ConfigDiff = z.object({ kind: z.string(), resource_id: z.string(), tenant_id: z.string(), from: z.number().nullable(), to: z.number(), changes: z.array(DiffOp), readable: z.string() });
export const RollbackResult = z.object({ rolled_back_to: z.number(), new_version: ConfigVersion, changes: z.array(DiffOp) });
export const ConfigBundle = z.object({ schema: z.string(), schema_version: z.number(), exported_at: z.string(), source_tenant: opt(z.string()), contents: rec }).passthrough();
export const ImportResult = z.object({
  dry_run: z.boolean(), target_tenant: z.string(), valid: z.boolean(), summary: z.record(z.number()), applied: z.number(), warnings: z.array(z.unknown()),
  conflicts: z.array(rec), items: z.array(rec),
}).passthrough();
export const SimResult = z.object({
  tenant_id: z.string(), evaluated: z.number(), upstream_calls: z.number(), summary: z.record(z.number()), warnings: z.array(z.unknown()),
  results: z.array(z.object({ index: z.number(), ref: opt(z.string()), model: z.string(), application_id: opt(z.string()), verdict: z.string(), changes: z.array(z.string()) }).passthrough()),
});
export const Draft = z.object({
  id: z.string(), tenant_id: z.string(), kind: z.string(), resource_id: opt(z.string()), content: z.unknown(), status: z.string(), rollout: opt(rec),
  reason: opt(z.string()), created_by: opt(z.string()), published_by: opt(z.string()), created_at: opt(z.string()), updated_at: opt(z.string()), published_at: opt(z.string()),
}).passthrough();
export const DraftDetail = Draft.extend({ diff_vs_live: z.array(DiffOp).optional() });
export const PublishResult = z.union([z.object({ status: z.string(), draft_id: z.string(), version: opt(rec) }), Draft]);

// ---------------------------------------------------------------- billing analytics
export const ShowbackRow = z.object({
  key: z.string(), requests: z.number(), input_tokens: z.number(), output_tokens: z.number(), cost_usd: z.number(), markup_pct: z.number(), charge_usd: z.number(), share_pct: z.number(),
});
export const Showback = z.object({
  period: z.string(), tenant_id: opt(z.string()), group_by: z.string(), markup_pct: z.number(),
  totals: z.object({ requests: z.number(), input_tokens: z.number(), output_tokens: z.number(), cost_usd: z.number(), charge_usd: z.number() }),
  rows: z.array(ShowbackRow), note: z.string().optional(),
});
export const CostTags = z.object({ items: z.array(z.object({ id: z.string().optional(), tenant_id: z.string(), application_id: z.string(), tag: opt(z.string()), use_case: opt(z.string()), updated_at: opt(z.string()) })) });
const mover = z.object({ key: z.string(), current_usd: z.number(), previous_usd: z.number(), delta_usd: z.number(), delta_pct: z.number().nullable(), note: z.string().optional() });
export const Trends = z.object({
  as_of: z.string(), tenant_id: opt(z.string()), granularity: z.string(), series: z.array(z.object({ key: z.string(), cost_usd: z.number(), requests: z.number().optional() }).passthrough()),
  total_usd: z.number(),
  movers: z.object({ window_days: z.number(), by_application: z.array(mover), by_model: z.array(mover) }).passthrough(),
  forecast: z.object({
    status: z.string(), estimate: z.boolean(), label: z.string(), spent_month_to_date_usd: z.number(), days_in_month: z.number(), days_remaining_incl_today: z.number(),
    projected_month_end_usd: z.number().nullable(), low_usd: z.number().nullable(), high_usd: z.number().nullable(), band: z.string().optional(), month: z.string().optional(),
  }).passthrough(),
  budget_burn: opt(z.object({ budget_usd: z.number(), spent_usd: z.number(), pct_used: z.number().nullable(), will_exceed_budget: z.boolean().nullable(), label: z.string() }).passthrough()),
});
export const ReconLine = z.object({
  date: z.string(), provider: z.string(), model: z.string(), invoice_cost_usd: z.number().nullable(), gateway_cost_usd: z.number().nullable(),
  cost_variance_usd: z.number().nullable(), cost_variance_pct: z.number().nullable(), token_variance_pct: z.number().nullable(), status: z.string(),
}).passthrough();
export const Reconciliation = z.object({
  id: z.string(), tolerance_pct: z.number(), totals: z.object({ invoice_cost_usd: z.number(), gateway_cost_usd: z.number(), variance_usd: z.number(), variance_pct: z.number().nullable(), within_tolerance: z.boolean() }),
  counts: z.record(z.number()), lines: z.array(ReconLine), period: z.object({ from: z.string(), to: z.string() }).optional(), providers: z.array(z.string()).optional(),
  created_at: opt(z.string()), variance_convention: z.string().optional(),
}).passthrough();
export const ReconRunList = z.object({ items: z.array(z.object({ id: z.string(), created_at: opt(z.string()) }).passthrough()) });

// ---------------------------------------------------------------- alerts
export const ALERT_TYPES = ["spend_pct", "error_rate", "p95_latency", "breaker_open", "denials"] as const;
export const AlertRule = z.object({
  id: z.string(), tenant_id: opt(z.string()), name: z.string(), enabled: z.boolean(), type: z.enum(ALERT_TYPES), threshold: z.number(), comparator: z.string(), window_minutes: z.number(),
  severity: z.string(), cooldown_minutes: z.number(), budget_usd: opt(z.number()), period: z.string().optional(), min_requests: z.number().optional(),
  sink: opt(z.object({ kind: z.string(), url: z.string() })), unit: z.string().optional(),
}).passthrough();
export const AlertRules = z.object({ items: z.array(AlertRule) });
export const AlertEvents = z.object({ items: z.array(z.object({ id: z.string().optional(), rule_id: opt(z.string()) }).passthrough()) });
export const AlertEval = z.object({ evaluated: z.number(), results: z.array(rec) });

// ---------------------------------------------------------------- operations / HA
export const ReadyDetail = z.object({
  status: z.string(), db: z.string().optional(), kv: z.string().optional(), kv_ok: z.boolean().optional(), kv_degraded: z.boolean().optional(), storage: z.string().optional(),
  providers: z.record(z.boolean()).optional(), ephemeral: z.boolean().optional(), mock_fallback_active: z.boolean().optional(), draining: z.boolean().optional(),
  failed_critical: z.array(z.string()).optional(), impaired: z.array(z.string()).optional(), checks: z.record(rec).optional(),
}).passthrough();
export const HaStatus = z.object({ draining: z.boolean(), kv: rec, replica: rec });
export const Backup = z.object({ name: z.string(), bytes: z.number(), modified: z.string() });
export const Backups = z.object({ items: z.array(Backup) });
export const Verification = z.object({
  ok: z.boolean(), archive_sha256: opt(z.string()), integrity_ok: z.boolean(), problems: z.array(z.unknown()), total_rows: z.number().nullable().optional(),
  tables: z.record(z.object({ rows: z.number().nullable().optional(), expected_rows: z.number().nullable().optional(), checksum_ok: z.boolean().nullable().optional() })),
  restore_test: z.unknown().optional(), live_vs_archive_rows: z.unknown().optional(),
});
export const BackupCreated = z.object({ name: z.string(), bytes: z.number(), archive_sha256: z.string(), dialect: z.string(), rows: z.record(z.number()), verification: Verification, note: z.string().optional() }).passthrough();

export type TLimitPolicy = z.infer<typeof LimitPolicy>;
export type TPause = z.infer<typeof PauseRecord>;
export type TTrip = z.infer<typeof TripRecord>;
export type TTool = z.infer<typeof ToolRecord>;
export type TDraft = z.infer<typeof Draft>;
export type TReconLine = z.infer<typeof ReconLine>;
