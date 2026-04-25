'use client';

import React, { useState } from 'react';
import { Bot, Send, UserRound, Loader2 } from 'lucide-react';
import { api } from '@/lib/api';

type ChatMessage = {
  role: 'user' | 'agent';
  content: string;
};

interface Props {
  symbol: string;
}

export default function AgentChat({ symbol }: Props) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const text = input.trim();
    if (!text || loading) return;

    setInput('');
    setLoading(true);
    setMessages((current) => [...current, { role: 'user', content: text }]);

    try {
      const response = await api.chat(text, symbol);
      setMessages((current) => [
        ...current,
        { role: 'agent', content: response.answer ?? 'No answer returned.' },
      ]);
    } catch (error) {
      setMessages((current) => [
        ...current,
        { role: 'agent', content: 'I could not read the agent state right now.' },
      ]);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="card flex flex-col min-h-[260px]">
      <div className="flex items-center gap-2 mb-3">
        <Bot size={16} className="text-[var(--green)]" />
        <h2 className="text-sm font-semibold text-[var(--text-primary)] uppercase tracking-wider">
          Agent Chat
        </h2>
        <span className="ml-auto text-[10px] px-2 py-0.5 rounded-full badge-blue font-mono">
          {symbol}
        </span>
      </div>

      <div className="flex-1 space-y-2 overflow-y-auto pr-1 max-h-[300px]">
        {messages.length === 0 ? (
          <div className="flex items-center justify-center h-24 rounded-lg text-xs text-[var(--text-muted)]"
               style={{ background: 'var(--bg-secondary)', border: '1px dashed var(--border)' }}>
            Ask about the latest signal.
          </div>
        ) : (
          messages.map((message, index) => (
            <div
              key={`${message.role}-${index}`}
              className={`flex gap-2 ${message.role === 'user' ? 'justify-end' : 'justify-start'}`}
            >
              {message.role === 'agent' && <Bot size={14} className="mt-2 text-[var(--green)] shrink-0" />}
              <div
                className="rounded-lg px-3 py-2 text-[11px] leading-relaxed whitespace-pre-wrap max-w-[85%]"
                style={{
                  background: message.role === 'user' ? 'rgba(55,125,255,0.18)' : 'var(--bg-secondary)',
                  border: '1px solid var(--border)',
                  color: 'var(--text-primary)',
                }}
              >
                {message.content}
              </div>
              {message.role === 'user' && <UserRound size={14} className="mt-2 text-[var(--blue)] shrink-0" />}
            </div>
          ))
        )}
      </div>

      <form onSubmit={submit} className="mt-3 flex gap-2">
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          className="min-w-0 flex-1 rounded-lg px-3 py-2 text-xs outline-none"
          style={{
            background: 'var(--bg-secondary)',
            border: '1px solid var(--border)',
            color: 'var(--text-primary)',
          }}
          placeholder="Why did it hold?"
        />
        <button
          type="submit"
          disabled={loading || !input.trim()}
          className="w-10 h-10 rounded-lg flex items-center justify-center badge-green disabled:opacity-40 disabled:cursor-not-allowed"
          aria-label="Send"
        >
          {loading ? <Loader2 size={15} className="animate-spin" /> : <Send size={15} />}
        </button>
      </form>
    </div>
  );
}
