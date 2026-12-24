import React, { useEffect, useState } from 'react';
import { api, AssetProfile, CatalogAssetItem, SqlWorkbenchResult } from '../api/client';

interface Props {
  initialMode: 'catalog' | 'workbench';
  userRole: string;
}

export const CatalogWorkbenchView: React.FC<Props> = ({ initialMode, userRole }) => {
  const [mode, setMode] = useState<'catalog' | 'workbench'>(initialMode);
  const [assets, setAssets] = useState<CatalogAssetItem[]>([]);
  const [selectedAssetId, setSelectedAssetId] = useState<string>('silver.dim_customers_scd2');
  const [profile, setProfile] = useState<AssetProfile | null>(null);
  const [samples, setSamples] = useState<Array<{ title: string; layer: string; sql: string }>>([]);
  const [sql, setSql] = useState<string>(
    'SELECT order_date, channel, customer_region, order_count, net_revenue_usd, net_margin_usd\nFROM gold.mart_revenue_daily\nORDER BY order_date DESC\nLIMIT 25'
  );
  const [queryResult, setQueryResult] = useState<SqlWorkbenchResult | null>(null);
  const [queryError, setQueryError] = useState<string | null>(null);
  const [runningQuery, setRunningQuery] = useState(false);

  useEffect(() => {
    setMode(initialMode);
  }, [initialMode]);

  useEffect(() => {
    api.catalogAssets().then(setAssets).catch(() => {});
    api.workbenchSamples().then(setSamples).catch(() => {});
  }, []);

  useEffect(() => {
    if (!selectedAssetId) return;
    api
      .assetProfile(selectedAssetId)
      .then(setProfile)
      .catch(() => setProfile(null));
  }, [selectedAssetId]);

  const handleRunSql = async (overrideSql?: string) => {
    const targetSql = overrideSql ?? sql;
    setRunningQuery(true);
    setQueryError(null);
    try {
      const res = await api.runWorkbenchQuery(targetSql, 150);
      setQueryResult(res);
    } catch (e: unknown) {
      setQueryResult(null);
      setQueryError(e instanceof Error ? e.message : 'Query blocked or failed');
    } finally {
      setRunningQuery(false);
    }
  };

  return (
    <div>
      <div className="lf-page-head">
        <div>
          <h1 className="lf-page-title">
            {mode === 'catalog' ? 'Governance catalog & live profiling' : 'AST-validated SQL workbench'}
          </h1>
          <p className="lf-page-finding">
            {mode === 'catalog'
              ? `Role '${userRole}' enforces automatic PII masking and schema ownership tracking across ${assets.length} Lakehouse assets.`
              : `Read-only DuckDB query runner protected by sqlglot AST whitelist (DDL/DML & filesystem reads blocked).`}
          </p>
        </div>
      </div>

      <div className="lf-tabs">
        <button
          className={`lf-tab ${mode === 'catalog' ? 'is-active' : ''}`}
          onClick={() => setMode('catalog')}
        >
          Governance catalog ({assets.length})
        </button>
        <button
          className={`lf-tab ${mode === 'workbench' ? 'is-active' : ''}`}
          onClick={() => setMode('workbench')}
        >
          Safe SQL workbench
        </button>
      </div>

      {mode === 'catalog' ? (
        <div className="lf-grid-2">
          <div className="lf-card">
            <div className="lf-section-head">
              <div>
                <h2 className="lf-section-title">Registered Medallion assets</h2>
                <p className="lf-section-sub">Select a dataset to compute live DuckDB column statistics</p>
              </div>
            </div>
            <div className="lf-table-wrap">
              <table className="lf-table">
                <thead>
                  <tr>
                    <th>Asset</th>
                    <th>Tier</th>
                    <th className="num">Rows</th>
                    <th>Governance</th>
                  </tr>
                </thead>
                <tbody>
                  {assets
                    .filter((a) => a.layer !== 'quality_gate')
                    .map((a) => (
                      <tr
                        key={a.asset_id}
                        onClick={() => setSelectedAssetId(a.asset_id)}
                        style={{
                          cursor: 'pointer',
                          background: selectedAssetId === a.asset_id ? 'var(--raised)' : undefined,
                        }}
                      >
                        <td>
                          <div className="mono" style={{ fontWeight: 500 }}>
                            {a.asset_id}
                          </div>
                          <div style={{ fontSize: 12, color: 'var(--muted)' }}>{a.owner}</div>
                        </td>
                        <td>
                          <span className="lf-pill lf-pill-neutral">{a.tier}</span>
                        </td>
                        <td className="num mono">{a.row_count.toLocaleString()}</td>
                        <td>
                          {a.pii_columns.length > 0 ? (
                            <span className="lf-pill lf-pill-warning">
                              PII ({a.pii_columns.length})
                            </span>
                          ) : (
                            <span className="lf-pill lf-pill-positive">CLEAN</span>
                          )}
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="lf-card">
            {!profile ? (
              <div className="lf-empty">Select a materialized asset to view column profiling and sample records.</div>
            ) : (
              <div>
                <div className="lf-section-head">
                  <div>
                    <h2 className="lf-section-title mono">{profile.asset_id}</h2>
                    <p className="lf-section-sub num">
                      {profile.row_count.toLocaleString()} rows · {(profile.size_bytes / 1024).toFixed(1)} KB
                    </p>
                  </div>
                  <span
                    className={
                      profile.pii_masked ? 'lf-pill lf-pill-positive' : 'lf-pill lf-pill-warning'
                    }
                  >
                    {profile.pii_masked ? 'PII MASKED FOR ROLE' : 'PII UNMASKED (ADMIN)'}
                  </span>
                </div>

                {profile.columns.length === 0 ? (
                  <div className="lf-empty">No Parquet snapshot materialized yet for this dataset.</div>
                ) : (
                  <>
                    <div className="lf-table-wrap" style={{ marginBottom: 16 }}>
                      <table className="lf-table">
                        <thead>
                          <tr>
                            <th>Column</th>
                            <th>Type</th>
                            <th className="num">Null %</th>
                            <th className="num">Distinct</th>
                          </tr>
                        </thead>
                        <tbody>
                          {profile.columns.map((c) => (
                            <tr key={c.name}>
                              <td className="mono">
                                {c.name}{' '}
                                {c.is_pii && (
                                  <span className="lf-pill lf-pill-warning" style={{ height: 18, fontSize: 10 }}>
                                    PII
                                  </span>
                                )}
                              </td>
                              <td className="mono" style={{ fontSize: 12, color: 'var(--muted)' }}>
                                {c.dtype}
                              </td>
                              <td className="num mono">{c.null_pct.toFixed(1)}%</td>
                              <td className="num mono">{c.distinct_count.toLocaleString()}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>

                    {profile.sample_rows.length > 0 && (
                      <div>
                        <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--muted)', marginBottom: 6 }}>
                          Sample rows (top 5, RBAC-scoped)
                        </div>
                        <pre className="lf-pre" style={{ maxHeight: 220 }}>
                          {JSON.stringify(profile.sample_rows.slice(0, 5), null, 2)}
                        </pre>
                      </div>
                    )}
                  </>
                )}
              </div>
            )}
          </div>
        </div>
      ) : (
        <div className="lf-card">
          <div className="lf-section-head">
            <div>
              <h2 className="lf-section-title">DuckDB read-only SQL query editor</h2>
              <p className="lf-section-sub">
                Every query is AST-verified via <span className="mono">sqlglot</span> and executed inside a tenant-isolated memory session.
              </p>
            </div>
            <div className="lf-actions-row">
              <button
                className="lf-btn"
                onClick={() => {
                  const malicious = "SELECT * FROM read_parquet('/etc/passwd')";
                  setSql(malicious);
                  handleRunSql(malicious);
                }}
              >
                Test SQLi / file-read block
              </button>
              <button
                className="lf-btn lf-btn-primary"
                disabled={runningQuery}
                onClick={() => handleRunSql()}
              >
                {runningQuery ? 'Running…' : 'Execute query'}
              </button>
            </div>
          </div>

          <div className="lf-actions-row" style={{ marginBottom: 12 }}>
            {samples.map((s) => (
              <button
                key={s.title}
                className="lf-btn"
                style={{ height: 28, fontSize: 12 }}
                onClick={() => {
                  setSql(s.sql);
                  handleRunSql(s.sql);
                }}
              >
                {s.title}
              </button>
            ))}
          </div>

          <textarea
            className="lf-code-editor"
            value={sql}
            onChange={(e) => setSql(e.target.value)}
            spellCheck={false}
          />

          {queryError && (
            <div className="lf-notice lf-notice-error" style={{ marginTop: 14 }}>
              <strong>Security / Execution Guard:</strong> {queryError}
            </div>
          )}

          {queryResult && (
            <div style={{ marginTop: 18 }}>
              <div className="lf-section-head" style={{ marginBottom: 8 }}>
                <span style={{ fontSize: 13, color: 'var(--muted)' }}>
                  Returned <strong className="num">{queryResult.row_count}</strong> row(s) in{' '}
                  <strong className="mono">{queryResult.execution_ms} ms</strong> · Layers:{' '}
                  <span className="mono">{queryResult.accessible_layers.join(', ')}</span>
                </span>
                <span
                  className={
                    queryResult.pii_masked ? 'lf-pill lf-pill-positive' : 'lf-pill lf-pill-warning'
                  }
                >
                  {queryResult.pii_masked ? 'PII MASKED' : 'UNMASKED (ADMIN)'}
                </span>
              </div>
              <div className="lf-table-wrap">
                <table className="lf-table">
                  <thead>
                    <tr>
                      {queryResult.columns.map((col) => (
                        <th key={col} className="mono">
                          {col}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {queryResult.rows.map((row, idx) => (
                      <tr key={idx}>
                        {queryResult.columns.map((col) => (
                          <td key={col} className="mono" style={{ fontSize: 12 }}>
                            {row[col] === null || row[col] === undefined ? '—' : String(row[col])}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
