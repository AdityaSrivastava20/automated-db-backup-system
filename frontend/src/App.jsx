import React, { useCallback, useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Cloud,
  Database,
  FileText,
  HardDrive,
  Lock,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Trash2,
  XCircle,
} from "lucide-react";
import { api } from "./api";

const SOC_THEMES = [
  { id: "solar", label: "Solar Gold", swatch: "#f59e0b" },
  { id: "sakura", label: "Neon Sakura", swatch: "#ec4899" },
  { id: "cobalt", label: "Cobalt Lime", swatch: "#3b82f6" },
  { id: "emerald", label: "Emerald", swatch: "#10b981" },
];

function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const idx = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
  return `${(bytes / Math.pow(1024, idx)).toFixed(idx === 0 ? 0 : 2)} ${units[idx]}`;
}

function formatDate(iso) {
  if (!iso) return "—";
  try {
    return new Date(iso + (iso.endsWith("Z") ? "" : "Z")).toLocaleString();
  } catch {
    return iso;
  }
}

export default function App() {
  const [theme, setTheme] = useState(() => localStorage.getItem("db_backup_soc_theme") || "solar");
  const [tab, setTab] = useState("backups");
  const [health, setHealth] = useState(null);
  const [metrics, setMetrics] = useState(null);
  const [backups, setBackups] = useState([]);
  const [recoveries, setRecoveries] = useState([]);
  const [schedules, setSchedules] = useState([]);
  const [alerts, setAlerts] = useState([]);
  const [audits, setAudits] = useState([]);
  const [logs, setLogs] = useState([]);
  const [pitrStatus, setPitrStatus] = useState(null);
  const [pitrPlan, setPitrPlan] = useState(null);

  const [loading, setLoading] = useState(false);
  const [banner, setBanner] = useState(null);

  // Backup trigger form
  const [databases, setDatabases] = useState([]);
  const [bkpDatabase, setBkpDatabase] = useState("");
  const [bkpCategory, setBkpCategory] = useState("manual");
  const [bkpCloud, setBkpCloud] = useState(true);
  const [bkpEncrypt, setBkpEncrypt] = useState(false);
  const [bkpVerify, setBkpVerify] = useState(true);
  const [bkpSimCloudFail, setBkpSimCloudFail] = useState(false);
  const [categoryFilter, setCategoryFilter] = useState("");

  // Restore form
  const [restoreBackupId, setRestoreBackupId] = useState("");
  const [restoreTargetDb, setRestoreTargetDb] = useState("company_db_restore_test");
  const [allowProdOverwrite, setAllowProdOverwrite] = useState(false);
  const [adminToken, setAdminToken] = useState("dr-operator-token");

  // PITR form
  const [pitrTargetTime, setPitrTargetTime] = useState(new Date().toISOString().slice(0, 19) + "Z");

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("db_backup_soc_theme", theme);
  }, [theme]);

  const notify = (type, text) => {
    setBanner({ type, text });
    setTimeout(() => setBanner(null), 7000);
  };

  const refreshAll = useCallback(async () => {
    setLoading(true);
    try {
      const [h, dbList, m, b, r, s, a, au, l, p] = await Promise.all([
        api.health(),
        api.listDatabases(),
        api.metrics(),
        api.listBackups(categoryFilter ? `category=${categoryFilter}` : ""),
        api.listRecoveries(),
        api.listSchedules(),
        api.listAlerts(),
        api.listAudit(),
        api.getLogs(),
        api.pitrStatus(),
      ]);
      setHealth(h);
      setDatabases(dbList.databases || []);
      if (!bkpDatabase && (dbList.default_database || dbList.databases?.length)) {
        setBkpDatabase(dbList.default_database || dbList.databases[0]);
      }
      setMetrics(m);
      setBackups(b.items || []);
      setRecoveries(r.items || []);
      setSchedules(s.items || []);
      setAlerts(a.items || []);
      setAudits(au.items || []);
      setLogs(l.lines || []);
      setPitrStatus(p);
      if (!restoreBackupId && b.items?.length) {
        const firstValid = b.items.find((x) => x.status === "success");
        if (firstValid) setRestoreBackupId(firstValid.backup_id);
      }
      if (h?.restore_test_database && restoreTargetDb === "company_db_restore_test") {
        setRestoreTargetDb(h.restore_test_database);
      }
    } catch (err) {
      notify("error", err.message);
    } finally {
      setLoading(false);
    }
  }, [categoryFilter, restoreBackupId, restoreTargetDb, bkpDatabase]);

  useEffect(() => {
    refreshAll();
  }, [refreshAll]);

  const handleTriggerBackup = async (e) => {
    e.preventDefault();
    setLoading(true);
    try {
      const res = await api.triggerBackup({
        category: bkpCategory,
        database_name: bkpDatabase || undefined,
        upload_to_cloud: bkpCloud,
        encrypt: bkpEncrypt,
        verify_after: bkpVerify,
        simulate_cloud_failure: bkpSimCloudFail,
      });
      if (res.status === "success") {
        notify("success", `Backup ${res.backup_id} completed (${formatBytes(res.file_size_bytes)}).`);
      } else {
        notify("error", `Backup ${res.backup_id} failed: ${res.error_message}`);
      }
      await refreshAll();
    } catch (err) {
      notify("error", err.message);
      setLoading(false);
    }
  };

  const handleVerify = async (backupId) => {
    setLoading(true);
    try {
      const res = await api.verifyBackup(backupId);
      notify(res.passed ? "success" : "error", `${backupId}: ${res.details}`);
      await refreshAll();
    } catch (err) {
      notify("error", err.message);
      setLoading(false);
    }
  };

  const handleDeleteBackup = async (backupId) => {
    if (!window.confirm(`Delete backup ${backupId} from local and cloud storage?`)) return;
    setLoading(true);
    try {
      await api.deleteBackup(backupId, adminToken);
      notify("success", `Deleted backup ${backupId}.`);
      await refreshAll();
    } catch (err) {
      notify("error", err.message);
      setLoading(false);
    }
  };

  const handleRestore = async (e) => {
    e.preventDefault();
    if (!restoreBackupId) {
      notify("error", "Select a backup recovery point first.");
      return;
    }
    setLoading(true);
    try {
      const rec = await api.restoreBackup({
        backup_id: restoreBackupId,
        target_database: restoreTargetDb,
        allow_production_overwrite: allowProdOverwrite,
        auth_token: allowProdOverwrite ? adminToken : null,
        initiated_by: "dashboard_operator",
      });
      if (rec.status === "success") {
        notify(
          "success",
          `Restore ${rec.recovery_id} succeeded into '${rec.target_database}' in ${rec.duration_seconds}s (${rec.verification_summary}).`
        );
      } else {
        notify("error", `Restore ${rec.status}: ${rec.error_message}`);
      }
      await refreshAll();
    } catch (err) {
      notify("error", err.message);
      setLoading(false);
    }
  };

  const handleToggleSchedule = async (sched) => {
    try {
      await api.updateSchedule(sched.job_id, { enabled: !sched.enabled });
      notify("success", `Schedule '${sched.job_id}' ${!sched.enabled ? "enabled" : "disabled"}.`);
      await refreshAll();
    } catch (err) {
      notify("error", err.message);
    }
  };

  const handleUpdateRetention = async (sched, newCount) => {
    try {
      await api.updateSchedule(sched.job_id, { retention_count: Number(newCount) });
      notify("success", `Updated ${sched.job_id} retention to ${newCount}.`);
      await refreshAll();
    } catch (err) {
      notify("error", err.message);
    }
  };

  const handleRunRetention = async () => {
    setLoading(true);
    try {
      const res = await api.runRetention();
      notify(
        "success",
        `Retention sweep completed: pruned ${res.deleted_count} backup(s), ${res.remaining_valid_backups} valid backup(s) retained.`
      );
      await refreshAll();
    } catch (err) {
      notify("error", err.message);
      setLoading(false);
    }
  };

  const handleGeneratePitrPlan = async (e) => {
    e.preventDefault();
    try {
      const plan = await api.pitrPlan(pitrTargetTime);
      setPitrPlan(plan);
    } catch (err) {
      notify("error", err.message);
    }
  };

  const handleBaseBackup = async () => {
    setLoading(true);
    try {
      const res = await api.pitrBaseBackup();
      notify(res.success ? "success" : "error", res.success ? `Base backup created at ${res.path}` : res.error);
      await refreshAll();
    } catch (err) {
      notify("error", err.message);
      setLoading(false);
    }
  };

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <div className="brand-icon">
            <Database size={22} />
          </div>
          <div>
            <h1>Automated Database Backup &amp; Disaster Recovery</h1>
            <p className="subtitle">
              PostgreSQL Engine · Cloud S3 Sync · Checksum Verification · RPO/RTO Monitoring
            </p>
          </div>
        </div>
        <div className="topbar-actions">
          <span className={`pill ${health?.postgresql_reachable ? "pill-ok" : "pill-warn"}`}>
            <span className="dot" />
            PostgreSQL: {health?.postgresql_reachable ? "Connected" : "Unreachable"}
          </span>
          <span className="pill pill-info">
            <Cloud size={14} />
            Cloud: {health?.cloud_storage_mode || "local_mock"}
          </span>
          <div className="theme-switcher" role="group" aria-label="Theme selector">
            {SOC_THEMES.map((t) => (
              <button
                key={t.id}
                type="button"
                className={`swatch-btn ${theme === t.id ? "swatch-active" : ""}`}
                onClick={() => setTheme(t.id)}
                title={t.label}
                style={{ "--swatch": t.swatch }}
              />
            ))}
          </div>
          <button className="btn btn-secondary" onClick={refreshAll} disabled={loading}>
            <RefreshCw size={15} className={loading ? "spin" : ""} />
            Refresh
          </button>
        </div>
      </header>

      {banner && (
        <div className={`banner banner-${banner.type}`}>
          {banner.type === "success" ? <CheckCircle2 size={18} /> : <AlertTriangle size={18} />}
          <span>{banner.text}</span>
        </div>
      )}

      {/* KPI Metrics Grid */}
      <section className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-head">
            <span>Total Backups</span>
            <Database size={18} className="muted" />
          </div>
          <div className="kpi-value">{metrics?.total_backups ?? 0}</div>
          <div className="kpi-sub">{metrics?.verified_backups ?? 0} integrity verified</div>
        </div>

        <div className="kpi-card">
          <div className="kpi-head">
            <span>Successful</span>
            <CheckCircle2 size={18} className="text-ok" />
          </div>
          <div className="kpi-value text-ok">{metrics?.successful_backups ?? 0}</div>
          <div className="kpi-sub">Last: {formatDate(metrics?.last_successful_backup)}</div>
        </div>

        <div className="kpi-card">
          <div className="kpi-head">
            <span>Failed / Anomalies</span>
            <XCircle size={18} className="text-danger" />
          </div>
          <div className="kpi-value text-danger">{metrics?.failed_backups ?? 0}</div>
          <div className="kpi-sub">
            {metrics?.anomalies_detected ?? 0} anomaly flag(s) · {metrics?.unacknowledged_alerts ?? 0} open alerts
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-head">
            <span>Storage Used</span>
            <HardDrive size={18} className="muted" />
          </div>
          <div className="kpi-value">{formatBytes(metrics?.local_storage_bytes)}</div>
          <div className="kpi-sub">Cloud S3: {formatBytes(metrics?.cloud_storage_bytes)}</div>
        </div>

        <div className="kpi-card">
          <div className="kpi-head">
            <span>RPO (Target {metrics?.rpo_target_minutes ?? 60}m)</span>
            <Clock size={18} className="muted" />
          </div>
          <div className="kpi-value">
            {metrics?.measured_rpo_minutes !== null && metrics?.measured_rpo_minutes !== undefined
              ? `${metrics.measured_rpo_minutes}m`
              : "—"}
          </div>
          <div className={`kpi-sub ${metrics?.rpo_compliant ? "text-ok" : "text-warn"}`}>
            {metrics?.measured_rpo_minutes == null
              ? "No backups recorded yet"
              : metrics.rpo_compliant
              ? "Within RPO objective"
              : "Exceeds RPO target"}
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-head">
            <span>RTO (Target {metrics?.rto_target_minutes ?? 120}m)</span>
            <Activity size={18} className="muted" />
          </div>
          <div className="kpi-value">
            {metrics?.latest_rto_seconds !== null && metrics?.latest_rto_seconds !== undefined
              ? `${metrics.latest_rto_seconds}s`
              : "—"}
          </div>
          <div className="kpi-sub">
            Avg RTO: {metrics?.avg_rto_seconds != null ? `${metrics.avg_rto_seconds}s` : "No restores yet"}
          </div>
        </div>
      </section>

      {/* Navigation Tabs */}
      <nav className="tabs">
        {[
          ["backups", "Backups & Verification"],
          ["recovery", "Recovery Console"],
          ["schedules", "Schedules & Retention"],
          ["pitr", "PITR & WAL"],
          ["logs", `Alerts & Logs (${metrics?.unacknowledged_alerts ?? 0})`],
        ].map(([key, label]) => (
          <button
            key={key}
            className={`tab ${tab === key ? "tab-active" : ""}`}
            onClick={() => setTab(key)}
          >
            {label}
          </button>
        ))}
      </nav>

      {/* TAB 1: BACKUPS */}
      {tab === "backups" && (
        <div className="panel-stack">
          <form className="card trigger-bar" onSubmit={handleTriggerBackup}>
            <div className="card-title">
              <Play size={17} /> Run Manual Backup
            </div>
            <div className="form-row">
              <label>
                Database
                <select value={bkpDatabase} onChange={(e) => setBkpDatabase(e.target.value)}>
                  {databases.length === 0 ? (
                    <option value={health?.target_database || "company_db"}>
                      {health?.target_database || "company_db"}
                    </option>
                  ) : (
                    databases.map((dbName) => (
                      <option key={dbName} value={dbName}>
                        {dbName}
                      </option>
                    ))
                  )}
                </select>
              </label>
              <label>
                Tier
                <select value={bkpCategory} onChange={(e) => setBkpCategory(e.target.value)}>
                  <option value="manual">manual</option>
                  <option value="hourly">hourly</option>
                  <option value="daily">daily</option>
                  <option value="weekly">weekly</option>
                  <option value="monthly">monthly</option>
                </select>
              </label>
              <label className="checkbox-label">
                <input type="checkbox" checked={bkpCloud} onChange={(e) => setBkpCloud(e.target.checked)} />
                Upload to S3
              </label>
              <label className="checkbox-label">
                <input type="checkbox" checked={bkpEncrypt} onChange={(e) => setBkpEncrypt(e.target.checked)} />
                Encrypt (Fernet)
              </label>
              <label className="checkbox-label">
                <input type="checkbox" checked={bkpVerify} onChange={(e) => setBkpVerify(e.target.checked)} />
                Verify Checksum &amp; Archive
              </label>
              <label className="checkbox-label" title="Test S3 retry & alert handling">
                <input
                  type="checkbox"
                  checked={bkpSimCloudFail}
                  onChange={(e) => setBkpSimCloudFail(e.target.checked)}
                />
                Simulate S3 Failure
              </label>
              <button type="submit" className="btn btn-primary" disabled={loading}>
                <Play size={15} /> Create Backup
              </button>
            </div>
          </form>

          <div className="card">
            <div className="card-header-row">
              <div className="card-title">Backup History</div>
              <div className="filter-group">
                <select value={categoryFilter} onChange={(e) => setCategoryFilter(e.target.value)}>
                  <option value="">All Categories</option>
                  <option value="manual">manual</option>
                  <option value="hourly">hourly</option>
                  <option value="daily">daily</option>
                  <option value="weekly">weekly</option>
                  <option value="monthly">monthly</option>
                </select>
              </div>
            </div>

            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Backup ID</th>
                    <th>Database / Tier</th>
                    <th>Status</th>
                    <th>Size &amp; Duration</th>
                    <th>SHA-256</th>
                    <th>Cloud S3</th>
                    <th>Verification</th>
                    <th>Created</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {backups.length === 0 ? (
                    <tr>
                      <td colSpan={9} className="empty-cell">
                        No backups recorded yet. Trigger a manual backup above.
                      </td>
                    </tr>
                  ) : (
                    backups.map((b) => (
                      <tr key={b.backup_id}>
                        <td>
                          <div className="mono">{b.backup_id}</div>
                          {b.encrypted && (
                            <span className="badge badge-info">
                              <Lock size={11} /> Encrypted
                            </span>
                          )}
                          {b.anomaly_flagged && (
                            <span className="badge badge-warn" title={b.anomaly_reason || ""}>
                              <AlertTriangle size={11} /> Anomaly
                            </span>
                          )}
                        </td>
                        <td>
                          <div>{b.database_name}</div>
                          <span className="badge badge-neutral">{b.category}</span>
                        </td>
                        <td>
                          <span className={`badge badge-${b.status === "success" ? "ok" : "danger"}`}>
                            {b.status}
                          </span>
                          {b.error_message && <div className="err-mini">{b.error_message}</div>}
                        </td>
                        <td>
                          <div>{formatBytes(b.file_size_bytes)}</div>
                          <div className="muted-sm">{b.duration_seconds}s</div>
                        </td>
                        <td className="mono" title={b.checksum_sha256 || ""}>
                          {b.checksum_sha256 ? `${b.checksum_sha256.slice(0, 12)}…` : "—"}
                        </td>
                        <td>
                          {b.cloud_uploaded ? (
                            <span className="badge badge-ok" title={`s3://${b.s3_bucket}/${b.s3_key}`}>
                              {b.cloud_provider} ✓
                            </span>
                          ) : (
                            <span className="badge badge-neutral">local only</span>
                          )}
                        </td>
                        <td>
                          <span
                            className={`badge badge-${
                              b.verification_status === "passed"
                                ? "ok"
                                : b.verification_status === "failed"
                                ? "danger"
                                : "neutral"
                            }`}
                          >
                            {b.verification_status}
                          </span>
                        </td>
                        <td className="muted-sm">{formatDate(b.created_at)}</td>
                        <td>
                          <div className="action-row">
                            <button
                              className="btn-icon"
                              title="Verify checksum & archive"
                              onClick={() => handleVerify(b.backup_id)}
                            >
                              <ShieldCheck size={15} />
                            </button>
                            <button
                              className="btn-icon"
                              title="Restore this backup"
                              disabled={b.status !== "success"}
                              onClick={() => {
                                setRestoreBackupId(b.backup_id);
                                setTab("recovery");
                              }}
                            >
                              <RotateCcw size={15} />
                            </button>
                            <button
                              className="btn-icon btn-icon-danger"
                              title="Delete backup"
                              onClick={() => handleDeleteBackup(b.backup_id)}
                            >
                              <Trash2 size={15} />
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* TAB 2: RECOVERY */}
      {tab === "recovery" && (
        <div className="panel-stack">
          <form className="card" onSubmit={handleRestore}>
            <div className="card-title">
              <RotateCcw size={17} /> Recovery Engine (Isolated Test &amp; Authorized Restore)
            </div>
            <p className="help-text">
              Safety Policy: Restores default to an isolated verification database. Overwriting the primary
              database is blocked unless explicitly authorized with an operator token.
            </p>
            <div className="form-grid">
              <label>
                Recovery Point (Backup ID)
                <select value={restoreBackupId} onChange={(e) => setRestoreBackupId(e.target.value)}>
                  <option value="">-- Select a verified backup --</option>
                  {backups
                    .filter((b) => b.status === "success")
                    .map((b) => (
                      <option key={b.backup_id} value={b.backup_id}>
                        {b.backup_id} ({b.category} · {formatBytes(b.file_size_bytes)} ·{" "}
                        {formatDate(b.created_at)})
                      </option>
                    ))}
                </select>
              </label>

              <label>
                Target Database
                <input
                  type="text"
                  value={restoreTargetDb}
                  onChange={(e) => setRestoreTargetDb(e.target.value)}
                  placeholder="company_db_restore_test"
                />
              </label>

              <label>
                Operator Authorization Token
                <input
                  type="password"
                  value={adminToken}
                  onChange={(e) => setAdminToken(e.target.value)}
                  placeholder="Required for production overwrite or deletion"
                />
              </label>

              <label className="checkbox-label">
                <input
                  type="checkbox"
                  checked={allowProdOverwrite}
                  onChange={(e) => setAllowProdOverwrite(e.target.checked)}
                />
                Explicitly allow production overwrite (unsafe without isolation test)
              </label>
            </div>
            <div className="mt-12">
              <button type="submit" className="btn btn-primary" disabled={loading}>
                <RotateCcw size={15} /> Execute Restore &amp; Verify
              </button>
            </div>
          </form>

          <div className="card">
            <div className="card-title">Recovery History &amp; Measured RTO</div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Recovery ID</th>
                    <th>Source Backup</th>
                    <th>Target DB</th>
                    <th>Mode</th>
                    <th>Status</th>
                    <th>RTO Duration</th>
                    <th>Verification Summary</th>
                    <th>Time</th>
                  </tr>
                </thead>
                <tbody>
                  {recoveries.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="empty-cell">
                        No recovery operations recorded yet.
                      </td>
                    </tr>
                  ) : (
                    recoveries.map((r) => (
                      <tr key={r.recovery_id}>
                        <td className="mono">{r.recovery_id}</td>
                        <td className="mono">{r.source_backup_id}</td>
                        <td>{r.target_database}</td>
                        <td>
                          <span className={`badge ${r.is_isolated_test ? "badge-info" : "badge-warn"}`}>
                            {r.is_isolated_test ? "Isolated Test" : "Production"}
                          </span>
                        </td>
                        <td>
                          <span
                            className={`badge badge-${
                              r.status === "success" ? "ok" : r.status === "rejected" ? "warn" : "danger"
                            }`}
                          >
                            {r.status}
                          </span>
                        </td>
                        <td>{r.duration_seconds}s</td>
                        <td className="muted-sm">{r.verification_summary || r.error_message || "—"}</td>
                        <td className="muted-sm">{formatDate(r.created_at)}</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* TAB 3: SCHEDULES & RETENTION */}
      {tab === "schedules" && (
        <div className="panel-stack">
          <div className="card">
            <div className="card-header-row">
              <div className="card-title">
                <Clock size={17} /> APScheduler Policies &amp; Retention Rules
              </div>
              <button className="btn btn-secondary" onClick={handleRunRetention} disabled={loading}>
                Run Retention Sweep Now
              </button>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Tier</th>
                    <th>Status</th>
                    <th>Schedule Expression</th>
                    <th>Keep Latest (Retention)</th>
                    <th>Last Run</th>
                    <th>Next Run (UTC)</th>
                    <th>Toggle</th>
                  </tr>
                </thead>
                <tbody>
                  {schedules.map((s) => (
                    <tr key={s.job_id}>
                      <td>
                        <strong>{s.job_id}</strong>
                      </td>
                      <td>
                        <span className={`badge ${s.enabled ? "badge-ok" : "badge-neutral"}`}>
                          {s.enabled ? "enabled" : "paused"}
                        </span>
                      </td>
                      <td className="mono">{s.cron_or_interval}</td>
                      <td>
                        <input
                          type="number"
                          min={0}
                          max={365}
                          className="num-input"
                          defaultValue={s.retention_count}
                          onBlur={(e) => {
                            if (Number(e.target.value) !== s.retention_count) {
                              handleUpdateRetention(s, e.target.value);
                            }
                          }}
                        />
                      </td>
                      <td className="muted-sm">{formatDate(s.last_run_at)}</td>
                      <td className="muted-sm">{formatDate(s.next_run_at)}</td>
                      <td>
                        <button className="btn btn-secondary btn-sm" onClick={() => handleToggleSchedule(s)}>
                          {s.enabled ? "Pause" : "Enable"}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* TAB 4: PITR */}
      {tab === "pitr" && (
        <div className="panel-stack">
          <div className="card">
            <div className="card-header-row">
              <div className="card-title">Point-in-Time Recovery (PITR) &amp; WAL Archiving</div>
              <button className="btn btn-secondary" onClick={handleBaseBackup} disabled={loading}>
                Create Base Backup (pg_basebackup)
              </button>
            </div>
            <div className="pitr-grid">
              <div>
                <div className="muted-sm">PITR Readiness</div>
                <strong className={pitrStatus?.pitr_ready ? "text-ok" : "text-warn"}>
                  {pitrStatus?.pitr_ready ? "Ready" : "Requires WAL archive_mode=on + base backup"}
                </strong>
              </div>
              <div>
                <div className="muted-sm">archive_mode / wal_level</div>
                <strong>
                  {pitrStatus?.archive_mode || "—"} / {pitrStatus?.wal_level || "—"}
                </strong>
              </div>
              <div>
                <div className="muted-sm">Archived WAL Segments</div>
                <strong>{pitrStatus?.wal_segment_count ?? 0}</strong>
              </div>
              <div>
                <div className="muted-sm">Base Backups</div>
                <strong>{pitrStatus?.base_backup_count ?? 0}</strong>
              </div>
            </div>

            <form className="form-row mt-12" onSubmit={handleGeneratePitrPlan}>
              <label>
                Target Recovery Timestamp (UTC ISO-8601)
                <input
                  type="text"
                  value={pitrTargetTime}
                  onChange={(e) => setPitrTargetTime(e.target.value)}
                  style={{ minWidth: 260 }}
                />
              </label>
              <button type="submit" className="btn btn-primary">
                Generate PITR Config Plan
              </button>
            </form>

            {pitrPlan && (
              <div className="code-stack mt-12">
                <div>
                  <div className="muted-sm">1. Base Backup Command</div>
                  <pre>{pitrPlan.base_backup_command}</pre>
                </div>
                <div>
                  <div className="muted-sm">2. Primary Server WAL Archiving (postgresql.conf)</div>
                  <pre>{pitrPlan.postgresql_conf_snippet}</pre>
                </div>
                <div>
                  <div className="muted-sm">3. Isolated Recovery Config (recovery.signal + postgresql.auto.conf)</div>
                  <pre>{pitrPlan.recovery_conf_snippet}</pre>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* TAB 5: ALERTS, AUDIT & LOGS */}
      {tab === "logs" && (
        <div className="panel-stack">
          <div className="card">
            <div className="card-title">
              <AlertTriangle size={17} /> Operational Alerts
            </div>
            {alerts.length === 0 ? (
              <p className="muted-sm">No alerts recorded.</p>
            ) : (
              <div className="alert-list">
                {alerts.map((a) => (
                  <div key={a.id} className={`alert-item alert-${a.severity}`}>
                    <div>
                      <strong>
                        [{a.severity.toUpperCase()}] {a.title}
                      </strong>
                      <div className="muted-sm">{a.message}</div>
                      <div className="muted-xs">{formatDate(a.created_at)}</div>
                    </div>
                    {!a.acknowledged && (
                      <button
                        className="btn btn-secondary btn-sm"
                        onClick={async () => {
                          await api.ackAlert(a.id);
                          await refreshAll();
                        }}
                      >
                        Acknowledge
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="card">
            <div className="card-title">
              <FileText size={17} /> System Logs (Secrets Redacted)
            </div>
            <pre className="log-box">{logs.length ? logs.join("\n") : "No log entries yet."}</pre>
          </div>

          <div className="card">
            <div className="card-title">Audit Trail</div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Actor</th>
                    <th>Action</th>
                    <th>Resource</th>
                    <th>Outcome</th>
                    <th>Details</th>
                  </tr>
                </thead>
                <tbody>
                  {audits.map((row) => (
                    <tr key={row.id}>
                      <td className="muted-sm">{formatDate(row.created_at)}</td>
                      <td>{row.actor}</td>
                      <td className="mono">{row.action}</td>
                      <td className="mono">
                        {row.resource_type}:{row.resource_id}
                      </td>
                      <td>
                        <span className={`badge badge-${row.outcome === "success" ? "ok" : "warn"}`}>
                          {row.outcome}
                        </span>
                      </td>
                      <td className="muted-sm">{row.details}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
