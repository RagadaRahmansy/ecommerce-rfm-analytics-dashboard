export interface ApiResponse<T> {
  success: boolean;
  message: string;
  data: T;
  meta: {
    timestamp: string;
    version: string;
  };
}

export interface UserProfile {
  id: string;
  tenant_id: string;
  tenant_slug: string;
  email: string;
  full_name: string;
  role: string;
  permissions: string[];
}

export interface PipelineRun {
  id: string;
  tenant_id: string;
  trigger_mode: string;
  chaos_profile: string;
  schema_policy: string;
  status: string;
  quality_gate_passed: boolean;
  total_rows_ingested: number;
  total_rows_quarantined: number;
  duration_ms: number;
  summary: Record<string, unknown>;
  started_at: string;
  finished_at: string | null;
}

export interface TaskExecution {
  status: string;
  rows_in: number;
  rows_out: number;
  rows_quarantined: number;
  duration_ms: number;
  sla_breached: boolean;
  message: string;
}

export interface DagNode {
  asset_id: string;
  layer: string;
  upstream: string[];
  owner: string;
  tier: string;
  sla_seconds: number;
  description: string;
  tags: string[];
  sql_file: string | null;
  pii_columns: string[];
  latest_execution?: TaskExecution | null;
}

export interface OverviewData {
  tenant_slug: string;
  total_runs: number;
  quality_gate_pass_rate_pct: number;
  open_quarantine_batches: number;
  open_quarantine_rows: number;
  layer_rows: Record<string, number>;
  layer_bytes: Record<string, number>;
  active_watermarks: number;
  latest_run: PipelineRun | null;
  recent_runs: PipelineRun[];
  gold_kpis: {
    total_net_revenue_usd: number;
    total_net_margin_usd: number;
    total_orders: number;
    avg_order_value_usd: number;
    daily_trend: Array<{
      order_date: string;
      orders: number;
      net_revenue_usd: number;
      net_margin_usd: number;
    }>;
  };
}

export interface QualityCheck {
  id: string;
  run_id: string;
  asset_id: string;
  rule_name: string;
  rule_type: string;
  severity: string;
  passed: boolean;
  metric_value: number;
  threshold_desc: string;
  failed_samples: Array<Record<string, unknown>>;
  evaluated_at: string;
}

export interface QuarantineBatch {
  id: string;
  run_id: string;
  source_table: string;
  row_count: number;
  reason_summary: Record<string, unknown>;
  sample_rows: Array<Record<string, unknown>>;
  status: string;
  resolution_note: string | null;
  created_at: string;
  resolved_at: string | null;
}

export interface SchemaVersion {
  id: string;
  dataset_name: string;
  version: number;
  schema: Record<string, string>;
  diff_summary: Record<string, unknown>;
  evolution_status: string;
  is_active: boolean;
  created_at: string;
}

export interface LineageGraph {
  tables: Array<{
    asset_id: string;
    layer: string;
    owner: string;
    tier: string;
    tags: string[];
    sql_file: string | null;
    columns: Array<{
      column_id: string;
      column_name: string;
      is_pii: boolean;
      expression_sql: string;
    }>;
  }>;
  table_edges: Array<{ source: string; target: string }>;
  columns: Array<{
    column_id: string;
    asset_id: string;
    column_name: string;
    layer: string;
    is_pii: boolean;
    expression_sql: string;
  }>;
  column_edges: Array<{ source: string; target: string; transformation: string }>;
  stats: {
    total_tables: number;
    total_columns: number;
    total_column_edges: number;
  };
}

export interface ImpactAnalysis {
  target_id: string;
  target_type: string;
  expression_sql: string | null;
  is_pii: boolean;
  upstream: string[];
  downstream: string[];
  blast_radius_count: number;
  impacted_gold_marts: string[];
}

export interface CatalogAssetItem {
  asset_id: string;
  layer: string;
  owner: string;
  tier: string;
  sla_seconds: number;
  description: string;
  tags: string[];
  pii_columns: string[];
  schema_version: number;
  row_count: number;
  size_bytes: number;
  file_count: number;
  last_refreshed_at: string | null;
}

export interface AssetProfile {
  asset_id: string;
  layer: string;
  owner: string;
  tier: string;
  tags: string[];
  row_count: number;
  size_bytes: number;
  pii_masked: boolean;
  columns: Array<{
    name: string;
    dtype: string;
    is_pii: boolean;
    null_count: number;
    null_pct: number;
    distinct_count: number;
  }>;
  sample_rows: Array<Record<string, unknown>>;
}

