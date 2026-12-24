import React from 'react';
import { OverviewData } from '../api/client';

interface Props {
  data: OverviewData;
  canTrigger: boolean;
  canInjectChaos: boolean;
  running: boolean;
  onQuickTrigger: (chaosProfile: string) => void;
  onNavigate: (tab: string) => void;
}

function formatUsd(val: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 2,
  }).format(val);
}

function formatInt(val: number): string {
  return new Intl.NumberFormat('en-US').format(val);
}

function formatBytes(bytes: number): string {
  if (bytes === 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function statusPillClass(status: string): string {
  if (status === 'SUCCESS') return 'lf-pill lf-pill-positive';
  if (status === 'BLOCKED_BY_QUALITY_GATE' || status === 'FAILED') return 'lf-pill lf-pill-negative';
  if (status === 'PARTIAL_FAILURE') return 'lf-pill lf-pill-warning';
  return 'lf-pill lf-pill-neutral';
}

export const OverviewView: React.FC<Props> = ({
  data,
  canTrigger,
  canInjectChaos,
  running,
  onQuickTrigger,
  onNavigate,
}) => {
  const trend = data.gold_kpis.daily_trend;
  const maxRev = Math.max(...trend.map((d) => d.net_revenue_usd), 1);
  const yMax = Math.ceil((maxRev * 1.15) / 100) * 100 || 1000;

  const latestStatus = data.latest_run?.status ?? 'IDLE';
  const findingText =
    data.open_quarantine_batches > 0
      ? `${data.open_quarantine_rows} rows isolated in ${data.open_quarantine_batches} open quarantine batch(es); latest run ended ${latestStatus}.`
      : `All Medallion layers certified across ${data.total_runs} run(s) with ${data.quality_gate_pass_rate_pct}% Quality Gate pass rate.`;

  // Simple precision SVG line plot (Framed sheet rules: 4 faint horizontal gridlines, no y-axis line, 2px #1b6c80 line)
  const chartW = 680;
  const chartH = 200;
  const padL = 58;
  const padR = 36;
  const padT = 16;
  const padB = 28;
  const plotW = chartW - padL - padR;
  const plotH = chartH - padT - padB;

  const points = trend.map((d, i) => {
    const x = padL + (trend.length > 1 ? (i / (trend.length - 1)) * plotW : plotW / 2);
    const y = padT + plotH - (d.net_revenue_usd / yMax) * plotH;
    return { x, y, ...d };
  });

  const linePath =
    points.length > 0
      ? points.map((p, idx) => `${idx === 0 ? 'M' : 'L'} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' ')
      : '';

  const areaPath =
    points.length > 1
      ? `${linePath} L ${points[points.length - 1].x.toFixed(1)} ${(padT + plotH).toFixed(1)} L ${points[0].x.toFixed(1)} ${(padT + plotH).toFixed(1)} Z`
      : '';

  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((frac) => ({
    value: Math.round(yMax * frac),
    y: padT + plotH - frac * plotH,
  }));

  const totalLayerRows =
    (data.layer_rows.bronze || 0) + (data.layer_rows.silver || 0) + (data.layer_rows.gold || 0);

  return (
    <div>
      <div className="lf-page-head">
        <div>
          <h1 className="lf-page-title">Lakehouse overview</h1>
          <p className="lf-page-finding">{findingText}</p>
        </div>
        <div className="lf-actions-row">
          {canInjectChaos && (
            <button
              className="lf-btn"
              disabled={running}
              onClick={() => onQuickTrigger('poison_pill')}
            >
              {running ? 'Running…' : 'Simulate poison pill'}
            </button>
          )}
          {canTrigger && (
            <button
              className="lf-btn lf-btn-primary"
              disabled={running}
              onClick={() => onQuickTrigger('clean')}
            >
              {running ? 'Executing DAG…' : 'Run incremental ELT'}
            </button>
          )}
        </div>
      </div>

      {/* Divided KPI Strip (1 lead answer figure + 3 siblings) */}
      <div className="lf-kpi-strip" style={{ gridTemplateColumns: 'repeat(4, 1fr)' }}>
        <div className="lf-kpi-cell">
          <div className="lf-kpi-label">Gold certified net revenue</div>
          <div className="lf-kpi-value is-lead num">
            {formatUsd(data.gold_kpis.total_net_revenue_usd)}
          </div>
          <div className="lf-kpi-meta num">
            {formatInt(data.gold_kpis.total_orders)} orders · AOV {formatUsd(data.gold_kpis.avg_order_value_usd)}
          </div>
        </div>
        <div className="lf-kpi-cell">
          <div className="lf-kpi-label">Quality gate pass rate</div>
          <div className="lf-kpi-value num">
            {data.quality_gate_pass_rate_pct}
            <span className="lf-kpi-unit">%</span>
          </div>
          <div className="lf-kpi-meta num">Across {data.total_runs} pipeline run(s)</div>
        </div>
        <div className="lf-kpi-cell">
          <div className="lf-kpi-label">Open DLQ quarantine</div>
          <div
            className="lf-kpi-value num"
            style={{ color: data.open_quarantine_rows > 0 ? 'var(--negative)' : 'var(--text)' }}
          >
            {formatInt(data.open_quarantine_rows)}
            <span className="lf-kpi-unit">rows</span>
          </div>
          <div className="lf-kpi-meta">
            {data.open_quarantine_batches} open batch(es) awaiting review
          </div>
        </div>
        <div className="lf-kpi-cell">
          <div className="lf-kpi-label">Lakehouse footprint</div>
          <div className="lf-kpi-value num">
            {formatInt(totalLayerRows)}
            <span className="lf-kpi-unit">rows</span>
          </div>
          <div className="lf-kpi-meta num">
            {data.active_watermarks} active watermarks ·{' '}
            {formatBytes(
              (data.layer_bytes.bronze || 0) +
                (data.layer_bytes.silver || 0) +
                (data.layer_bytes.gold || 0)
            )}
          </div>
        </div>
      </div>

      {/* Primary Data Chart + Medallion Storage Breakdown */}
      <div className="lf-grid-2-1 lf-section">
        <div className="lf-card">
          <div className="lf-section-head">
            <div>
              <h2 className="lf-section-title">Daily certified net revenue</h2>
              <p className="lf-section-sub">
                Computed live from <span className="mono">gold.mart_revenue_daily</span> (USD normalized)
              </p>
            </div>
            <button className="lf-btn lf-btn-ghost" onClick={() => onNavigate('workbench')}>
              Open in SQL workbench
            </button>
          </div>
          {trend.length === 0 ? (
            <div className="lf-empty">No Gold mart snapshots yet. Trigger an incremental ELT run.</div>
          ) : (
            <svg viewBox={`0 0 ${chartW} ${chartH}`} style={{ width: '100%', height: 'auto', display: 'block' }}>
              {yTicks.map((t, i) => (
                <g key={i}>
                  <line
                    x1={padL}
                    x2={chartW - padR}
                    y1={t.y}
                    y2={t.y}
                    stroke={i === 0 ? '#d1d5db' : '#eef0f2'}
                    strokeWidth={i === 0 ? 1.5 : 1}
                  />
                  <text
                    x={padL - 8}
                    y={t.y + 4}
                    textAnchor="end"
                    fontSize="11"
                    fill="#5a5d60"
                    className="num"
                  >
                    ${t.value >= 1000 ? `${(t.value / 1000).toFixed(1)}k` : t.value}
                  </text>
                </g>
              ))}
              {areaPath && <path d={areaPath} fill="#1b6c80" fillOpacity={0.09} />}
              {linePath && (
                <path
                  d={linePath}
                  fill="none"
                  stroke="#1b6c80"
                  strokeWidth={2}
                  strokeLinejoin="miter"
                />
              )}
              {points.length === 1 && (
                <circle cx={points[0].x} cy={points[0].y} r={4} fill="#1b6c80" />
              )}
              {points.map((p, idx) => {
                const showLabel =
                  points.length <= 6 || idx === 0 || idx === points.length - 1 || idx === Math.floor(points.length / 2);
                return showLabel ? (
                  <text
                    key={p.order_date}
                    x={p.x}
                    y={chartH - 6}
                    textAnchor="middle"
                    fontSize="11"
                    fill="#5a5d60"
                    className="num"
                  >
                    {p.order_date}
                  </text>
                ) : null;
              })}
            </svg>
          )}
        </div>

        <div className="lf-card">
          <div className="lf-section-head">
            <div>
              <h2 className="lf-section-title">Medallion storage layers</h2>
              <p className="lf-section-sub">Hive Parquet + atomic DuckDB snapshots</p>
            </div>
          </div>
          <table className="lf-table">
            <thead>
              <tr>
                <th>Layer</th>
                <th className="num">Rows</th>
                <th className="num">Parquet size</th>
              </tr>
            </thead>
            <tbody>
              {(['bronze', 'silver', 'gold'] as const).map((lyr) => (
                <tr key={lyr}>
                  <td style={{ textTransform: 'capitalize', fontWeight: 500 }}>{lyr}</td>
                  <td className="num mono">{formatInt(data.layer_rows[lyr] || 0)}</td>
                  <td className="num mono">{formatBytes(data.layer_bytes[lyr] || 0)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div style={{ marginTop: 14, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span style={{ fontSize: 12, color: 'var(--muted)' }}>
              Gold net margin: <strong className="num">{formatUsd(data.gold_kpis.total_net_margin_usd)}</strong>
            </span>
            <button className="lf-btn lf-btn-ghost" onClick={() => onNavigate('catalog')}>
              Inspect catalog
            </button>
          </div>
        </div>
      </div>

      {/* Recent Pipeline Runs */}
      <div className="lf-card">
        <div className="lf-section-head">
          <div>
            <h2 className="lf-section-title">Recent pipeline runs</h2>
            <p className="lf-section-sub">Latest DAG executions for workspace {data.tenant_slug}</p>
          </div>
          <button className="lf-btn" onClick={() => onNavigate('pipelines')}>
            Open DAG orchestrator
          </button>
        </div>
        {data.recent_runs.length === 0 ? (
          <div className="lf-empty">No pipeline executions recorded yet.</div>
        ) : (
          <div className="lf-table-wrap">
            <table className="lf-table">
              <thead>
                <tr>
                  <th>Run ID</th>
                  <th>Mode</th>
                  <th>Chaos profile</th>
                  <th>Status</th>
                  <th className="num">Ingested</th>
                  <th className="num">Quarantined</th>
                  <th className="num">Duration</th>
                </tr>
              </thead>
              <tbody>
                {data.recent_runs.map((r) => (
                  <tr key={r.id}>
                    <td className="mono">{r.id.slice(0, 8)}…</td>
                    <td>{r.trigger_mode}</td>
                    <td className="mono">{r.chaos_profile}</td>
                    <td>
                      <span className={statusPillClass(r.status)}>{r.status}</span>
                    </td>
                    <td className="num mono">{formatInt(r.total_rows_ingested)}</td>
                    <td
                      className="num mono"
                      style={{ color: r.total_rows_quarantined > 0 ? 'var(--negative)' : 'var(--muted)' }}
                    >
                      {formatInt(r.total_rows_quarantined)}
                    </td>
                    <td className="num mono">{r.duration_ms.toFixed(0)} ms</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
};
