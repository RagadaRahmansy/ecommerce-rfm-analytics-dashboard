import React, { useEffect, useState } from 'react';
import { api, DagNode } from '../api/client';

interface Props {
  nodes: DagNode[];
  canTrigger: boolean;
  canInjectChaos: boolean;
  running: boolean;
  onTrigger: (params: {
    trigger_mode: string;
    chaos_profile: string;
    schema_policy: string;
    batch_size: number;
  }) => Promise<void>;
}

const LAYERS = [
  { key: 'bronze', label: '1. Bronze raw landing' },
  { key: 'silver', label: '2. Silver cleansed & SCD2' },
  { key: 'quality_gate', label: '3. Quality circuit breaker' },
  { key: 'gold', label: '4. Gold star schema & marts' },
];

function nodeStatusPill(status?: string) {
  if (!status) return <span className="lf-pill lf-pill-neutral">PENDING</span>;
  if (status === 'SUCCESS') return <span className="lf-pill lf-pill-positive">SUCCESS</span>;
  if (status === 'BLOCKED_BY_QUALITY_GATE' || status === 'FAILED' || status === 'UPSTREAM_FAILED') {
    return <span className="lf-pill lf-pill-negative">{status}</span>;
  }
  return <span className="lf-pill lf-pill-neutral">{status}</span>;
}

