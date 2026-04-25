'use client';

import React from 'react';
import { Cpu, CheckCircle2, XCircle, MinusCircle, PauseCircle } from 'lucide-react';
import { confidenceColor } from '@/lib/utils';

interface Decision {
  action: string;
  confidence: number;
  reason: string;
}

interface Risk {
  approved: boolean;
  reason: string;
  leverage: number;
  position_size: number;
  tp_price: number;
  sl_price: number;
  risk_amount: number;
  kelly_fraction: number;
}

interface Props {
  decision: Decision | null;
  risk: Risk | null;
}

function ActionIcon({ action }: { action: string }) {
  if (action === 'long')  return <CheckCircle2 size={14} className="text-emerald-400" />;
  if (action === 'short') return <XCircle      size={14} className="text-red-400" />;
  if (action === 'close') return <MinusCircle  size={14} className="text-yellow-400" />;
  return <PauseCircle size={14} className="text-blue-400" />;
}

export default function DecisionPanel({ decision, risk }: Props) {
  return (
    <div className="card space-y-3">
      <div className="flex items-center gap-2">
        <Cpu size={16} className="text-[var(--purple)]" />
        <h2 className="text-sm font-semibold text-[var(--text-primary)] uppercase tracking-wider">
          AI Decision
        </h2>
      </div>

      {decision ? (
        <>
          <div className="flex items-center gap-3 p-3 rounded-lg"
               style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)' }}>
            <ActionIcon action={decision.action} />
            <div className="flex-1">
              <div className="flex items-center gap-2">
                <span className={`text-sm font-bold uppercase ${
                  decision.action === 'long'  ? 'text-emerald-400' :
                  decision.action === 'short' ? 'text-red-400' :
                  decision.action === 'hold'  ? 'text-blue-400' : 'text-yellow-400'
                }`}>{decision.action}</span>
                <span className={`text-xs font-mono ${confidenceColor(decision.confidence)}`}>
                  {(decision.confidence * 100).toFixed(0)}% conf
                </span>
              </div>
              {decision.reason && (
                <p className="text-[10px] text-[var(--text-muted)] mt-0.5 italic">&ldquo;{decision.reason}&rdquo;</p>
              )}
            </div>
          </div>

          {/* Confidence bar */}
          <div className="space-y-1">
            <div className="flex justify-between text-[10px] text-[var(--text-muted)]">
              <span>Confidence</span>
              <span className={confidenceColor(decision.confidence)}>
                {(decision.confidence * 100).toFixed(1)}%
              </span>
            </div>
            <div className="h-1.5 rounded-full overflow-hidden" style={{ background: 'var(--bg-secondary)' }}>
              <div
                className="h-full rounded-full transition-all duration-700"
                style={{
                  width: `${(decision.confidence * 100).toFixed(1)}%`,
                  background: decision.confidence >= 0.75 ? 'var(--green)' :
                              decision.confidence >= 0.6  ? 'var(--yellow)' : 'var(--red)',
                }}
              />
            </div>
          </div>
        </>
      ) : (
        <div className="flex items-center justify-center h-12 rounded-lg text-xs text-[var(--text-muted)]"
             style={{ background: 'var(--bg-secondary)', border: '1px dashed var(--border)' }}>
          Awaiting decision...
        </div>
      )}

      {/* Risk params */}
      {risk && (
        <div className="p-3 rounded-lg space-y-2"
             style={{ background: 'var(--bg-secondary)', border: `1px solid ${risk.approved ? 'rgba(0,224,106,0.2)' : 'rgba(255,68,102,0.2)'}` }}>
          <div className="flex items-center gap-2">
            <span className={`text-[10px] px-2 py-0.5 rounded-full ${risk.approved ? 'badge-green' : 'badge-red'}`}>
              {risk.approved ? '✓ Risk OK' : '✗ Vetoed'}
            </span>
            {!risk.approved && (
              <span className="text-[10px] text-red-400 italic truncate">{risk.reason}</span>
            )}
          </div>
          {risk.approved && (
            <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-[10px]">
              {[
                ['Leverage',  `${risk.leverage}x`],
                ['Size',      risk.position_size?.toFixed(4)],
                ['Risk $',    risk.risk_amount?.toFixed(2)],
                ['Kelly f',   `${(risk.kelly_fraction * 100).toFixed(2)}%`],
                ['TP',        risk.tp_price?.toFixed(2)],
                ['SL',        risk.sl_price?.toFixed(2)],
              ].map(([k, v]) => (
                <div key={k} className="flex justify-between">
                  <span className="text-[var(--text-muted)]">{k}</span>
                  <span className="font-mono text-[var(--text-primary)]">{v}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
