import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  Database,
  GitBranch,
  LogOut,
  Search,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Workflow,
} from 'lucide-react';
import { api, DagNode, OverviewData, UserProfile } from './api/client';
import { OverviewView } from './components/OverviewView';
import { PipelinesDagView } from './components/PipelinesDagView';
import { LineageView } from './components/LineageView';
import { QualityDlqView } from './components/QualityDlqView';
import { CatalogWorkbenchView } from './components/CatalogWorkbenchView';
import { AuditLedgerView } from './components/AuditLedgerView';

type NavTab = 'overview' | 'pipelines' | 'lineage' | 'quality' | 'catalog' | 'workbench' | 'ledger';

const LakeForgeMark: React.FC = () => (
  <svg className="lf-logo-mark" viewBox="0 0 24 24" fill="none" aria-hidden="true">
    <rect x="2" y="3" width="20" height="4.5" rx="1.5" fill="#1b6c80" />
    <rect x="2" y="9.75" width="14" height="4.5" rx="1.5" fill="#1b6c80" fillOpacity="0.65" />
    <rect x="2" y="16.5" width="9" height="4.5" rx="1.5" fill="#1b6c80" fillOpacity="0.35" />
    <circle cx="19" cy="18.75" r="2.25" fill="#1b6c80" />
  </svg>
);

