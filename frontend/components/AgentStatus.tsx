'use client';

import React from 'react';
import { Bot, CheckCircle2, XCircle, Loader2, Clock, Brain, Activity } from 'lucide-react';

interface AgentInfo {
  name: string;
  status: string;
  [key: string]: any;
}

interface OrchestratorInfo {
  running: boolean;
  halt_trading?: boolean;
  risk_flags?: string[];
  cycle_count: number;
  last_cycle_time: number | null;
  last_error: string | null;
  last_reconciliation?: {
    ok: boolean;
    checked_at: number | null;
    mode: string;
    exchange_open: number;
    db_open: number;
    external_ids: string[];
    stale_ids: string[];
    flags: string[];
  } | null;
  last_cycle_diagnostics?: {
    cycle: number;
    symbols_scanned: number;
    executed: number;
    blocked: number;
    status_counts: Record<string, number>;
    top_blockers: Array<{ reason: string; count: number }>;
    examples: Array<{
      symbol?: string;
      status: string;
      category: string;
      reason: string;
    }>;
    elapsed_seconds: number;
  } | null;
}

interface PositionInfo {
  symbol: string;
  side: string;
  vol?: number;
  position_id?: string;
}

interface Props {
  agents: Record<string, AgentInfo>;
  orchestrator: OrchestratorInfo | null;
  positions?: PositionInfo[];
}

function StatusIcon({ status }: { status: string }) {
  if (status === 'ok')      return <CheckCircle2 size={12} className="text-emerald-400" />;
  if (status === 'error')   return <XCircle size={12} className="text-red-400" />;
  if (status === 'running') return <Loader2 size={12} className="text-yellow-400 animate-spin" />;
  if (status === 'training')return <Brain size={12} className="text-purple-400 animate-pulse" />;
  return <Clock size={12} className="text-gray-500" />;
}

function StatusBadge({ status }: { status: string }) {
  const cls =
    status === 'ok'       ? 'badge-green' :
    status === 'error'    ? 'badge-red' :
    status === 'running'  ? 'badge-yellow' :
    status === 'training' ? 'badge-purple' :
    'badge-blue';

  return (
    <span className={`${cls} text-[10px] px-2 py-0.5 rounded-full uppercase`}>
      {status}
    </span>
  );
}

