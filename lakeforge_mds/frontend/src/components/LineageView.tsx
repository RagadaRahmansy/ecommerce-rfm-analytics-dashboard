import React, { useEffect, useState } from 'react';
import { api, ImpactAnalysis, LineageGraph } from '../api/client';

export const LineageView: React.FC = () => {
  const [graph, setGraph] = useState<LineageGraph | null>(null);
  const [selectedTarget, setSelectedTarget] = useState<string>('bronze.orders.gross_amount');
  const [impact, setImpact] = useState<ImpactAnalysis | null>(null);
  const [filterText, setFilterText] = useState('');
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .lineageGraph()
      .then((g) => {
        setGraph(g);
      })
      .catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    if (!selectedTarget) return;
    api
      .impactAnalysis(selectedTarget)
      .then(setImpact)
      .catch((e) => setError(e.message));
  }, [selectedTarget]);

  if (error) {
    return <div className="lf-notice lf-notice-error">{error}</div>;
  }

  if (!graph) {
    return <div className="lf-empty">Parsing DuckDB SQL models with sqlglot AST…</div>;
  }

  const filteredTables = graph.tables.filter(
    (t) =>
      t.layer !== 'quality_gate' &&
      (t.asset_id.toLowerCase().includes(filterText.toLowerCase()) ||
        t.columns.some((c) => c.column_name.toLowerCase().includes(filterText.toLowerCase())))
  );

  const upstreamSet = new Set(impact?.upstream || []);
  const downstreamSet = new Set(impact?.downstream || []);

  return (
    <div>
      <div className="lf-page-head">
        <div>
          <h1 className="lf-page-title">Column-level AST lineage</h1>
          <p className="lf-page-finding">
            Extracted automatically via <span className="mono">sqlglot</span> from live DuckDB SQL models — click any column to trace upstream provenance and downstream blast radius.
          </p>
        </div>
        <input
          className="lf-input"
          style={{ width: 260 }}
          placeholder="Filter table or column…"
          value={filterText}
          onChange={(e) => setFilterText(e.target.value)}
        />
      </div>

      <div className="lf-kpi-strip" style={{ gridTemplateColumns: 'repeat(4, 1fr)' }}>
        <div className="lf-kpi-cell">
          <div className="lf-kpi-label">Tracked tables</div>
          <div className="lf-kpi-value num">{graph.stats.total_tables}</div>
        </div>
        <div className="lf-kpi-cell">
          <div className="lf-kpi-label">Tracked columns</div>
          <div className="lf-kpi-value num">{graph.stats.total_columns}</div>
        </div>
        <div className="lf-kpi-cell">
          <div className="lf-kpi-label">AST column edges</div>
          <div className="lf-kpi-value num">{graph.stats.total_column_edges}</div>
        </div>
        <div className="lf-kpi-cell">
          <div className="lf-kpi-label">Selected blast radius</div>
          <div className="lf-kpi-value num" style={{ color: 'var(--accent)' }}>
            {impact ? impact.blast_radius_count : 0}
            <span className="lf-kpi-unit">downstream cols</span>
          </div>
        </div>
      </div>

      {/* Blast Radius Detail Card */}
      {impact && (
        <div className="lf-card lf-section">
          <div className="lf-section-head">
            <div>
              <h2 className="lf-section-title mono">{impact.target_id}</h2>
              <p className="lf-section-sub">
                {impact.impacted_gold_marts.length > 0
                  ? `Breaking this field impacts Gold marts: ${impact.impacted_gold_marts.join(', ')}`
                  : 'Terminal or non-Gold column; inspect upstream dependencies below.'}
              </p>
            </div>
            <div className="lf-actions-row">
              {impact.is_pii && <span className="lf-pill lf-pill-warning">PII PROPAGATED</span>}
              <span className="lf-pill lf-pill-neutral">{impact.target_type.toUpperCase()}</span>
            </div>
          </div>

          {impact.expression_sql && (
            <div style={{ marginBottom: 14 }}>
              <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 4 }}>
                AST transformation expression
              </div>
              <pre className="lf-pre">{impact.expression_sql}</pre>
            </div>
          )}

          <div className="lf-grid-2">
            <div>
              <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--muted)', marginBottom: 6 }}>
                Upstream provenance ({impact.upstream.length})
              </div>
              {impact.upstream.length === 0 ? (
                <div className="lf-empty">Root source contract column.</div>
              ) : (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                  {impact.upstream.map((u) => (
                    <button
                      key={u}
                      className="lf-btn"
                      style={{ height: 26, fontSize: 12 }}
                      onClick={() => setSelectedTarget(u)}
                    >
                      <span className="mono">{u}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
            <div>
              <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--muted)', marginBottom: 6 }}>
                Downstream blast radius ({impact.downstream.length})
              </div>
              {impact.downstream.length === 0 ? (
                <div className="lf-empty">Leaf column — no downstream consumers.</div>
              ) : (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                  {impact.downstream.map((d) => (
                    <button
                      key={d}
                      className="lf-btn"
                      style={{ height: 26, fontSize: 12, borderColor: 'var(--accent)' }}
                      onClick={() => setSelectedTarget(d)}
                    >
                      <span className="mono">{d}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* 3-Layer Interactive Column Matrix */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 16 }}>
        {(['bronze', 'silver', 'gold'] as const).map((layer) => (
          <div key={layer} className="lf-dag-col">
            <div className="lf-dag-col-head">
              <span style={{ textTransform: 'capitalize' }}>{layer} layer columns</span>
              <span className="num" style={{ color: 'var(--muted)' }}>
                {filteredTables.filter((t) => t.layer === layer).length} tables
              </span>
            </div>
            {filteredTables
              .filter((t) => t.layer === layer)
              .map((tbl) => (
                <div
                  key={tbl.asset_id}
                  style={{
                    background: 'var(--surface)',
                    border: '1px solid var(--border)',
                    borderRadius: 6,
                    padding: 10,
                    marginBottom: 10,
                  }}
                >
                  <div className="mono" style={{ fontSize: 12, fontWeight: 600, marginBottom: 6 }}>
                    {tbl.asset_id}
                  </div>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
                    {tbl.columns.map((col) => {
                      const isSel = selectedTarget === col.column_id;
                      const isUp = upstreamSet.has(col.column_id);
                      const isDown = downstreamSet.has(col.column_id);
                      return (
                        <button
                          key={col.column_id}
                          onClick={() => setSelectedTarget(col.column_id)}
                          style={{
                            display: 'flex',
                            justifyContent: 'space-between',
                            alignItems: 'center',
                            padding: '4px 8px',
                            borderRadius: 4,
                            border: isSel
                              ? '1px solid var(--accent)'
                              : isDown
                              ? '1px solid #1b6c80'
                              : isUp
                              ? '1px solid #2f70bb'
                              : '1px solid transparent',
                            background: isSel
                              ? '#e6f2f5'
                              : isDown
                              ? '#f0f8fa'
                              : isUp
                              ? '#eff5fc'
                              : 'transparent',
                            cursor: 'pointer',
                            textAlign: 'left',
                            fontFamily: 'var(--font-mono)',
                            fontSize: 12,
                            color: 'var(--text)',
                          }}
                        >
                          <span>{col.column_name}</span>
                          <span>
                            {col.is_pii && (
                              <span className="lf-pill lf-pill-warning" style={{ height: 18, fontSize: 10 }}>
                                PII
                              </span>
                            )}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              ))}
          </div>
        ))}
      </div>
    </div>
  );
};
