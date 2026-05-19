'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import { Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { ChevronDown, ChevronRight, LoaderCircle, PencilLine, Plus, X } from 'lucide-react';
import { api } from '@/lib/api';
import { cardClass, money, num, shortTime, type ExecutionQualityResponse, type PaperSessionSummary } from './types';

const SESSION_COLORS = ['#fbbf24', '#34d399', '#60a5fa'];

type SessionComparisonData = {
  session: PaperSessionSummary;
  execution: ExecutionQualityResponse;
};

function slippageTone(value: number): string {
  if (value < 5) return 'text-emerald-300';
  if (value <= 15) return 'text-amber-300';
  return 'text-rose-300';
}

function partialTone(value: number): string {
  if (value < 10) return 'text-emerald-300';
  if (value <= 30) return 'text-amber-300';
  return 'text-rose-300';
}

function fillQualityTone(value: string): string {
  if (value === 'real') return 'text-emerald-300';
  if (value === 'mixed') return 'text-amber-300';
  return 'text-orange-300';
}

function depthSplit(summary: ExecutionQualityResponse['summary']): string {
  const total = Math.max(
    1,
    summary.depth_source_breakdown.ws_realtime
      + summary.depth_source_breakdown.atr_synthetic_depth
      + summary.depth_source_breakdown.heuristic_fallback,
  );
  const ws = ((summary.depth_source_breakdown.ws_realtime / total) * 100).toFixed(0);
  const atr = ((summary.depth_source_breakdown.atr_synthetic_depth / total) * 100).toFixed(0);
  const est = ((summary.depth_source_breakdown.heuristic_fallback / total) * 100).toFixed(0);
  return `WS ${ws}% / ATR ${atr}% / EST ${est}%`;
}

function sessionLabel(sessionId: string): string {
  return `#${sessionId.replace(/^session_/, '')}`;
}

function sessionShortLabel(session: PaperSessionSummary): string {
  if (session.label?.trim()) return session.label.trim();
  const raw = session.session_id.replace(/^session_/, '');
  return `#${raw.length > 12 ? `${raw.slice(0, 12)}...` : raw}`;
}

function sessionDropdownLabel(session: PaperSessionSummary): string {
  return session.label?.trim() || sessionShortLabel(session);
}

function durationLabel(minutes?: number | null, status?: string): string {
  if (minutes == null) return status === 'active' ? 'Active now' : '--';
  const hours = Math.floor(minutes / 60);
  const mins = minutes % 60;
  if (hours <= 0) return `${mins}m`;
  return `${hours}h ${mins}m`;
}

