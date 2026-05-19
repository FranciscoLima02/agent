'use client';

import React, { useRef, useState } from 'react';
import { Activity, Play, RefreshCw, Brain, AlertTriangle, PauseCircle, Power, Radar, Sparkles } from 'lucide-react';
import { api } from '@/lib/api';

interface Props {
  connected: boolean;
  paperTrading: boolean;
  displaySymbol: string;
  cycleSymbol: string;
  cycleCount: number;
  agentRunning: boolean;
  onCycleRun: () => void;
}

export default function Header({ connected, paperTrading, displaySymbol, cycleSymbol, cycleCount, agentRunning, onCycleRun }: Props) {
  const [runningCycle, setRunningCycle] = useState(false);
  const [training, setTraining] = useState(false);
  const [togglingAgent, setTogglingAgent] = useState(false);
  const [notice, setNotice] = useState<{ text: string; tone: 'ok' | 'warn' | 'error' } | null>(null);
  const noticeTimer = useRef<number | null>(null);

  const showNotice = (text: string, tone: 'ok' | 'warn' | 'error' = 'ok') => {
    if (noticeTimer.current) window.clearTimeout(noticeTimer.current);
    setNotice({ text, tone });
    noticeTimer.current = window.setTimeout(() => setNotice(null), 5000);
  };

  const handleRunCycle = async () => {
    setRunningCycle(true);
    setNotice({ text: 'Scanning all markets...', tone: 'warn' });
    try {
      const res = await api.runCycle(cycleSymbol);
      showNotice(
        res.status === 'busy'
          ? 'Scan already running'
          : `Scan finished: ${res.status}`,
        res.status === 'busy' ? 'warn' : 'ok',
      );
      onCycleRun();
    } catch (e: any) {
      showNotice(`Scan failed: ${e.message}`, 'error');
    } finally {
      setRunningCycle(false);
    }
  };

  const handleTrain = async () => {
    setTraining(true);
    setNotice({ text: 'Updating learning memory...', tone: 'warn' });
    try {
      const res = await api.train();
      showNotice(res.message ?? 'Learning updated', 'ok');
      onCycleRun();
    } catch (e: any) {
      showNotice(`Learning failed: ${e.message}`, 'error');
    } finally {
      setTraining(false);
    }
  };

  const handleToggleAgent = async () => {
    setTogglingAgent(true);
    setNotice({ text: agentRunning ? 'Stopping agent...' : 'Starting agent...', tone: 'warn' });
    try {
      const res = agentRunning ? await api.stopAgent() : await api.startAgent();
      showNotice(res.message ?? (res.running ? 'Agent started' : 'Agent stopped'), 'ok');
      onCycleRun();
    } catch (e: any) {
      showNotice(`Agent action failed: ${e.message}`, 'error');
    } finally {
      setTogglingAgent(false);
    }
  };

  const noticeClass =
    notice?.tone === 'error'
      ? 'badge-red'
      : notice?.tone === 'warn'
        ? 'badge-yellow'
        : 'badge-green';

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
      <span className="badge-blue text-xs px-2 py-1 rounded font-mono">{displaySymbol}</span>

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

      <div className="ml-auto flex min-w-0 items-center gap-2">
        {notice && (
          <span className={`max-w-[260px] truncate rounded-full px-3 py-1 text-[11px] animate-slide-in hidden md:block ${noticeClass}`}>
            {notice.text}
          </span>
        )}

        <button
          onClick={handleToggleAgent}
          disabled={togglingAgent}
          title={agentRunning ? 'Stop automatic Kronos cycles' : 'Start automatic Kronos cycles'}
          className="flex h-9 items-center gap-2 rounded-lg px-3 text-xs font-semibold transition-all disabled:opacity-50"
          style={{
            background: agentRunning ? 'rgba(255,68,102,0.15)' : 'rgba(0,224,106,0.15)',
            border: agentRunning ? '1px solid rgba(255,68,102,0.3)' : '1px solid rgba(0,224,106,0.3)',
            color: agentRunning ? 'var(--red)' : 'var(--green)',
          }}
        >
          {togglingAgent ? (
            <RefreshCw size={12} className="animate-spin" />
          ) : agentRunning ? (
            <PauseCircle size={12} />
          ) : (
            <Power size={12} />
          )}
          <span className="hidden sm:block">{agentRunning ? 'Stop Agent' : 'Start Agent'}</span>
        </button>

        <div
          className="hidden items-center overflow-hidden rounded-lg border md:flex"
          style={{
            background: 'rgba(15,22,41,0.72)',
            borderColor: 'var(--border)',
          }}
        >
          <button
            onClick={handleRunCycle}
            disabled={runningCycle}
            title="Run one immediate global Kronos scan across all loaded markets"
            className="flex h-9 items-center gap-2 border-r px-3 text-xs font-semibold transition-all disabled:opacity-50"
            style={{
              borderColor: 'var(--border)',
              color: 'var(--green)',
            }}
          >
            {runningCycle ? <RefreshCw size={13} className="animate-spin" /> : <Radar size={13} />}
            <span>{runningCycle ? 'Scanning' : 'Scan all'}</span>
          </button>

          <button
            onClick={handleTrain}
            disabled={training}
            title="Refresh the local learning layer from closed paper trades"
            className="flex h-9 items-center gap-2 px-3 text-xs font-semibold transition-all disabled:opacity-50"
            style={{ color: 'var(--purple)' }}
          >
            {training ? <RefreshCw size={13} className="animate-spin" /> : <Sparkles size={13} />}
            <span>{training ? 'Learning' : 'Learn'}</span>
          </button>
        </div>

        <div className="flex items-center gap-1 md:hidden">
          <button
            onClick={handleRunCycle}
            disabled={runningCycle}
            title="Scan all markets"
            className="flex h-9 w-9 items-center justify-center rounded-lg font-medium transition-all disabled:opacity-50"
            style={{
              background: 'rgba(0,224,106,0.15)',
              border: '1px solid rgba(0,224,106,0.3)',
              color: 'var(--green)',
            }}
          >
            {runningCycle ? <RefreshCw size={14} className="animate-spin" /> : <Play size={14} />}
          </button>

          <button
            onClick={handleTrain}
            disabled={training}
            title="Update learning memory"
            className="flex h-9 w-9 items-center justify-center rounded-lg font-medium transition-all disabled:opacity-50"
            style={{
              background: 'rgba(168,85,247,0.15)',
              border: '1px solid rgba(168,85,247,0.3)',
              color: 'var(--purple)',
            }}
          >
            {training ? <RefreshCw size={14} className="animate-spin" /> : <Brain size={14} />}
          </button>
        </div>
      </div>
    </header>
  );
}
