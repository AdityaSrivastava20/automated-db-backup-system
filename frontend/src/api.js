const API_BASE = import.meta.env.VITE_API_BASE || "";

async function request(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `Request failed with status ${res.status}`);
  }
  return data;
}

export const api = {
  health: () => request("/api/health"),
  listDatabases: () => request("/api/databases"),
  metrics: () => request("/api/metrics"),
  listBackups: (params = "") => request(`/api/backups${params ? `?${params}` : ""}`),
  triggerBackup: (payload) =>
    request("/api/backups/trigger", { method: "POST", body: JSON.stringify(payload) }),
  verifyBackup: (backupId) =>
    request(`/api/backups/${encodeURIComponent(backupId)}/verify`, { method: "POST" }),
  listVerifications: (backupId) =>
    request(`/api/backups/${encodeURIComponent(backupId)}/verifications`),
  deleteBackup: (backupId, adminToken) =>
    request(`/api/backups/${encodeURIComponent(backupId)}`, {
      method: "DELETE",
      headers: { "X-Admin-Token": adminToken },
    }),
  listRecoveries: () => request("/api/recoveries"),
  restoreBackup: (payload) =>
    request("/api/recoveries/restore", { method: "POST", body: JSON.stringify(payload) }),
  listSchedules: () => request("/api/schedules"),
  updateSchedule: (jobId, payload) =>
    request(`/api/schedules/${encodeURIComponent(jobId)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  runRetention: () => request("/api/retention/run", { method: "POST" }),
  listAlerts: () => request("/api/alerts"),
  ackAlert: (id) => request(`/api/alerts/${id}/acknowledge`, { method: "POST" }),
  listAudit: () => request("/api/audit"),
  getLogs: () => request("/api/logs?limit=150"),
  pitrStatus: () => request("/api/pitr/status"),
  pitrPlan: (targetTime) =>
    request("/api/pitr/plan", { method: "POST", body: JSON.stringify({ target_time: targetTime }) }),
  pitrBaseBackup: () => request("/api/pitr/base-backup", { method: "POST" }),
};
