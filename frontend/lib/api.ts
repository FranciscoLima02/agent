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
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      headers: { 'Content-Type': 'application/json' },
      ...options,
    });
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    throw new Error(`API ${path} → network error: ${detail}`);
  }
  if (!res.ok) {
    let detail = '';
    try {
      const data = await res.json();
      detail = data?.detail ? `: ${data.detail}` : '';
    } catch {
      try {
        const text = await res.text();
        detail = text ? `: ${text}` : '';
      } catch {}
    }
    throw new Error(`API ${path} → ${res.status}${detail}`);
  }
  return res.json();
}

export const api = {
  getMetrics:    (symbol?: string) => apiFetch(withQuery('/metrics', { symbol })),
  getPositions:  () => apiFetch('/positions'),
  getBalance:    () => apiFetch('/balance'),
  // PAPER_REALISM: SESSION_2 persisted paper session status endpoint.
  getPaperStatus: () => apiFetch('/paper/status'),
  // PAPER_REALISM: CMP_2 fetch recent persisted paper sessions for comparison.
  getPaperSessions: () => apiFetch('/paper/sessions'),
  // PAPER_REALISM: NOTE_2 fetch/update individual paper session annotations.
  getPaperSession: (sessionId: string) => apiFetch(`/paper/sessions/${encodeURIComponent(sessionId)}`),
  updatePaperSession: (sessionId: string, payload: { note?: string | null; label?: string | null }) => apiFetch(`/paper/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  }),
  getTrades:     (limit = 50, symbol?: string, compact?: boolean) => apiFetch(withQuery('/trades', { limit, symbol, compact: compact ? 'true' : undefined })),
  // PAPER_REALISM: FE_2 execution-quality polling endpoint.
  getExecutionQuality: (params?: { symbol?: string; session_id?: string; limit?: number; session_only?: boolean; signal?: AbortSignal }) =>
    apiFetch(withQuery('/paper/execution-quality', {
      symbol: params?.symbol,
      session_id: params?.session_id,
      limit: params?.limit ?? 50,
      session_only: params?.session_only ? 'true' : undefined,
    }), { signal: params?.signal }),
  getAgents:     () => apiFetch('/agent-status'),
  getState:      () => apiFetch('/state'),
  chat:          (message: string, symbol?: string) => apiFetch('/chat', {
    method: 'POST',
    body: JSON.stringify({ message, symbol }),
  }),
  runCycle:      (symbol?: string) => apiFetch(withQuery('/run-cycle', { symbol }), { method: 'POST' }),
  startAgent:    () => apiFetch('/agent/start', { method: 'POST' }),
  stopAgent:     () => apiFetch('/agent/stop', { method: 'POST' }),
  train:         () => apiFetch('/train', { method: 'POST' }),
  getEquity:     (limit?: number, symbol?: string) => apiFetch(withQuery('/equity-curve', { limit, symbol })),
};