export interface SqlWorkbenchResult {
  columns: string[];
  rows: Array<Record<string, unknown>>;
  row_count: number;
  execution_ms: number;
  pii_masked: boolean;
  accessible_layers: string[];
}

export interface LedgerEntry {
  id: string;
  event_type: string;
  entity_type: string;
  entity_id: string;
  actor_user_id: string | null;
  previous_state: Record<string, unknown>;
  new_state: Record<string, unknown>;
  entry_hash: string;
  prev_entry_hash: string;
  created_at: string;
}

const API_BASE = '/api/v1';

export class ApiClient {
  private token: string | null = null;

  setToken(token: string | null) {
    this.token = token;
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      ...(init.headers as Record<string, string> | undefined),
    };
    if (this.token) {
      headers.Authorization = `Bearer ${this.token}`;
    }
    const resp = await fetch(`${API_BASE}${path}`, { ...init, headers });
    const body = await resp.json();
    if (!resp.ok || !body.success) {
      throw new Error(body.message || `Request failed (${resp.status})`);
    }
    return body.data as T;
  }

  login(email: string, password: string) {
    return this.request<{ access_token: string; user: UserProfile }>('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ email, password }),
    });
  }

  me() {
    return this.request<UserProfile>('/auth/me');
  }

  overview() {
    return this.request<OverviewData>('/pipelines/overview');
  }

  dag() {
    return this.request<{ nodes: DagNode[]; edges: Array<{ source: string; target: string }> }>('/pipelines/dag');
  }

  triggerPipeline(payload: {
    trigger_mode: string;
    chaos_profile: string;
    schema_policy: string;
    batch_size: number;
  }) {
    return this.request<{ run: PipelineRun; tasks: Array<TaskExecution & { asset_id: string; layer: string }> }>(
      '/pipelines/trigger',
      { method: 'POST', body: JSON.stringify(payload) }
    );
  }

  syncGitHub(payload: {
    repos: string[];
    max_pages: number;
    per_page: number;
    use_watermark: boolean;
  }) {
    return this.request<{
      run: PipelineRun;
      telemetry: {
        repos_synced: string[];
        pages_fetched: number;
        not_modified_hits: number;
        retries_performed: number;
        rate_limit_remaining: number | null;
        pr_rows_extracted: number;
        commit_rows_extracted: number;
      };
      tasks: Array<TaskExecution & { asset_id: string; layer: string }>;
    }>('/pipelines/sync-github', { method: 'POST', body: JSON.stringify(payload) });
  }

  watermarks() {
    return this.request<
      Array<{
        source_table: string;
        watermark_column: string;
        last_watermark_value: string;
        total_rows_ingested: number;
        updated_at: string;
      }>
    >('/pipelines/watermarks');
  }

  qualityChecks() {
    return this.request<QualityCheck[]>('/quality/checks');
  }

  quarantineBatches() {
    return this.request<QuarantineBatch[]>('/quality/quarantine');
  }

  resolveQuarantine(batchId: string, action: string, resolution_note: string) {
    return this.request<{ id: string; status: string }>(`/quality/quarantine/${batchId}/resolve`, {
      method: 'POST',
      body: JSON.stringify({ action, resolution_note }),
    });
  }

  schemaRegistry() {
    return this.request<SchemaVersion[]>('/quality/schemas');
  }

  lineageGraph() {
    return this.request<LineageGraph>('/lineage/graph');
  }

  impactAnalysis(targetId: string) {
    return this.request<ImpactAnalysis>(`/lineage/impact?target_id=${encodeURIComponent(targetId)}`);
  }

  modelSql(assetId: string) {
    return this.request<{ asset_id: string; sql_file: string; sql: string }>(
      `/lineage/sql/${encodeURIComponent(assetId)}`
    );
  }

  catalogAssets() {
    return this.request<CatalogAssetItem[]>('/catalog/assets');
  }

  assetProfile(assetId: string) {
    return this.request<AssetProfile>(`/catalog/assets/${encodeURIComponent(assetId)}/profile`);
  }

  workbenchSamples() {
    return this.request<Array<{ title: string; layer: string; sql: string }>>('/workbench/samples');
  }

  runWorkbenchQuery(sql: string, limit = 100) {
    return this.request<SqlWorkbenchResult>('/workbench/query', {
      method: 'POST',
      body: JSON.stringify({ sql, limit }),
    });
  }

  ledgerEntries() {
    return this.request<LedgerEntry[]>('/ledger/entries');
  }

  verifyLedger() {
    return this.request<{ total_entries: number; is_valid: boolean; broken_entry_ids: string[] }>('/ledger/verify');
  }
}

export const api = new ApiClient();
