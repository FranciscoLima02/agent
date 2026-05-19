# Local LLM Setup

The agent can run its AI decision layer without OpenAI API calls by using a local OpenAI-compatible server.

## Ollama

1. Install Ollama.
2. Pull a JSON-capable instruct model:

```bash
ollama pull qwen2.5:7b-instruct
```

3. Set these values in `backend/.env`:

```env
LLM_PROVIDER=local
LOCAL_OPENAI_BASE_URL=http://localhost:11434/v1
LOCAL_OPENAI_API_KEY=ollama
LOCAL_OPENAI_MODEL=qwen2.5:7b-instruct
```

4. Restart the backend:

```bash
cd backend
. .venv/bin/activate
python main.py
```

## LM Studio

Use an OpenAI-compatible local server and set:

```env
LLM_PROVIDER=local
LOCAL_OPENAI_BASE_URL=http://localhost:1234/v1
LOCAL_OPENAI_API_KEY=lm-studio
LOCAL_OPENAI_MODEL=<loaded-model-name>
```

## Memory

The agent memory does not live in OpenAI. It stays local:

- closed/open trades: `backend/db/trades.db`
- adaptive strategy params: `agent_params` table inside `trades.db`
- ML model: `backend/models/model.pkl`
- post-close timing analysis: columns in the `trades` table

Switching to a local LLM keeps this memory.

## Disable LLM Calls Completely

To use only deterministic logic and the ML/adaptive layers:

```env
LLM_PROVIDER=disabled
```
