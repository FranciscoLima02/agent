# Agent Builder Setup

This project should keep execution, risk, exchange reconciliation, database state, and kill switches inside the FastAPI backend. The OpenAI Agent Builder should act as the conversational supervisor that calls the backend through authenticated tools.

## 1. Expose the backend

Localhost cannot be reached by OpenAI-hosted tools. For testing, expose the backend with a temporary HTTPS tunnel:

```bash
ngrok http 8000
```

For production, deploy the backend behind HTTPS on a server/VPS/container platform.

## 2. Configure auth

Set a strong token in `backend/.env`:

```env
AGENT_API_TOKEN=replace-with-a-long-random-token
```

Agent Builder tools must send:

```http
Authorization: Bearer <AGENT_API_TOKEN>
```

Do not expose the backend publicly without this token.

## 3. Import tools

Use the schema endpoint:

```text
https://YOUR_PUBLIC_BACKEND_URL/agent-builder/openapi.json
```

Replace the server URL in Agent Builder with your ngrok/deployed HTTPS URL.

Available secured tool routes:

```text
GET  /agent-builder/status
GET  /agent-builder/metrics
GET  /agent-builder/positions
GET  /agent-builder/trades
GET  /agent-builder/equity-curve
POST /agent-builder/run-cycle
POST /agent-builder/train
POST /agent-builder/chat
```

## 4. Agent instructions

```text
You are FuturesBot, an AI supervisor for a MEXC USDT perpetual futures trading system.

Your job is to analyze the bot state, explain decisions, monitor risk, and call backend tools only when appropriate.

You must never invent trades, balances, PnL, positions, win rate, exchange data, fees, or funding. Always use backend tool data.

You operate in paper mode unless the backend explicitly reports live mode enabled.

Before suggesting or triggering any trade cycle, check:
- agent status
- open positions
- account balance/equity
- daily/live PnL
- recent trades
- risk flags
- model status
- OpenAI API/quota status
- whether trading is halted

You may call run-cycle only when the backend is healthy and not already running a cycle.

You must explain clearly why a trade was opened, skipped, vetoed, held, or closed.

Never bypass risk rules.
Never force trades.
Never recommend increasing size after losses without statistical evidence.
Never hide API, exchange, quota, risk, slippage, funding, or reconciliation errors.

If live mode is enabled:
- be extra conservative
- warn before any live execution
- require explicit user approval for live trade actions
- prioritize capital preservation over activity
```

## 5. Recommended first test

Ask the Agent Builder:

```text
Check the current trading agent status, explain why it is or is not trading, and do not run a cycle yet.
```

Then test:

```text
Run one paper cycle for BTC_USDT and explain the result.
```
