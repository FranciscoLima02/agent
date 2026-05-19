'use client';

import { useState } from 'react';
import { Brain, Loader2, Play, Radar, Square } from 'lucide-react';
import { api } from '@/lib/api';
import type { AgentState } from './types';
import type { WsStatus } from '@/hooks/useWebSocket';

type Props = {
  agentState: AgentState;
  wsStatus: WsStatus;
  onStateChange: (state: AgentState) => void;
};

export function Controls({ agentState, wsStatus, onStateChange }: Props) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function run(label: string, task: () => Promise<unknown>, nextState?: AgentState) {
    setBusy(label);
    setError(null);
    try {
      await task();
      if (nextState) onStateChange(nextState);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  }

  const isRunning = agentState === 'running';
  const buttonBase = 'inline-flex items-center justify-center gap-2 rounded-md border px-3 py-2 text-sm font-medium transition disabled:cursor-not-allowed disabled:opacity-60';
  const wsTone = wsStatus === 'live' ? 'text-emerald-300' : wsStatus === 'syncing' ? 'text-zinc-400' : 'text-amber-300';
  const wsLabel = wsStatus === 'live' ? 'WS live' : wsStatus === 'syncing' ? 'WS syncing' : 'WS reconnecting';

  return (
    <section className="rounded-lg border border-zinc-800 bg-zinc-950/90 p-3">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-lg font-semibold text-zinc-100">Lronus</h1>
            <span className="rounded border border-amber-400/40 bg-amber-400/10 px-2 py-0.5 text-xs font-semibold text-amber-200">
              PAPER MODE
            </span>
          </div>
          <div className="mt-1 flex items-center gap-2 text-xs text-zinc-500">
            <span className={wsTone}>{wsLabel}</span>
            <span>·</span>
            <span className={isRunning ? 'text-emerald-300' : 'text-zinc-400'}>agent {agentState}</span>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
        <button
          className={`${buttonBase} ${isRunning ? 'border-rose-400/40 bg-rose-400/10 text-rose-200 hover:bg-rose-400/20' : 'border-emerald-400/40 bg-emerald-400/10 text-emerald-200 hover:bg-emerald-400/20'}`}
          disabled={busy !== null}
          onClick={() => run(isRunning ? 'stop' : 'start', isRunning ? api.stopAgent : api.startAgent, isRunning ? 'stopped' : 'running')}
        >
          {busy === 'start' || busy === 'stop' ? <Loader2 size={16} className="animate-spin" /> : isRunning ? <Square size={16} /> : <Play size={16} />}
          {isRunning ? 'Stop agent' : 'Start agent'}
        </button>
        <button className={`${buttonBase} border-zinc-700 bg-zinc-900 text-zinc-200 hover:border-amber-300/50`} disabled={busy !== null} onClick={() => run('scan', () => api.runCycle())}>
          {busy === 'scan' ? <Loader2 size={16} className="animate-spin" /> : <Radar size={16} />}
          Scan all
        </button>
        <button className={`${buttonBase} border-zinc-700 bg-zinc-900 text-zinc-200 hover:border-amber-300/50`} disabled={busy !== null} onClick={() => run('learn', api.train)}>
          {busy === 'learn' ? <Loader2 size={16} className="animate-spin" /> : <Brain size={16} />}
          Learn
        </button>
        </div>
      </div>

      {error && <div className="mt-3 rounded border border-rose-400/30 bg-rose-400/10 px-2 py-1 text-xs text-rose-200">{error}</div>}
    </section>
  );
}