function AgentCard({ agent, positions = [] }: { agent: AgentInfo; positions?: PositionInfo[] }) {
  if (agent.name === 'ExecutionAgent' && agent.symbols && typeof agent.symbols === 'object') {
    return <ExecutionAgentCard agent={agent} positions={positions} />;
  }

  const extras = Object.entries(agent)
    .filter(([k]) => !['name', 'status'].includes(k))
    .slice(0, 4);

  return (
    <div className="rounded-lg p-3" style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)' }}>
      <div className="flex items-center justify-between mb-2">
        <div className="flex items-center gap-1.5">
          <StatusIcon status={agent.status} />
          <span className="text-xs font-semibold text-[var(--text-primary)]">
            {agent.name?.replace('Agent', '')}
          </span>
        </div>
        <StatusBadge status={agent.status} />
      </div>
      <div className="space-y-0.5">
        {extras.map(([k, v]) => (
          <div key={k} className="flex justify-between text-[10px]">
            <span className="text-[var(--text-muted)] capitalize">{k.replace(/_/g, ' ')}</span>
            <span className="font-mono text-[var(--text-primary)] truncate max-w-[120px]">
              {formatExtra(k, v)}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

function ExecutionAgentCard({ agent, positions }: { agent: AgentInfo; positions: PositionInfo[] }) {
  const symbols = Object.entries(agent.symbols ?? {}) as [string, AgentInfo][];
  const openBySymbol = positions.reduce<Record<string, PositionInfo[]>>((acc, position) => {
    if (!position.symbol) return acc;
    acc[position.symbol] = [...(acc[position.symbol] ?? []), position];
    return acc;
  }, {});
  const active = Object.entries(openBySymbol).sort(([, a], [, b]) => b.length - a.length);
  const activeOrders = positions.length;

  return (
    <div className="rounded-lg p-3 sm:col-span-2" style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)' }}>
      <div className="flex items-center justify-between mb-2">
        <div className="flex items-center gap-1.5">
          <StatusIcon status={agent.status} />
          <span className="text-xs font-semibold text-[var(--text-primary)]">Execution</span>
        </div>
        <StatusBadge status={agent.status} />
      </div>

      <div className="grid grid-cols-3 gap-2 text-[10px]">
        <MiniStat label="Symbols" value={symbols.length.toString()} />
        <MiniStat label="Open Symbols" value={active.length.toString()} />
        <MiniStat label="Positions" value={activeOrders.toString()} />
      </div>

      <div className="mt-2 space-y-1">
        {active.length === 0 ? (
          <div className="rounded-md border border-[rgba(255,255,255,0.06)] bg-[rgba(10,14,26,0.45)] px-2 py-1.5 text-[10px] text-[var(--text-muted)]">
            No open execution positions
          </div>
        ) : (
          active.slice(0, 4).map(([symbol, symbolPositions]) => (
            <div
              key={symbol}
              className="flex items-center justify-between gap-2 rounded-md border border-[rgba(255,255,255,0.06)] bg-[rgba(10,14,26,0.45)] px-2 py-1.5 text-[10px]"
            >
              <span className="flex min-w-0 items-center gap-1 font-mono text-[var(--text-primary)]">
                <Activity size={10} className="shrink-0 text-[var(--green)]" />
                <span className="truncate">{symbol}</span>
              </span>
              <span className="shrink-0 text-[var(--text-muted)]">
                {symbolPositions[0]?.side ?? 'open'} · {symbolPositions.length} position{symbolPositions.length === 1 ? '' : 's'}
              </span>
            </div>
          ))
        )}
        {active.length > 4 && (
          <div className="text-[10px] text-[var(--text-muted)]">
            +{active.length - 4} more open symbols
          </div>
        )}
      </div>
    </div>
  );
}

function MiniStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-md border border-[rgba(255,255,255,0.06)] bg-[rgba(10,14,26,0.45)] px-2 py-1.5">
      <div className="uppercase tracking-wider text-[var(--text-muted)]">{label}</div>
      <div className="font-mono text-sm text-[var(--text-primary)]">{value}</div>
    </div>
  );
}

function formatExtra(key: string, value: any): string {
  if (value == null) return '—';
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  if (typeof value === 'number') return Number.isInteger(value) ? String(value) : value.toFixed(3);
  if (key === 'adaptive' || key === 'adaptive_strategy') {
    const samples = value.sample_count ?? 0;
    const risk = value.risk_multiplier != null ? `${Math.round(value.risk_multiplier * 100)}%` : '100%';
    const wr = value.win_rate != null ? `${Math.round(value.win_rate * 100)}%` : '—';
    return `${samples} samples · ${wr} WR · ${risk} risk`;
  }
  if (typeof value === 'object') return 'summary available';
  return String(value);
}

export default function AgentStatus({ agents, orchestrator, positions = [] }: Props) {
  const agentList = Object.values(agents ?? {});
  const diagnostics = orchestrator?.last_cycle_diagnostics;
  const reconciliation = orchestrator?.last_reconciliation;

  return (
    <div className="card">
      <div className="flex items-center gap-2 mb-3">
        <Bot size={16} className="text-[var(--blue)]" />
        <h2 className="text-sm font-semibold text-[var(--text-primary)] uppercase tracking-wider">
          Agent Status
        </h2>
        {orchestrator && (
          <span className={`ml-auto text-[10px] px-2 py-0.5 rounded-full ${orchestrator.running ? 'badge-green' : 'badge-red'}`}>
            {orchestrator.running ? '● LIVE' : '○ STOPPED'}
          </span>
        )}
      </div>

      {orchestrator && (
        <div className="mb-3 p-2 rounded-lg text-[11px] space-y-1"
             style={{ background: 'var(--bg-primary)', border: '1px solid var(--border)' }}>
          <div className="flex justify-between">
            <span className="text-[var(--text-muted)]">Cycles</span>
            <span className="font-mono text-[var(--text-primary)]">{orchestrator.cycle_count}</span>
          </div>
          <div className="flex justify-between">
            <span className="text-[var(--text-muted)]">Kill Switch</span>
            <span className={`font-mono ${orchestrator.halt_trading ? 'text-red-400' : 'text-emerald-400'}`}>
              {orchestrator.halt_trading ? 'HALTED' : 'armed'}
            </span>
          </div>
          {orchestrator.last_error && (
            <div className="text-red-400 truncate">⚠ {orchestrator.last_error}</div>
          )}
          {(orchestrator.risk_flags ?? []).slice(-2).map((flag, index) => (
            <div key={`${flag}-${index}`} className="truncate text-red-300">
              {flag}
            </div>
          ))}
        </div>
      )}

      {reconciliation && (
        <div
          className="mb-3 rounded-lg p-2 text-[10px] space-y-1"
          style={{ background: 'var(--bg-primary)', border: '1px solid var(--border)' }}
        >
          <div className="flex items-center justify-between">
            <span className="uppercase tracking-wider text-[var(--text-muted)]">Reconciliation</span>
            <span className={`font-mono ${reconciliation.ok ? 'text-emerald-400' : 'text-red-400'}`}>
              {reconciliation.ok ? 'OK' : 'DIVERGED'}
            </span>
          </div>
          <div className="flex justify-between text-[var(--text-muted)]">
            <span>{reconciliation.mode}</span>
            <span className="font-mono text-[var(--text-primary)]">
              exchange {reconciliation.exchange_open} · db {reconciliation.db_open}
            </span>
          </div>
          {reconciliation.flags?.slice(0, 2).map((flag, index) => (
            <div key={`${flag}-${index}`} className="truncate text-red-300">
              {flag}
            </div>
          ))}
        </div>
      )}

      {diagnostics && diagnostics.symbols_scanned > 0 && (
        <div
          className="mb-3 rounded-lg p-2 text-[10px] space-y-2"
          style={{ background: 'var(--bg-primary)', border: '1px solid var(--border)' }}
        >
          <div className="flex items-center justify-between">
            <span className="uppercase tracking-wider text-[var(--text-muted)]">Last cycle gates</span>
            <span className="font-mono text-[var(--text-primary)]">
              {diagnostics.executed}/{diagnostics.symbols_scanned} executed
            </span>
          </div>

          {diagnostics.top_blockers?.length > 0 ? (
            <div className="grid grid-cols-1 gap-1">
              {diagnostics.top_blockers.slice(0, 4).map((item) => (
                <div
                  key={item.reason}
                  className="flex items-center justify-between gap-2 rounded-md border border-[rgba(255,255,255,0.06)] bg-[rgba(10,14,26,0.45)] px-2 py-1"
                >
                  <span className="truncate text-[var(--text-muted)]">{item.reason}</span>
                  <span className="font-mono text-[var(--text-primary)]">{item.count}</span>
                </div>
              ))}
            </div>
          ) : (
            <div className="rounded-md border border-[rgba(0,224,106,0.16)] bg-[rgba(0,224,106,0.06)] px-2 py-1 text-emerald-300">
              No blockers in the last cycle
            </div>
          )}

          {diagnostics.examples?.length > 0 && (
            <div className="space-y-0.5">
              {diagnostics.examples.slice(0, 3).map((item, index) => (
                <div key={`${item.symbol ?? 'symbol'}-${index}`} className="truncate text-[var(--text-muted)]">
                  <span className="font-mono text-[var(--text-primary)]">{item.symbol ?? '—'}</span>
                  {' · '}
                  {item.category}: {item.reason}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {agentList.map((a) => (
          <AgentCard key={a.name} agent={a} positions={positions} />
        ))}
      </div>
    </div>
  );
}