export const PipelinesDagView: React.FC<Props> = ({
  nodes,
  canTrigger,
  canInjectChaos,
  running,
  onTrigger,
}) => {
  const [selectedId, setSelectedId] = useState<string>(nodes[0]?.asset_id || 'gold.mart_revenue_daily');
  const [triggerMode, setTriggerMode] = useState('incremental');
  const [chaosProfile, setChaosProfile] = useState('clean');
  const [schemaPolicy, setSchemaPolicy] = useState('additive_evolve');
  const [batchSize, setBatchSize] = useState(120);
  const [ghReposInput, setGhReposInput] = useState('duckdb/duckdb');
  const [ghMaxPages, setGhMaxPages] = useState(1);
  const [ghSyncing, setGhSyncing] = useState(false);
  const [ghResultMsg, setGhResultMsg] = useState<string | null>(null);
  const [sqlPreview, setSqlPreview] = useState<string | null>(null);
  const [watermarks, setWatermarks] = useState<
    Array<{ source_table: string; watermark_column: string; last_watermark_value: string; total_rows_ingested: number }>
  >([]);

  const selectedNode = nodes.find((n) => n.asset_id === selectedId) || nodes[0];

  useEffect(() => {
    api.watermarks().then(setWatermarks).catch(() => {});
  }, [nodes]);

  useEffect(() => {
    if (selectedNode?.sql_file) {
      api
        .modelSql(selectedNode.asset_id)
        .then((res) => setSqlPreview(res.sql))
        .catch(() => setSqlPreview(null));
    } else {
      setSqlPreview(null);
    }
  }, [selectedNode?.asset_id, selectedNode?.sql_file]);

  const handleRun = async () => {
    await onTrigger({
      trigger_mode: triggerMode,
      chaos_profile: chaosProfile,
      schema_policy: schemaPolicy,
      batch_size: batchSize,
    });
  };

  const handleGitHubSync = async () => {
    const repos = ghReposInput
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    if (repos.length === 0) return;
    setGhSyncing(true);
    setGhResultMsg(null);
    try {
      const res = await api.syncGitHub({
        repos,
        max_pages: ghMaxPages,
        per_page: 25,
        use_watermark: true,
      });
      setGhResultMsg(
        `GitHub Sync ${res.run.status}: ${res.telemetry.pr_rows_extracted} PRs & ${res.telemetry.commit_rows_extracted} commits across ${res.telemetry.pages_fetched} page(s) (ETag 304 hits: ${res.telemetry.not_modified_hits}, Rate limit remaining: ${res.telemetry.rate_limit_remaining ?? 'N/A'}).`
      );
      api.watermarks().then(setWatermarks).catch(() => {});
    } catch (e: unknown) {
      setGhResultMsg(e instanceof Error ? e.message : 'GitHub REST API sync failed');
    } finally {
      setGhSyncing(false);
    }
  };

  return (
    <div>
      <div className="lf-page-head">
        <div>
          <h1 className="lf-page-title">Medallion DAG orchestrator</h1>
          <p className="lf-page-finding">
            Topological execution graph with high-watermark bookmarks, retries, and a Silver Quality Gate circuit breaker.
          </p>
        </div>
      </div>

      {/* Pipeline Trigger Control Bar */}
      <div className="lf-card lf-section">
        <div className="lf-section-head" style={{ marginBottom: 14 }}>
          <div>
            <h2 className="lf-section-title">Run configuration & chaos simulator</h2>
            <p className="lf-section-sub">
              Test idempotency, additive/breaking schema drift, or poison pills directly against DuckDB & Parquet.
            </p>
          </div>
        </div>
        <div className="lf-actions-row">
          <div>
            <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 4 }}>Trigger mode</div>
            <select className="lf-select" value={triggerMode} onChange={(e) => setTriggerMode(e.target.value)}>
              <option value="incremental">Incremental (watermark)</option>
              <option value="full_refresh">Full refresh</option>
              <option value="backfill">Backfill window</option>
            </select>
          </div>
          <div>
            <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 4 }}>Chaos scenario</div>
            <select
              className="lf-select"
              value={chaosProfile}
              disabled={!canInjectChaos}
              onChange={(e) => setChaosProfile(e.target.value)}
            >
              <option value="clean">Clean production batch</option>
              <option value="duplicate_storm">Duplicate webhook storm (25% dups)</option>
              <option value="late_arriving">Late-arriving events (5–12 days old)</option>
              <option value="schema_drift_additive">Schema drift — additive columns</option>
              <option value="schema_drift_breaking">Schema drift — breaking type/missing col</option>
              <option value="poison_pill">Poison pill + orphan FK (trips Quality Gate)</option>
              <option value="mixed_chaos">Mixed production chaos</option>
            </select>
          </div>
          <div>
            <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 4 }}>Schema evolution policy</div>
            <select className="lf-select" value={schemaPolicy} onChange={(e) => setSchemaPolicy(e.target.value)}>
              <option value="additive_evolve">Additive evolve (register vN+1)</option>
              <option value="strict">Strict contract (reject any drift)</option>
              <option value="quarantine_drift">Quarantine drift to DLQ</option>
            </select>
          </div>
          <div>
            <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 4 }}>Order batch size</div>
            <input
              type="number"
              className="lf-input num"
              style={{ width: 96 }}
              min={10}
              max={2000}
              value={batchSize}
              onChange={(e) => setBatchSize(Number(e.target.value) || 80)}
            />
          </div>
          <div style={{ alignSelf: 'flex-end' }}>
            <button
              className="lf-btn lf-btn-primary"
              disabled={!canTrigger || running}
              onClick={handleRun}
            >
              {running ? 'Executing DAG…' : 'Trigger pipeline'}
            </button>
          </div>
        </div>
      </div>

      {/* Live GitHub REST API Connector Bar */}
      <div className="lf-card lf-section">
        <div className="lf-section-head" style={{ marginBottom: 12 }}>
          <div>
            <h2 className="lf-section-title">Live GitHub REST API connector (DORA metrics)</h2>
            <p className="lf-section-sub">
              Pulls real Pull Requests &amp; Commits via Link-header pagination, ETag caching, and ?since= watermarks into{' '}
              <span className="mono">gold.mart_dora_engineering_metrics</span>.
            </p>
          </div>
        </div>
        <div className="lf-actions-row">
          <div>
            <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 4 }}>Repositories (owner/repo, comma-separated)</div>
            <input
              type="text"
              className="lf-input mono"
              style={{ width: 280 }}
              value={ghReposInput}
              onChange={(e) => setGhReposInput(e.target.value)}
              placeholder="duckdb/duckdb, pola-rs/polars"
            />
          </div>
          <div>
            <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 4 }}>Max pages / endpoint</div>
            <input
              type="number"
              className="lf-input num"
              style={{ width: 90 }}
              min={1}
              max={5}
              value={ghMaxPages}
              onChange={(e) => setGhMaxPages(Number(e.target.value) || 1)}
            />
          </div>
          <div style={{ alignSelf: 'flex-end' }}>
            <button
              className="lf-btn"
              disabled={!canTrigger || ghSyncing}
              onClick={handleGitHubSync}
            >
              {ghSyncing ? 'Syncing GitHub API…' : 'Sync live GitHub repos'}
            </button>
          </div>
        </div>
        {ghResultMsg && (
          <div className="lf-notice lf-notice-warn" style={{ marginTop: 12, marginBottom: 0 }}>
            {ghResultMsg}
          </div>
        )}
      </div>

      {/* Signature 4-Column Medallion DAG Canvas */}
      <div className="lf-dag-columns lf-section">
        {LAYERS.map((col) => {
          const colNodes = nodes.filter((n) => n.layer === col.key);
          return (
            <div className="lf-dag-col" key={col.key}>
              <div className="lf-dag-col-head">
                <span>{col.label}</span>
                <span className="num" style={{ color: 'var(--muted)' }}>
                  {colNodes.length}
                </span>
              </div>
              {colNodes.map((node) => {
                const st = node.latest_execution?.status;
                const isBlocked = st === 'BLOCKED_BY_QUALITY_GATE' || st === 'FAILED';
                return (
                  <button
                    key={node.asset_id}
                    className={`lf-dag-node ${selectedNode?.asset_id === node.asset_id ? 'is-selected' : ''} ${
                      isBlocked ? 'is-blocked' : ''
                    }`}
                    onClick={() => setSelectedId(node.asset_id)}
                  >
                    <div className="lf-dag-node-name">{node.asset_id.split('.')[1]}</div>
                    <div className="lf-dag-node-meta">
                      {nodeStatusPill(st)}
                      <span className="mono">
                        {node.latest_execution ? `${node.latest_execution.rows_out} rows` : '—'}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          );
        })}
      </div>

      {/* Selected Node Inspector + High-Watermark Table */}
      <div className="lf-grid-2">
        {selectedNode && (
          <div className="lf-card">
            <div className="lf-section-head">
              <div>
                <h2 className="lf-section-title mono">{selectedNode.asset_id}</h2>
                <p className="lf-section-sub">{selectedNode.description}</p>
              </div>
              {nodeStatusPill(selectedNode.latest_execution?.status)}
            </div>
            <table className="lf-table" style={{ marginBottom: 14 }}>
              <tbody>
                <tr>
                  <td style={{ color: 'var(--muted)' }}>Owner</td>
                  <td className="mono">{selectedNode.owner}</td>
                </tr>
                <tr>
                  <td style={{ color: 'var(--muted)' }}>Tier & SLA</td>
                  <td className="num">
                    {selectedNode.tier} · {selectedNode.sla_seconds}s
                  </td>
                </tr>
                <tr>
                  <td style={{ color: 'var(--muted)' }}>Upstream dependencies</td>
                  <td className="mono">
                    {selectedNode.upstream.length > 0 ? selectedNode.upstream.join(', ') : 'Source feed (root)'}
                  </td>
                </tr>
                <tr>
                  <td style={{ color: 'var(--muted)' }}>Latest execution log</td>
                  <td>{selectedNode.latest_execution?.message || 'Not yet executed'}</td>
                </tr>
              </tbody>
            </table>
            {sqlPreview && (
              <div>
                <div style={{ fontSize: 12, fontWeight: 500, color: 'var(--muted)', marginBottom: 6 }}>
                  DuckDB SQL model ({selectedNode.sql_file})
                </div>
                <pre className="lf-pre" style={{ maxHeight: 260 }}>
                  {sqlPreview}
                </pre>
              </div>
            )}
          </div>
        )}

        <div className="lf-card">
          <div className="lf-section-head">
            <div>
              <h2 className="lf-section-title">Incremental high-watermark cursors</h2>
              <p className="lf-section-sub">ACID-persisted extraction bookmarks per source feed</p>
            </div>
          </div>
          {watermarks.length === 0 ? (
            <div className="lf-empty">No watermarks recorded yet.</div>
          ) : (
            <div className="lf-table-wrap">
              <table className="lf-table">
                <thead>
                  <tr>
                    <th>Source table</th>
                    <th>Watermark column</th>
                    <th className="num">Cumulative rows</th>
                    <th>Cursor timestamp (UTC)</th>
                  </tr>
                </thead>
                <tbody>
                  {watermarks.map((w) => (
                    <tr key={w.source_table}>
                      <td className="mono">{w.source_table}</td>
                      <td className="mono">{w.watermark_column}</td>
                      <td className="num mono">{w.total_rows_ingested.toLocaleString()}</td>
                      <td className="mono" style={{ fontSize: 12, color: 'var(--muted)' }}>
                        {w.last_watermark_value.slice(0, 19)}Z
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
