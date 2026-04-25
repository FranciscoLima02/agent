'use client';

import React, { useState } from 'react';
import { Activity, Play, RefreshCw, Brain, AlertTriangle } from 'lucide-react';
import { api } from '@/lib/api';

interface Props {
  connected: boolean;
  paperTrading: boolean;
  symbol: string;
  cycleCount: number;
  onCycleRun: () => void;
}

export default function Header({ connected, paperTrading, symbol, cycleCount, onCycleRun }: Props) {
  const [runningCycle, setRunningCycle] = useState(false);
  const [training, setTraining] = useState(false);
  const [msg, setMsg] = useState('');

  const handleRunCycle = async () => {
    setRunningCycle(true);
    setMsg('');
    try {
      const res = await api.runCycle();
      setMsg(`Cycle done: ${res.status}`);
      onCycleRun();
    } catch (e: any) {
      setMsg(`Error: ${e.message}`);
    } finally {
      setRunningCycle(false);
      setTimeout(() => setMsg(''), 4000);
    }
  };

  const handleTrain = async () => {
    setTraining(true);
    setMsg('');
    try {
      const res = await api.train();
      setMsg(res.message ?? 'Done');
    } catch (e: any) {
      setMsg(`Error: ${e.message}`);
    } finally {
      setTraining(false);
      setTimeout(() => setMsg(''), 4000);
    }
  };

  return (
    <header
      className="sticky top-0 z-50 flex items-center gap-3 px-4 py-3"
      style={{
        background: 'rgba(10,14,26,0.92)',
        backdropFilter: 'blur(12px)',
        borderBottom: '1px solid var(--border)',
      }}
    >
      {/* Logo */}
      <div className="flex items-center gap-2 mr-2">
        <Activity size={18} className="text-[var(--green)]" />
        <span className="text-sm font-bold tracking-wider text-[var(--text-primary)] hidden sm:block">
          FUTURES<span className="text-[var(--green)]">BOT</span>
        </span>
      </div>

      {/* Symbol */}
      <span className="badge-blue text-xs px-2 py-1 rounded font-mono">{symbol}</span>

      {/* Mode */}
      {paperTrading ? (
        <span className="badge-yellow text-[10px] px-2 py-0.5 rounded-full uppercase">Paper</span>
      ) : (
        <span className="badge-red text-[10px] px-2 py-0.5 rounded-full flex items-center gap-1 uppercase">
          <AlertTriangle size={9} /> Live
        </span>
      )}

      {/* WS status */}
      <span className={`text-[10px] px-2 py-0.5 rounded-full ${connected ? 'badge-green' : 'badge-red'}`}>
        {connected ? '● Connected' : '○ Reconnecting'}
      </span>

      {/* Cycle count */}
      {cycleCount > 0 && (
        <span className="text-[10px] text-[var(--text-muted)] hidden md:block">
          Cycle #{cycleCount}
        </span>
      )}

      <div className="ml-auto flex items-center gap-2">
        {msg && (
          <span className="text-[11px] text-[var(--yellow)] animate-slide-in hidden md:block">
            {msg}
          </span>
        )}

        <button
          onClick={handleTrain}
          disabled={training}
          className="flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-lg font-medium transition-all disabled:opacity-50"
          style={{
            background: 'rgba(168,85,247,0.15)',
            border: '1px solid rgba(168,85,247,0.3)',
            color: '#a855f7',
          }}
        >
          {training ? <RefreshCw size={12} className="animate-spin" /> : <Brain size={12} />}
          <span className="hidden sm:block">Retrain</span>
        </button>

        <button
          onClick={handleRunCycle}
          disabled={runningCycle}
          className="flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-lg font-medium transition-all disabled:opacity-50"
          style={{
            background: 'rgba(0,224,106,0.15)',
            border: '1px solid rgba(0,224,106,0.3)',
            color: 'var(--green)',
          }}
        >
          {runningCycle ? <RefreshCw size={12} className="animate-spin" /> : <Play size={12} />}
          <span className="hidden sm:block">Run Cycle</span>
        </button>
      </div>
    </header>
  );
}