function ComparisonTooltip({
  active,
  payload,
  label,
}: {
  active?: boolean;
  payload?: Array<{ dataKey?: string; value?: number; payload?: Record<string, unknown>; color?: string }>;
  label?: string | number;
}) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-lg border border-zinc-800 bg-zinc-950/95 px-3 py-2 text-xs text-zinc-200 shadow-lg">
      <div className="font-mono text-zinc-100">{String(label ?? '')}</div>
      <div className="mt-2 space-y-1">
        {payload.map((item) => (
          <div key={String(item.dataKey)} className="flex items-center justify-between gap-3">
            <span style={{ color: item.color }}>{String(item.dataKey)}</span>
            <span className="font-mono">{num(item.value, 0).toFixed(2)}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function SlippageCompareTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: Array<{ payload?: Record<string, unknown>; dataKey?: string; value?: number; color?: string }>;
}) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-lg border border-zinc-800 bg-zinc-950/95 px-3 py-2 text-xs text-zinc-200 shadow-lg">
      <div className="space-y-2">
        {payload.map((item) => {
          const point = item.payload ?? {};
          const symbolKey = `${String(item.dataKey)}_symbol`;
          const sideKey = `${String(item.dataKey)}_side`;
          return (
            <div key={String(item.dataKey)} className="border-b border-zinc-800 pb-2 last:border-b-0 last:pb-0">
              <div className="font-mono" style={{ color: item.color }}>{String(item.dataKey)}</div>
              <div className="text-zinc-400">{String(point[symbolKey] ?? '--')} · {String(point[sideKey] ?? '--')}</div>
              <div className="font-mono">{num(item.value, 0).toFixed(2)} bps</div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function SessionComparatorPanel() {
  const [sessions, setSessions] = useState<PaperSessionSummary[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [dataBySession, setDataBySession] = useState<Record<string, SessionComparisonData>>({});
  const [menuOpen, setMenuOpen] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [editingLabelId, setEditingLabelId] = useState<string | null>(null);
  const [labelDraft, setLabelDraft] = useState('');
  const [savingLabelId, setSavingLabelId] = useState<string | null>(null);
  const [labelErrorById, setLabelErrorById] = useState<Record<string, string>>({});
  const [expandedNotes, setExpandedNotes] = useState<Record<string, boolean>>({});
  const [editingNoteId, setEditingNoteId] = useState<string | null>(null);
  const [noteDraftById, setNoteDraftById] = useState<Record<string, string>>({});
  const [savingNoteId, setSavingNoteId] = useState<string | null>(null);
  const [noteErrorById, setNoteErrorById] = useState<Record<string, string>>({});
  const skipLabelSaveRef = useRef<string | null>(null);

  useEffect(() => {
    let mounted = true;
    // PAPER_REALISM: CMP_2 load the persisted session list and auto-select the active session only.
    api.getPaperSessions()
      .then((response) => {
        if (!mounted) return;
        const nextSessions = Array.isArray((response as { sessions?: unknown[] }).sessions)
          ? ((response as { sessions: PaperSessionSummary[] }).sessions)
          : [];
        setSessions(nextSessions);
        const active = nextSessions.find((session) => session.status === 'active') ?? nextSessions[0];
        if (active) setSelectedIds([active.session_id]);
      })
      .catch((err) => {
        if (!mounted) return;
        setError(err instanceof Error ? err.message : 'Failed to load sessions');
      })
      .finally(() => {
        if (mounted) setLoading(false);
      });
    return () => {
      mounted = false;
    };
  }, []);

  useEffect(() => {
    if (selectedIds.length === 0) return undefined;
    let cancelled = false;

    const loadForSession = async (sessionId: string) => {
      const session = sessions.find((item) => item.session_id === sessionId);
      if (!session) return;
      const execution = await api.getExecutionQuality({ session_id: sessionId, limit: 200 }) as ExecutionQualityResponse;
      if (cancelled) return;
      // PAPER_REALISM: NOTE_6 clear stale comparator fetch errors once a session reload succeeds.
      setError(null);
      setDataBySession((current) => ({
        ...current,
        [sessionId]: { session, execution },
      }));
    };

    Promise.all(selectedIds.map(loadForSession)).catch((err) => {
      if (!cancelled) setError(err instanceof Error ? err.message : 'Failed to load session comparison');
    });

    const activeSession = sessions.find((session) => session.status === 'active' && selectedIds.includes(session.session_id));
    if (!activeSession) {
      return () => {
        cancelled = true;
      };
    }

    // PAPER_REALISM: CMP_2 only the active session keeps refreshing.
    const interval = window.setInterval(() => {
      loadForSession(activeSession.session_id).catch(() => undefined);
    }, 30_000);

    return () => {
      cancelled = true;
      window.clearInterval(interval);
    };
  }, [selectedIds, sessions]);

  const selectedData = useMemo(
    () => selectedIds.map((id) => dataBySession[id]).filter(Boolean),
    [dataBySession, selectedIds],
  );

  const bestNet = useMemo(() => Math.max(...selectedData.map((item) => num(item.execution.summary.net_pnl_after_costs, Number.NEGATIVE_INFINITY))), [selectedData]);
  const bestSlippage = useMemo(() => Math.min(...selectedData.map((item) => num(item.execution.summary.avg_slippage_bps, Number.POSITIVE_INFINITY))), [selectedData]);
  const bestPartial = useMemo(() => Math.min(...selectedData.map((item) => num(item.execution.summary.partial_fill_rate, Number.POSITIVE_INFINITY))), [selectedData]);
  const qualityRank = (value: string) => (value === 'real' ? 3 : value === 'mixed' ? 2 : 1);
  const bestQuality = useMemo(() => Math.max(...selectedData.map((item) => qualityRank(String(item.execution.summary.avg_fill_quality ?? 'estimated')))), [selectedData]);

  const barData = useMemo(() => {
    const metrics = [
      { key: 'net_pnl_after_costs', label: 'Net PnL' },
      { key: 'avg_slippage_bps', label: 'Avg Slippage' },
      { key: 'partial_fill_rate', label: 'Partial Fill %' },
      { key: 'total_fees_paid', label: 'Fees Paid' },
    ];
    return metrics.map((metric) => {
      const row: Record<string, string | number> = { metric: metric.label };
      selectedData.forEach((item) => {
        row[sessionLabel(item.session.session_id)] = Math.abs(num(item.execution.summary[metric.key as keyof typeof item.execution.summary], 0));
      });
      return row;
    });
  }, [selectedData]);

  const lineData = useMemo(() => {
    const maxTrades = Math.max(0, ...selectedData.map((item) => item.execution.trades.length));
    return Array.from({ length: maxTrades }, (_, index) => {
      const row: Record<string, string | number | null> = { index };
      selectedData.forEach((item) => {
        const label = sessionLabel(item.session.session_id);
        const trade = item.execution.trades[index];
        row[label] = trade ? num(trade.slippage_bps, 0) : null;
        row[`${label}_symbol`] = trade?.symbol ?? '--';
        row[`${label}_side`] = String(trade?.side ?? '--').toUpperCase();
      });
      return row;
    });
  }, [selectedData]);

  const addSession = (sessionId: string) => {
    setSelectedIds((current) => (current.includes(sessionId) || current.length >= 3 ? current : [...current, sessionId]));
    setMenuOpen(false);
  };

  const removeSession = (sessionId: string) => {
    setSelectedIds((current) => current.filter((id) => id !== sessionId));
  };

  const applySessionPatch = (sessionId: string, patch: Partial<PaperSessionSummary>) => {
    // PAPER_REALISM: NOTE_3 keep session comparator and loaded execution session cards in sync optimistically.
    setSessions((current) => current.map((session) => (
      session.session_id === sessionId ? { ...session, ...patch } : session
    )));
    setDataBySession((current) => {
      const existing = current[sessionId];
      if (!existing) return current;
      return {
        ...current,
        [sessionId]: {
          ...existing,
          session: { ...existing.session, ...patch },
        },
      };
    });
  };

  const broadcastSessionUpdate = (sessionId: string, patch: Partial<PaperSessionSummary>) => {
    // PAPER_REALISM: NOTE_5 cross-panel sync without forcing a full page reload.
    window.dispatchEvent(new CustomEvent('session-label-updated', {
      detail: { session_id: sessionId, ...patch },
    }));
  };

  const startLabelEdit = (session: PaperSessionSummary) => {
    setEditingLabelId(session.session_id);
    setLabelDraft(session.label ?? '');
    setLabelErrorById((current) => ({ ...current, [session.session_id]: '' }));
  };

  const cancelLabelEdit = () => {
    setEditingLabelId(null);
    setLabelDraft('');
  };

  const saveLabel = async (session: PaperSessionSummary) => {
    const previousLabel = session.label ?? null;
    const nextLabel = labelDraft.trim() || null;
    applySessionPatch(session.session_id, { label: nextLabel });
    setSavingLabelId(session.session_id);
    setLabelErrorById((current) => ({ ...current, [session.session_id]: '' }));
    setEditingLabelId(null);
    try {
      const updated = await api.updatePaperSession(session.session_id, { label: nextLabel }) as PaperSessionSummary;
      applySessionPatch(session.session_id, {
        label: updated.label ?? null,
        note: updated.note ?? session.note ?? null,
        updated_at: updated.updated_at ?? null,
      });
      broadcastSessionUpdate(session.session_id, {
        label: updated.label ?? null,
        note: updated.note ?? session.note ?? null,
        updated_at: updated.updated_at ?? null,
      });
    } catch (err) {
      applySessionPatch(session.session_id, { label: previousLabel });
      setLabelErrorById((current) => ({
        ...current,
        [session.session_id]: err instanceof Error ? err.message : 'Save failed',
      }));
    } finally {
      setSavingLabelId(null);
    }
  };

  const openNoteEditor = (session: PaperSessionSummary) => {
    setExpandedNotes((current) => ({ ...current, [session.session_id]: true }));
    setEditingNoteId(session.session_id);
    setNoteDraftById((current) => ({ ...current, [session.session_id]: session.note ?? '' }));
    setNoteErrorById((current) => ({ ...current, [session.session_id]: '' }));
  };

  const cancelNoteEdit = (sessionId: string) => {
    setEditingNoteId((current) => (current === sessionId ? null : current));
    setNoteDraftById((current) => ({ ...current, [sessionId]: dataBySession[sessionId]?.session.note ?? sessions.find((s) => s.session_id === sessionId)?.note ?? '' }));
    setNoteErrorById((current) => ({ ...current, [sessionId]: '' }));
  };

  const saveNote = async (session: PaperSessionSummary) => {
    const currentDraft = (noteDraftById[session.session_id] ?? '').trim();
    const previousNote = session.note ?? '';
    applySessionPatch(session.session_id, { note: currentDraft });
    setSavingNoteId(session.session_id);
    setNoteErrorById((current) => ({ ...current, [session.session_id]: '' }));
    try {
      const updated = await api.updatePaperSession(session.session_id, { note: currentDraft }) as PaperSessionSummary;
      applySessionPatch(session.session_id, {
        note: updated.note ?? '',
        label: updated.label ?? session.label ?? null,
        updated_at: updated.updated_at ?? null,
      });
      broadcastSessionUpdate(session.session_id, {
        note: updated.note ?? '',
        label: updated.label ?? session.label ?? null,
        updated_at: updated.updated_at ?? null,
      });
      setEditingNoteId((current) => (current === session.session_id ? null : current));
    } catch (err) {
      applySessionPatch(session.session_id, { note: previousNote });
      setNoteErrorById((current) => ({
        ...current,
        [session.session_id]: err instanceof Error ? err.message : 'Save failed',
      }));
    } finally {
      setSavingNoteId(null);
    }
  };

  return (
    <section className="space-y-4">
      <div className={`${cardClass} rounded-lg p-4`}>
        <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
          <div>
            <div className="text-xs uppercase tracking-[0.14em] text-zinc-500">Session Compare</div>
            <h2 className="mt-1 text-lg font-semibold text-zinc-100">Session Comparator</h2>
          </div>
          {selectedIds.length < 3 && (
            <div className="relative">
              <button
                type="button"
                onClick={() => setMenuOpen((open) => !open)}
                className="inline-flex items-center gap-2 rounded-md border border-zinc-700 bg-zinc-900 px-3 py-2 text-sm text-zinc-200 transition hover:border-amber-300/50"
              >
                <Plus size={16} />
                Add Session
              </button>
              {menuOpen && (
                <div className="absolute right-0 z-20 mt-2 w-[360px] rounded-lg border border-zinc-800 bg-zinc-950/95 p-2 shadow-2xl">
                  <div className="max-h-72 overflow-y-auto">
                    {sessions.map((session) => {
                      const selected = selectedIds.includes(session.session_id);
                      return (
                        <button
                          key={session.session_id}
                          type="button"
                          disabled={selected}
                          onClick={() => addSession(session.session_id)}
                          className={`flex w-full items-start justify-between rounded-md px-3 py-2 text-left text-sm transition ${
                            selected ? 'cursor-not-allowed opacity-40' : 'hover:bg-zinc-900'
                          }`}
                          title={session.session_id}
                        >
                          <div>
                            <div className="font-mono text-zinc-100">{sessionDropdownLabel(session)}</div>
                            <div className="text-xs text-zinc-500">{new Date(session.started_at * 1000).toLocaleString()}</div>
                          </div>
                          <div className="text-right">
                            <div className="text-zinc-200">{session.trade_count} trades</div>
                            <div className={num(session.net_pnl, 0) >= 0 ? 'text-emerald-300' : 'text-rose-300'}>
                              {money(session.net_pnl)}
                            </div>
                          </div>
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
        {error ? (
          <div className="mt-3 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
            {error}
          </div>
        ) : null}
      </div>

      <div className="grid gap-3 xl:grid-cols-3">
        {selectedIds.map((sessionId, index) => {
          const item = dataBySession[sessionId];
          const session = item?.session ?? sessions.find((entry) => entry.session_id === sessionId);
          const summary = item?.execution.summary;
          if (!session) return null;
          const fillQuality = String(summary?.avg_fill_quality ?? 'mixed');
          return (
            <div key={sessionId} className={`${cardClass} flex h-full flex-col rounded-lg p-4`}>
              <div className="flex items-start justify-between gap-3">
                <div>
                  {editingLabelId === session.session_id ? (
                    <input
                      // PAPER_REALISM: NOTE_3 inline editable session label with optimistic save.
                      autoFocus
                      value={labelDraft}
                      maxLength={40}
                      placeholder="Add label..."
                      onChange={(event) => setLabelDraft(event.target.value)}
                      onBlur={() => {
                        if (skipLabelSaveRef.current === session.session_id) {
                          skipLabelSaveRef.current = null;
                          return;
                        }
                        void saveLabel(session);
                      }}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter') {
                          event.preventDefault();
                          void saveLabel(session);
                        }
                        if (event.key === 'Escape') {
                          event.preventDefault();
                          // PAPER_REALISM: NOTE_3 allow inline label edit cancel without blur-saving the cleared draft.
                          skipLabelSaveRef.current = session.session_id;
                          cancelLabelEdit();
                        }
                      }}
                      className="w-full rounded-md border border-zinc-700 bg-zinc-900 px-2 py-1 font-mono text-sm text-zinc-100 outline-none ring-0 placeholder:text-zinc-500"
                    />
                  ) : (
                    <button
                      type="button"
                      onClick={() => startLabelEdit(session)}
                      className="inline-flex items-center gap-2 font-mono text-zinc-100 transition hover:text-amber-200"
                      title={session.session_id}
                    >
                      <span>{sessionShortLabel(session)}</span>
                      {savingLabelId === session.session_id ? (
                        <LoaderCircle size={14} className="animate-spin text-zinc-500" />
                      ) : (
                        <PencilLine size={14} className="text-zinc-500" />
                      )}
                    </button>
                  )}
                  <div className="mt-1 text-xs text-zinc-500">Started: {new Date(session.started_at * 1000).toLocaleString()}</div>
                  <div className="mt-1 text-xs text-zinc-500">Duration: {durationLabel(session.duration_minutes, session.status)}</div>
                  <div className="mt-1 text-xs text-zinc-500">Status: {session.status}</div>
                  {labelErrorById[session.session_id] ? (
                    <div className="mt-2 text-xs text-rose-300">Save failed</div>
                  ) : null}
                </div>
                <button
                  type="button"
                  onClick={() => removeSession(sessionId)}
                  className="rounded-md border border-zinc-800 p-1 text-zinc-400 transition hover:text-zinc-100"
                  aria-label={`Remove ${sessionId}`}
                >
                  <X size={14} />
                </button>
              </div>

              <div className="mt-4 grid gap-2 border-t border-zinc-900 pt-4 text-sm">
                <div className="flex justify-between"><span className="text-zinc-500">Trades</span><span className="font-mono text-zinc-100">{session.trade_count}</span></div>
                <div className="flex justify-between"><span className="text-zinc-500">Gross PnL</span><span className={`font-mono ${num(session.gross_pnl, 0) >= 0 ? 'text-emerald-300' : 'text-rose-300'}`}>{money(session.gross_pnl)}</span></div>
                <div className="flex justify-between"><span className="text-zinc-500">Net PnL</span><span className={`font-mono ${num(session.net_pnl, 0) >= 0 ? 'text-emerald-300' : 'text-rose-300'} ${num(summary?.net_pnl_after_costs, 0) === bestNet ? 'font-bold' : ''}`}>{money(session.net_pnl)}</span></div>
                <div className="flex justify-between"><span className="text-zinc-500">Fees paid</span><span className="font-mono text-zinc-300">{money(-(summary?.total_fees_paid ?? 0))}</span></div>
                <div className="flex justify-between"><span className="text-zinc-500">Funding</span><span className="font-mono text-zinc-300">{money(-(summary?.total_funding_paid ?? 0))}</span></div>
              </div>

              <div className="mt-4 grid gap-2 border-t border-zinc-900 pt-4 text-sm">
                <div className="flex justify-between">
                  <span className="text-zinc-500">Avg Slippage</span>
                  <span className={`font-mono ${slippageTone(num(summary?.avg_slippage_bps, 0))} ${num(summary?.avg_slippage_bps, Number.POSITIVE_INFINITY) === bestSlippage ? 'font-bold' : ''}`}>
                    {num(summary?.avg_slippage_bps, 0).toFixed(1)} bps
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-zinc-500">Partial fills</span>
                  <span className={`font-mono ${partialTone(num(summary?.partial_fill_rate, 0))} ${num(summary?.partial_fill_rate, Number.POSITIVE_INFINITY) === bestPartial ? 'font-bold' : ''}`}>
                    {num(summary?.partial_fill_rate, 0).toFixed(1)}%
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-zinc-500">Fill quality</span>
                  <span className={`font-mono ${fillQualityTone(fillQuality)} ${qualityRank(fillQuality) === bestQuality ? 'font-bold' : ''}`}>
                    {fillQuality}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-zinc-500">Depth</span>
                  <span className="font-mono text-zinc-300">{summary ? depthSplit({ ...item.execution.summary }) : '--'}</span>
                </div>
              </div>

              <div className="mt-4 border-t border-zinc-900 pt-4">
                <button
                  type="button"
                  onClick={() => setExpandedNotes((current) => ({ ...current, [session.session_id]: !current[session.session_id] }))}
                  className="flex w-full items-center justify-between text-sm text-zinc-300 transition hover:text-zinc-100"
                >
                  <span className="inline-flex items-center gap-2">
                    {expandedNotes[session.session_id] ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                    Note
                  </span>
                </button>
                {expandedNotes[session.session_id] ? (
                  <div className="mt-3 space-y-3">
                    {editingNoteId === session.session_id ? (
                      <div className="space-y-2">
                        <textarea
                          value={noteDraftById[session.session_id] ?? session.note ?? ''}
                          maxLength={500}
                          onChange={(event) => setNoteDraftById((current) => ({ ...current, [session.session_id]: event.target.value }))}
                          className="min-h-[104px] w-full rounded-md border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 outline-none placeholder:text-zinc-500"
                          placeholder="Add session note..."
                        />
                        <div className="flex items-center justify-between gap-3 text-xs text-zinc-500">
                          <span>{(noteDraftById[session.session_id] ?? session.note ?? '').length}/500</span>
                          {noteErrorById[session.session_id] ? <span className="text-rose-300">Save failed</span> : null}
                        </div>
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => { void saveNote(session); }}
                            disabled={savingNoteId === session.session_id}
                            className="rounded-md border border-amber-400/40 bg-amber-400/10 px-3 py-1.5 text-xs text-amber-100 transition hover:border-amber-300 disabled:opacity-60"
                          >
                            {savingNoteId === session.session_id ? 'Saving…' : 'Save'}
                          </button>
                          <button
                            type="button"
                            onClick={() => cancelNoteEdit(session.session_id)}
                            className="rounded-md border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300 transition hover:text-zinc-100"
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    ) : session.note?.trim() ? (
                      <div className="space-y-2">
                        <div className="rounded-md border border-zinc-900 bg-zinc-950 px-3 py-2 text-sm text-zinc-300 whitespace-pre-wrap">
                          {session.note}
                        </div>
                        <button
                          type="button"
                          onClick={() => openNoteEditor(session)}
                          className="inline-flex items-center gap-2 text-xs text-zinc-400 transition hover:text-zinc-100"
                        >
                          <PencilLine size={12} />
                          Edit
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => openNoteEditor(session)}
                        className="text-sm text-amber-200 transition hover:text-amber-100"
                      >
                        + Add note
                      </button>
                    )}
                  </div>
                ) : null}
              </div>
            </div>
          );
        })}

        {loading && selectedIds.length === 0 && (
          <div className={`${cardClass} rounded-lg p-4 text-sm text-zinc-500`}>Loading sessions…</div>
        )}
      </div>

      <div className="grid gap-3 xl:grid-cols-[1fr]">
        <div className={`${cardClass} rounded-lg p-4`}>
          <div className="mb-3 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-zinc-200">Comparison chart</h3>
            <span className="text-xs text-zinc-500">Net PnL · Avg Slippage · Partial Fill % · Fees Paid</span>
          </div>
          <div className="h-72">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={barData} margin={{ left: 8, right: 12, top: 4, bottom: 0 }}>
                <CartesianGrid stroke="#27272a" strokeDasharray="3 3" />
                <XAxis dataKey="metric" stroke="#71717a" fontSize={11} />
                <YAxis stroke="#71717a" fontSize={11} width={56} />
                <Tooltip content={<ComparisonTooltip />} />
                <Legend />
                {selectedData.map((item, index) => (
                  <Bar
                    key={item.session.session_id}
                    dataKey={sessionLabel(item.session.session_id)}
                    fill={SESSION_COLORS[index % SESSION_COLORS.length]}
                    radius={[4, 4, 0, 0]}
                  />
                ))}
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className={`${cardClass} rounded-lg p-4`}>
          <div className="mb-3 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-zinc-200">Slippage over time</h3>
            <span className="text-xs text-zinc-500">Trade index normalised across sessions</span>
          </div>
          <div className="h-72">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={lineData} margin={{ left: 8, right: 12, top: 4, bottom: 0 }}>
                <CartesianGrid stroke="#27272a" strokeDasharray="3 3" />
                <XAxis dataKey="index" stroke="#71717a" fontSize={11} />
                <YAxis stroke="#71717a" fontSize={11} width={48} />
                <Tooltip content={<SlippageCompareTooltip />} />
                <ReferenceLine y={5} stroke="#34d399" strokeDasharray="4 4" />
                <ReferenceLine y={15} stroke="#fb7185" strokeDasharray="4 4" />
                {selectedData.map((item, index) => (
                  <Line
                    key={item.session.session_id}
                    type="monotone"
                    dataKey={sessionLabel(item.session.session_id)}
                    stroke={SESSION_COLORS[index % SESSION_COLORS.length]}
                    strokeWidth={2}
                    dot={false}
                    activeDot={{ r: 4 }}
                  />
                ))}
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>
      </div>
    </section>
  );
}

export default SessionComparatorPanel;
