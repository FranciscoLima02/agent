const BASE = '/api';

async function apiFetch(path: string, options?: RequestInit) {
  const res = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!res.ok) throw new Error(`API ${path} → ${res.status}`);
  return res.json();
}

export const api = {
  getMetrics:    () => apiFetch('/metrics'),
  getPositions:  () => apiFetch('/positions'),
  getBalance:    () => apiFetch('/balance'),
  getTrades:     (limit = 50) => apiFetch(`/trades?limit=${limit}`),
  getAgents:     () => apiFetch('/agent-status'),
  getState:      () => apiFetch('/state'),
  runCycle:      () => apiFetch('/run-cycle', { method: 'POST' }),
  train:         () => apiFetch('/train', { method: 'POST' }),
  getEquity:     () => apiFetch('/equity-curve'),
};
