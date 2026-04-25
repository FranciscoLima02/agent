'use client';

import { useEffect, useRef, useState, useCallback } from 'react';

export type WsMessage = {
  type: string;
  data: any;
  ts: number;
};

export function useWebSocket(url: string) {
  const [connected, setConnected] = useState(false);
  const [lastMessage, setLastMessage] = useState<WsMessage | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimer = useRef<ReturnType<typeof setTimeout>>();
  const shouldReconnect = useRef(true);

  const connect = useCallback(() => {
    if (
      wsRef.current?.readyState === WebSocket.CONNECTING ||
      wsRef.current?.readyState === WebSocket.OPEN
    ) {
      return;
    }

    shouldReconnect.current = true;

    try {
      const ws = new WebSocket(url);
      wsRef.current = ws;

      ws.onopen = () => {
        if (wsRef.current !== ws) {
          ws.close(1000, 'stale socket');
          return;
        }
        setConnected(true);
        // Keepalive ping
        const ping = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) ws.send('ping');
        }, 20_000);
        (ws as any)._ping = ping;
      };

      ws.onmessage = (evt) => {
        try {
          const msg: WsMessage = JSON.parse(evt.data);
          setLastMessage(msg);
        } catch { /* ignore */ }
      };

      ws.onclose = () => {
        clearInterval((ws as any)._ping);
        if (wsRef.current !== ws) return;

        setConnected(false);
        wsRef.current = null;
        if (shouldReconnect.current) {
          reconnectTimer.current = setTimeout(connect, 3000);
        }
      };

      ws.onerror = () => {
        if (wsRef.current === ws) ws.close();
      };
    } catch { /* ignore */ }
  }, [url]);

  useEffect(() => {
    shouldReconnect.current = true;
    const initialConnectTimer = setTimeout(connect, 0);

    return () => {
      shouldReconnect.current = false;
      clearTimeout(initialConnectTimer);
      clearTimeout(reconnectTimer.current);
      const ws = wsRef.current;
      wsRef.current = null;
      if (!ws) return;

      clearInterval((ws as any)._ping);

      if (ws.readyState === WebSocket.CONNECTING) {
        ws.onopen = () => ws.close(1000, 'component unmounted');
        ws.onerror = null;
        ws.onclose = null;
        ws.onmessage = null;
        return;
      }

      if (ws.readyState === WebSocket.OPEN) {
        ws.close(1000, 'component unmounted');
      }
    };
  }, [connect]);

  return { connected, lastMessage };
}
