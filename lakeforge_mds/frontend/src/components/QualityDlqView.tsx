import React, { useEffect, useState } from 'react';
import { api, QualityCheck, QuarantineBatch, SchemaVersion } from '../api/client';

interface Props {
  canResolveDlq: boolean;
  onRefreshGlobal: () => void;
}

export const QualityDlqView: React.FC<Props> = ({ canResolveDlq, onRefreshGlobal }) => {
  const [subTab, setSubTab] = useState<'checks' | 'dlq' | 'schemas'>('checks');
  const [checks, setChecks] = useState<QualityCheck[]>([]);
  const [batches, setBatches] = useState<QuarantineBatch[]>([]);
  const [schemas, setSchemas] = useState<SchemaVersion[]>([]);
  const [resolvingId, setResolvingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadAll = async () => {
    try {
      const [c, q, s] = await Promise.all([
        api.qualityChecks(),
        api.quarantineBatches(),
        api.schemaRegistry(),
      ]);
      setChecks(c);
      setBatches(q);
      setSchemas(s);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to load quality telemetry');
    }
  };

  useEffect(() => {
    loadAll();
  }, []);

  const handleResolve = async (batchId: string, action: 'approve_discard' | 'reprocess_cleaned') => {
    setResolvingId(batchId);
    setError(null);
    try {
      const note =
        action === 'approve_discard'
          ? 'Verified poison/corrupt payload; discarded via Control Plane.'
          : 'Upstream source patched; marked for replay.';
      await api.resolveQuarantine(batchId, action, note);
      await loadAll();
      onRefreshGlobal();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to resolve batch');
    } finally {
      setResolvingId(null);
    }
  };

  const openBatches = batches.filter((b) => b.status === 'OPEN');
  const failedChecks = checks.filter((c) => !c.passed);

  return (
    <div>
      <div className="lf-page-head">
        <div>
          <h1 className="lf-page-title">Data quality, DLQ & schema registry</h1>
          <p className="lf-page-finding">
            {failedChecks.length > 0
              ? `${failedChecks.length} quality check failure(s) and ${openBatches.length} open quarantine batch(es) recorded.`
              : `All ${checks.length} evaluated checks passed; ${schemas.length} schema contract version(s) registered.`}
          </p>
        </div>
        <button className="lf-btn" onClick={loadAll}>
          Refresh telemetry
        </button>
      </div>

      {error && <div className="lf-notice lf-notice-error">{error}</div>}

      <div className="lf-tabs">
        <button
          className={`lf-tab ${subTab === 'checks' ? 'is-active' : ''}`}
          onClick={() => setSubTab('checks')}
        >
          Quality checks ({checks.length})
        </button>
        <button
          className={`lf-tab ${subTab === 'dlq' ? 'is-active' : ''}`}
          onClick={() => setSubTab('dlq')}
        >
          Quarantine DLQ ({openBatches.length} open)
        </button>
        <button
          className={`lf-tab ${subTab === 'schemas' ? 'is-active' : ''}`}
          onClick={() => setSubTab('schemas')}
        >
          Schema registry ({schemas.length})
        </button>
      </div>

      {subTab === 'checks' && (
        <div className="lf-card">
          {checks.length === 0 ? (
            <div className="lf-empty">No quality checks evaluated yet.</div>
          ) : (
            <div className="lf-table-wrap">
              <table className="lf-table">
                <thead>
                  <tr>
                    <th>Asset</th>
                    <th>Rule</th>
                    <th>Type</th>
                    <th>Severity</th>
                    <th>Outcome</th>
                    <th className="num">Metric</th>
                    <th>Threshold</th>
                  </tr>
                </thead>
                <tbody>
                  {checks.map((c) => (
                    <tr key={c.id}>
                      <td className="mono">{c.asset_id}</td>
                      <td className="mono">{c.rule_name}</td>
                      <td>{c.rule_type}</td>
                      <td>
                        <span
                          className={
                            c.severity === 'CRITICAL' ? 'lf-pill lf-pill-negative' : 'lf-pill lf-pill-warning'
                          }
                        >
                          {c.severity}
                        </span>
                      </td>
                      <td>
                        <span className={c.passed ? 'lf-pill lf-pill-positive' : 'lf-pill lf-pill-negative'}>
                          {c.passed ? 'PASS' : 'FAIL'}
                        </span>
                      </td>
                      <td className="num mono">{c.metric_value}</td>
                      <td style={{ color: 'var(--muted)' }}>{c.threshold_desc}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {subTab === 'dlq' && (
        <div className="lf-card">
          {batches.length === 0 ? (
            <div className="lf-empty">
              Quarantine Dead Letter Queue is empty. Trigger a Poison Pill or Breaking Schema Drift run to inspect DLQ isolation.
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
              {batches.map((b) => (
                <div
                  key={b.id}
                  style={{
                    border: '1px solid var(--border)',
                    borderRadius: 8,
                    padding: 16,
                    background: 'var(--surface)',
                  }}
                >
                  <div className="lf-section-head">
                    <div>
                      <span className="mono" style={{ fontWeight: 600 }}>
                        bronze.{b.source_table}
                      </span>{' '}
                      <span className="lf-pill lf-pill-negative">{b.row_count} quarantined rows</span>{' '}
                      <span
                        className={
                          b.status === 'OPEN' ? 'lf-pill lf-pill-warning' : 'lf-pill lf-pill-positive'
                        }
                      >
                        {b.status}
                      </span>
                      <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 4 }}>
                        Batch <span className="mono">{b.id.slice(0, 8)}</span> · Reasons:{' '}
                        <span className="mono">{JSON.stringify(b.reason_summary)}</span>
                      </div>
                    </div>
                    {b.status === 'OPEN' && canResolveDlq && (
                      <div className="lf-actions-row">
                        <button
                          className="lf-btn"
                          disabled={resolvingId === b.id}
                          onClick={() => handleResolve(b.id, 'approve_discard')}
                        >
                          Approve discard
                        </button>
                        <button
                          className="lf-btn lf-btn-primary"
                          disabled={resolvingId === b.id}
                          onClick={() => handleResolve(b.id, 'reprocess_cleaned')}
                        >
                          Mark reprocessed
                        </button>
                      </div>
                    )}
                  </div>
                  {b.sample_rows.length > 0 && (
                    <pre className="lf-pre" style={{ maxHeight: 160 }}>
                      {JSON.stringify(b.sample_rows.slice(0, 3), null, 2)}
                    </pre>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {subTab === 'schemas' && (
        <div className="lf-card">
          {schemas.length === 0 ? (
            <div className="lf-empty">No schema versions registered yet.</div>
          ) : (
            <div className="lf-table-wrap">
              <table className="lf-table">
                <thead>
                  <tr>
                    <th>Dataset</th>
                    <th className="num">Version</th>
                    <th>Evolution status</th>
                    <th className="num">Columns</th>
                    <th>Diff summary</th>
                    <th>State</th>
                  </tr>
                </thead>
                <tbody>
                  {schemas.map((s) => (
                    <tr key={s.id}>
                      <td className="mono">{s.dataset_name}</td>
                      <td className="num mono">v{s.version}</td>
                      <td>
                        <span
                          className={
                            s.evolution_status === 'ADDITIVE_EVOLVED'
                              ? 'lf-pill lf-pill-warning'
                              : 'lf-pill lf-pill-neutral'
                          }
                        >
                          {s.evolution_status}
                        </span>
                      </td>
                      <td className="num mono">{Object.keys(s.schema).length}</td>
                      <td className="mono" style={{ fontSize: 12, color: 'var(--muted)' }}>
                        {JSON.stringify(s.diff_summary)}
                      </td>
                      <td>
                        <span className={s.is_active ? 'lf-pill lf-pill-positive' : 'lf-pill lf-pill-neutral'}>
                          {s.is_active ? 'ACTIVE' : 'ARCHIVED'}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