export const App: React.FC = () => {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [authError, setAuthError] = useState<string | null>(null);
  const [authLoading, setAuthLoading] = useState(false);

  const [activeTab, setActiveTab] = useState<NavTab>('overview');
  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [dagNodes, setDagNodes] = useState<DagNode[]>([]);
  const [runningPipeline, setRunningPipeline] = useState(false);
  const [globalNotice, setGlobalNotice] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState('');

  const refreshCore = useCallback(async () => {
    try {
      const [ov, dg] = await Promise.all([api.overview(), api.dag()]);
      setOverview(ov);
      setDagNodes(dg.nodes);
    } catch (e: unknown) {
      setGlobalNotice(e instanceof Error ? e.message : 'Failed to refresh Lakehouse state');
    }
  }, []);

  const performLogin = async (loginEmail: string, loginPass: string) => {
    setAuthLoading(true);
    setAuthError(null);
    try {
      const res = await api.login(loginEmail, loginPass);
      api.setToken(res.access_token);
      setUser(res.user);
      await refreshCore();
    } catch (e: unknown) {
      setAuthError(e instanceof Error ? e.message : 'Authentication failed');
    } finally {
      setAuthLoading(false);
    }
  };

  const handleTrigger = async (params: {
    trigger_mode: string;
    chaos_profile: string;
    schema_policy: string;
    batch_size: number;
  }) => {
    setRunningPipeline(true);
    setGlobalNotice(null);
    try {
      const res = await api.triggerPipeline(params);
      setGlobalNotice(
        `Run ${res.run.id.slice(0, 8)} finished [${res.run.status}] — ${res.run.total_rows_ingested} rows ingested, ${res.run.total_rows_quarantined} quarantined (${res.run.duration_ms.toFixed(0)} ms).`
      );
      await refreshCore();
    } catch (e: unknown) {
      setGlobalNotice(e instanceof Error ? e.message : 'Pipeline trigger failed');
    } finally {
      setRunningPipeline(false);
    }
  };

  const handleLogout = () => {
    api.setToken(null);
    setUser(null);
    setOverview(null);
    setGlobalNotice(null);
  };

  if (!user) {
    return (
      <div className="lf-login-wrap">
        <div className="lf-login-card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 16 }}>
            <LakeForgeMark />
            <span className="lf-brand-name" style={{ fontSize: 18 }}>
              LakeForge
            </span>
          </div>
          <h1 className="lf-page-title" style={{ marginBottom: 6 }}>
            Sign in to control plane
          </h1>
          <p className="lf-page-finding" style={{ marginBottom: 20 }}>
            Multi-tenant RBAC & PII-governed DuckDB Lakehouse
          </p>
          {authError && <div className="lf-notice lf-notice-error">{authError}</div>}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              performLogin(email, password);
            }}
          >
            <div className="lf-field">
              <label htmlFor="lf-email">Work email</label>
              <input
                id="lf-email"
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
              />
            </div>
            <div className="lf-field">
              <label htmlFor="lf-pass">Password</label>
              <input
                id="lf-pass"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
              />
            </div>
            <button
              type="submit"
              className="lf-btn lf-btn-primary"
              style={{ width: '100%', height: 38 }}
              disabled={authLoading}
            >
              {authLoading ? 'Signing in…' : 'Sign in'}
            </button>
          </form>

          <p style={{ marginTop: 16, fontSize: 12, color: 'var(--muted)' }}>
            Local development accounts are seeded by the backend. See README for the list.
          </p>
        </div>
      </div>
    );
  }

  const perms = new Set(user.permissions);
  const openDlqCount = overview?.open_quarantine_batches ?? 0;

  return (
    <div className="lf-shell">
      {/* Mobile Header */}
      <div className="lf-mobile-bar">
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <LakeForgeMark />
          <span className="lf-brand-name">LakeForge</span>
        </div>
        <select
          className="lf-select"
          value={activeTab}
          onChange={(e) => setActiveTab(e.target.value as NavTab)}
        >
          <option value="overview">Overview</option>
          <option value="pipelines">DAG Orchestrator</option>
          <option value="lineage">Column Lineage</option>
          <option value="quality">Quality & DLQ</option>
          <option value="catalog">Governance Catalog</option>
          <option value="workbench">SQL Workbench</option>
          <option value="ledger">Audit Ledger</option>
        </select>
      </div>

      {/* Top-Left Brand Corner */}
      <div className="lf-brand-corner">
        <LakeForgeMark />
        <span className="lf-brand-name">LakeForge</span>
      </div>

      {/* Top Bar (48px, no divider to sidebar — Framed Sheet move) */}
      <header className="lf-topbar">
        <div className="lf-topbar-search">
          <Search size={14} className="lf-topbar-search-icon" />
          <input
            type="text"
            placeholder="Jump to table, lineage column, or SQL workbench…"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && searchQuery.trim()) {
                setActiveTab('lineage');
              }
            }}
          />
        </div>
        <div className="lf-topbar-right">
          <span className="lf-scope-badge mono">
            {user.tenant_slug} · {user.role}
          </span>
        </div>
      </header>

      {/* Left Sidebar (228px on tinted ground) */}
      <aside className="lf-sidebar">
        <div>
          <div className="lf-nav-group">
            <div className="lf-nav-group-label">Operations</div>
            <button
              className={`lf-nav-item ${activeTab === 'overview' ? 'is-active' : ''}`}
              onClick={() => setActiveTab('overview')}
            >
              <span className="lf-nav-item-left">
                <Activity size={16} strokeWidth={1.6} />
                Overview
              </span>
            </button>
            <button
              className={`lf-nav-item ${activeTab === 'pipelines' ? 'is-active' : ''}`}
              onClick={() => setActiveTab('pipelines')}
            >
              <span className="lf-nav-item-left">
                <Workflow size={16} strokeWidth={1.6} />
                DAG orchestrator
              </span>
            </button>
            <button
              className={`lf-nav-item ${activeTab === 'quality' ? 'is-active' : ''}`}
              onClick={() => setActiveTab('quality')}
            >
              <span className="lf-nav-item-left">
                <ShieldAlert size={16} strokeWidth={1.6} />
                Quality & DLQ
              </span>
              {openDlqCount > 0 && <span className="lf-nav-count">{openDlqCount}</span>}
            </button>
          </div>

          <div className="lf-nav-group">
            <div className="lf-nav-group-label">Governance & SQL</div>
            <button
              className={`lf-nav-item ${activeTab === 'lineage' ? 'is-active' : ''}`}
              onClick={() => setActiveTab('lineage')}
            >
              <span className="lf-nav-item-left">
                <GitBranch size={16} strokeWidth={1.6} />
                Column lineage
              </span>
            </button>
            <button
              className={`lf-nav-item ${activeTab === 'catalog' ? 'is-active' : ''}`}
              onClick={() => setActiveTab('catalog')}
            >
              <span className="lf-nav-item-left">
                <Database size={16} strokeWidth={1.6} />
                Data catalog
              </span>
            </button>
            <button
              className={`lf-nav-item ${activeTab === 'workbench' ? 'is-active' : ''}`}
              onClick={() => setActiveTab('workbench')}
            >
              <span className="lf-nav-item-left">
                <Terminal size={16} strokeWidth={1.6} />
                SQL workbench
              </span>
            </button>
            <button
              className={`lf-nav-item ${activeTab === 'ledger' ? 'is-active' : ''}`}
              onClick={() => setActiveTab('ledger')}
            >
              <span className="lf-nav-item-left">
                <ShieldCheck size={16} strokeWidth={1.6} />
                Audit ledger
              </span>
            </button>
          </div>
        </div>

        <div className="lf-sidebar-footer">
          <div className="lf-user-card">
            <div className="lf-user-meta">
              <div className="lf-user-name">{user.full_name}</div>
              <div className="lf-user-role mono">{user.role}</div>
            </div>
            <button
              className="lf-btn lf-btn-ghost"
              style={{ padding: '0 8px' }}
              title="Sign out"
              onClick={handleLogout}
            >
              <LogOut size={15} />
            </button>
          </div>
        </div>
      </aside>

      {/* Main White Inset Sheet */}
      <div className="lf-sheet-wrap">
        <main className="lf-sheet">
          {globalNotice && (
            <div className="lf-notice lf-notice-warn" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span>{globalNotice}</span>
              <button className="lf-btn lf-btn-ghost" style={{ height: 24 }} onClick={() => setGlobalNotice(null)}>
                Dismiss
              </button>
            </div>
          )}

          {activeTab === 'overview' && overview && (
            <OverviewView
              data={overview}
              canTrigger={perms.has('trigger_pipeline')}
              canInjectChaos={perms.has('inject_chaos')}
              running={runningPipeline}
              onQuickTrigger={(chaos) =>
                handleTrigger({
                  trigger_mode: 'incremental',
                  chaos_profile: chaos,
                  schema_policy: 'additive_evolve',
                  batch_size: 100,
                })
              }
              onNavigate={(t) => setActiveTab(t as NavTab)}
            />
          )}

          {activeTab === 'pipelines' && (
            <PipelinesDagView
              nodes={dagNodes}
              canTrigger={perms.has('trigger_pipeline')}
              canInjectChaos={perms.has('inject_chaos')}
              running={runningPipeline}
              onTrigger={handleTrigger}
            />
          )}

          {activeTab === 'lineage' && <LineageView />}

          {activeTab === 'quality' && (
            <QualityDlqView
              canResolveDlq={perms.has('resolve_quarantine')}
              onRefreshGlobal={refreshCore}
            />
          )}

          {(activeTab === 'catalog' || activeTab === 'workbench') && (
            <CatalogWorkbenchView initialMode={activeTab} userRole={user.role} />
          )}

          {activeTab === 'ledger' && <AuditLedgerView />}
        </main>
      </div>
    </div>
  );
};
