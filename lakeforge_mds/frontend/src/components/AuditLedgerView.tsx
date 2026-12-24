import React, { useEffect, useState } from 'react';
import { api, LedgerEntry } from '../api/client';

export const AuditLedgerView: React.FC = () => {
  const [entries, setEntries] = useState<LedgerEntry[]>([]);
  const [verification, setVerification] = useState<{
    total_entries: number;
    is_valid: boolean;
    broken_entry_ids: string[];
  } | null>(null);
  const [loading, setLoading] = useState(false);

  const loadLedger = async () => {
    setLoading(true);
    try {
      const [e, v] = await Promise.all([api.ledgerEntries(), api.verifyLedger()]);
      setEntries(e);
      setVerification(v);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadLedger();
  }, []);

  return (
    <div>
      <div className="lf-page-head">
        <div>
          <h1 className="lf-page-title">Immutable audit ledger</h1>
          <p className="lf-page-finding">
            Strictly append-only SHA-256 hash-chained ledger tracking every pipeline execution, schema evolution, quality circuit breaker, and governance mutation.
          </p>
        </div>
        <button className="lf-btn lf-btn-primary" disabled={loading} onClick={loadLedger}>
          {loading ? 'Verifying…' : 'Verify cryptographic chain'}
        </button>
      </div>

      {verification && (
        <div className="lf-kpi-strip" style={{ gridTemplateColumns: 'repeat(3, 1fr)' }}>
          <div className="lf-kpi-cell">
            <div className="lf-kpi-label">Hash-chain integrity</div>
            <div
              className="lf-kpi-value"
              style={{ color: verification.is_valid ? 'var(--positive)' : 'var(--negative)' }}
            >
              {verification.is_valid ? 'Verified intact' : 'Tamper detected'}
            </div>
          </div>
          <div className="lf-kpi-cell">
            <div className="lf-kpi-label">Immutable entries</div>
            <div className="lf-kpi-value num">{verification.total_entries}</div>
          </div>
          <div className="lf-kpi-cell">
            <div className="lf-kpi-label">Broken chain links</div>
            <div className="lf-kpi-value num">{verification.broken_entry_ids.length}</div>
          </div>
        </div>
      )}

      <div className="lf-card">
        {entries.length === 0 ? (
          <div className="lf-empty">No audit ledger entries yet.</div>
        ) : (
          <div className="lf-table-wrap">
            <table className="lf-table">
              <thead>
                <tr>
                  <th>Timestamp (UTC)</th>
                  <th>Event type</th>
                  <th>Entity</th>
                  <th>State delta</th>
                  <th>SHA-256 chain hash</th>
                </tr>
              </thead>
              <tbody>
                {entries.map((e) => (
                  <tr key={e.id}>
                    <td className="mono" style={{ fontSize: 12, color: 'var(--muted)' }}>
                      {e.created_at.slice(0, 19).replace('T', ' ')}
                    </td>
                    <td>
                      <span
                        className={
                          e.event_type.includes('CIRCUIT_BREAKER') || e.event_type.includes('BREAKING')
                            ? 'lf-pill lf-pill-negative'
                            : e.event_type.includes('QUARANTINE') || e.event_type.includes('EVOLVED')
                            ? 'lf-pill lf-pill-warning'
                            : 'lf-pill lf-pill-neutral'
                        }
                      >
                        {e.event_type}
                      </span>
                    </td>
                    <td className="mono" style={{ fontSize: 12 }}>
                      {e.entity_type}:{e.entity_id.slice(0, 14)}
                    </td>
                    <td className="mono" style={{ fontSize: 11, color: 'var(--muted)', maxWidth: 320 }}>
                      {JSON.stringify(e.new_state).slice(0, 110)}
                    </td>
                    <td className="mono" style={{ fontSize: 11, color: 'var(--accent)' }}>
                      {e.entry_hash.slice(0, 14)}…
                    </td>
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
