const BASE = '/api';

function withQuery(path: string, params: Record<string, string | number | undefined>) {
  const query = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value != null && value !== '') query.set(key, String(value));
  });
  const qs = query.toString();
  return qs ? `${path}?${qs}` : path;
}

async function apiFetch(path: string, options?: RequestInit) {
  const res = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!res.ok) throw new Error(`API ${path} → ${res.status}`);
  return res.json();
}

export const api = {
  getMetrics:    (symbol?: string) => apiFetch(withQuery('/metrics', { symbol })),
  getPositions:  () => apiFetch('/positions'),
  getBalance:    () => apiFetch('/balance'),
  getTrades:     (limit = 50, symbol?: string) => apiFetch(withQuery('/trades', { limit, symbol })),
  getAgents:     () => apiFetch('/agent-status'),
  getState:      () => apiFetch('/state'),
  chat:          (message: string, symbol?: string) => apiFetch('/chat', {
    method: 'POST',
    body: JSON.stringify({ message, symbol }),
  }),
  runCycle:      (symbol?: string) => apiFetch(withQuery('/run-cycle', { symbol }), { method: 'POST' }),
  train:         () => apiFetch('/train', { method: 'POST' }),
  getEquity:     (symbol?: string) => apiFetch(withQuery('/equity-curve', { symbol })),
};
