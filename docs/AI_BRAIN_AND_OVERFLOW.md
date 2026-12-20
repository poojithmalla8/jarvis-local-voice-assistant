# AI Brain stack and the Jarvis 45-second overflow router

Added 2026-12-20. The Beelink runs a separate **AI Brain** Docker Compose project
(`~/ai-brain`, data on `/mnt/ssd/ai-brain/`) next to the Jarvis voice stack. Jarvis's
Home Assistant conversation agent now reaches the local model **through the AI Brain
overflow router**, so slow or very long *general-knowledge* questions can be answered by
free cloud models, while everything private stays on the Beelink.

All hostnames below use the repo's placeholder style (`YOUR-TAILNET`).

## 1. AI Brain services

| Container | What it does | Local address (localhost only) | Tailnet HTTPS (private, no Funnel) |
|---|---|---|---|
| `ai-brain-hindsight` | Hindsight agent memory (API + MCP, bank `<your-bank>`) | `127.0.0.1:8888` API/MCP, `127.0.0.1:9999` Web UI | `https://<your-tailnet-host>.YOUR-TAILNET.ts.net:8888` (API/MCP), `:8889` (UI) |
| `ai-brain-vault-mcp` | MCP server for an Obsidian-compatible markdown vault | `127.0.0.1:8890` | `https://<your-tailnet-host>.YOUR-TAILNET.ts.net:8890/mcp` |
| `ai-brain-freellmapi` | FreeLLMAPI: pools free-tier cloud LLM providers behind one OpenAI-compatible `/v1` | `127.0.0.1:8891` | `https://<your-tailnet-host>.YOUR-TAILNET.ts.net:8891` (dashboard) |
| `ai-brain-llm-router` | Overflow router (this repo: [`ai-brain/llm-router/`](../ai-brain/llm-router/app.py)) | `127.0.0.1:8892` | not exposed |

Every container is bound to localhost, restarts unless stopped, and has memory/CPU caps so it
cannot starve Home Assistant or the voice services. Router settings and keys live in
`~/ai-brain/.env` (mode 600, never committed).

## 2. How Jarvis uses the router

```mermaid
flowchart TD
    MIC["Echo Show 5 microphone<br/>wake word: Jarvis"] --> GATE["voice-gate<br/>voice lock / guest PIN<br/>(always local)"]
    GATE --> STT["Speech-to-Phrase / Whisper<br/>(local)"]
    STT --> HA["Home Assistant Assist pipeline<br/>prefer_local_intents = true"]
    HA -->|"lights, fan, TV, media, routines,<br/>time, weather, bedroom temp,<br/>Away Mode, guest PIN"| LOCALINT["Local custom_sentences intents<br/>100% local, LLM never called"]
    HA -->|"no local intent matched:<br/>general questions"| OLLAMAINT["HA Ollama conversation agent<br/>model jarvis:latest<br/>URL http://127.0.0.1:8892"]
    OLLAMAINT --> R{"ai-brain-llm-router<br/>127.0.0.1:8892"}
    R -->|"private / security / home-control /<br/>PIN / tool-result follow-up,<br/>or learning models"| LOCAL["Local Ollama<br/>127.0.0.1:11434<br/>jarvis:latest"]
    R -->|"short general question,<br/>local answers within 45 s"| LOCAL
    R -->|"general question and<br/>(conversation > 2,500 chars<br/>or local first token > 45 s)"| FREE["FreeLLMAPI 127.0.0.1:8891<br/>free cloud providers, model auto"]
    FREE -->|"offline / rate-limited / error"| LOCAL
    SC["Nightly self-learning<br/>jarvis-selfcorrect"] -->|"direct, never via router"| LOCAL
    HIND["Hindsight"] --> R
```

### Order of handling

1. **Local intents first.** The Jarvis pipeline has `prefer_local_intents: true`, so Home
   Assistant `custom_sentences` / Speech-to-Phrase intents handle lights, the fan, TV, media,
   routines, time, date, weather, bedroom temperature, Away Mode / Bedroom Guard and the
   voice-lock / guest-PIN phrases **before any LLM is called**. Those never reach the router.
2. **Only unmatched speech reaches the LLM**, and the HA Ollama integration now sends it to the
   router (`http://127.0.0.1:8892`) instead of Ollama directly (`http://127.0.0.1:11434`).
   HA uses Ollama's native streaming `/api/chat` with Assist tools, plus `/api/tags` on setup;
   the router passes local native requests through unchanged, so streaming and tool calls
   behave exactly as with direct Ollama.

### Router rules for Jarvis models (names starting with `jarvis`)

| Request | Where it is answered |
|---|---|
| Any user/assistant turn with a security, secret, PIN, guest, Away Mode, cloud or smart-home keyword (lights, fan, TV, media, routines, timers, bedroom, devices, ...) | **Local Ollama only** (reason `jarvis-private-local-only:private-or-home-keyword`) |
| 3+ digits, or 3+ spoken digit words (PINs, codes, phone numbers) | **Local Ollama only** (`...:digits` / `...:spoken-digits`) |
| Follow-up turns that contain tool calls, tool results or images (device context) | **Local Ollama only** (`...:tool-or-device-context`) |
| Learning / rollback models (`jarvis-candidate`, `jarvis:before-learning`, names containing candidate/before-learning/backup/rollback) | **Local Ollama only** |
| Short general question that local Ollama starts answering within 45 s | Local Ollama `jarvis:latest` |
| General question whose conversation turns exceed 2,500 chars | FreeLLMAPI first, local fallback |
| General question where local Ollama gives no first token within 45 s | FreeLLMAPI, then local fallback (300 s) if FreeLLMAPI fails |
| FreeLLMAPI offline, rate-limited or erroring | Local Ollama `jarvis:latest` |

Notes:

- Home Assistant attaches ~118 Assist tool schemas and a ~3,000-character system prompt
  (tool instructions and exposed-entity context). For Jarvis requests these are **not counted**
  toward the 2,500-character "complex" threshold; only the conversation turns count. Otherwise
  every short question would look "complex".
- Before a Jarvis request goes to FreeLLMAPI, the router **removes the Assist tools** and
  **replaces the Home Assistant system prompt** with a short generic Jarvis prompt. The cloud
  only sees the general-knowledge conversation turns, and overflow answers are plain text.
- Other clients (Hindsight, model `qwen2.5:3b`) keep the original router behaviour.
- The nightly self-learning job (`jarvis-selfcorrect`) still talks **directly** to
  `127.0.0.1:11434` and builds models with `docker exec ollama`, so it stays 100% local.

### Seeing what happened

```bash
curl -s http://127.0.0.1:8892/health
curl -s http://127.0.0.1:8892/stats     # recent decisions: served_by, reason, seconds
```

Responses also carry `X-LLM-Route` (`local-ollama` or `freellmapi`) and `X-LLM-Reason`.

## 3. Router settings (in `~/ai-brain/.env`)

See [`ai-brain/llm-router.env.example`](../ai-brain/llm-router.env.example). Key values:

| Variable | Value | Meaning |
|---|---|---|
| `LOCAL_TIMEOUT_SEC` | 45 | Local first-token budget before overflow |
| `COMPLEX_CHAR_THRESHOLD` | 2500 | Conversation size that goes to FreeLLMAPI first |
| `FALLBACK_TIMEOUT_SEC` | 300 | Local budget when used as fallback / local-only |
| `LOCAL_ONLY_MODELS` | `jarvis-candidate,jarvis-candidate:latest,jarvis:before-learning` | Never leave the box. `jarvis`/`jarvis:latest` were removed so general questions can overflow; the Jarvis privacy guard above decides instead |
| `JARVIS_MODEL_PREFIXES` | `jarvis` | Models that get the Jarvis privacy guard |
| `JARVIS_EXCLUDE_TOOLS_FROM_COMPLEXITY` | true | Ignore HA tools + system prompt for complexity |
| `JARVIS_STRIP_TOOLS_ON_OVERFLOW` | true | Never send HA tool schemas to the cloud |

## 4. Rollback

Point Home Assistant's Ollama integration back to direct Ollama:

```bash
docker stop homeassistant
# edit .storage/core.config_entries: ollama entry "url" -> http://127.0.0.1:11434
docker start homeassistant
```

Or keep the router in the path but make Jarvis strictly local again by setting
`LOCAL_ONLY_MODELS=jarvis,jarvis:latest` in `~/ai-brain/.env` and running
`docker compose up -d --no-deps llm-router` in `~/ai-brain`.

## 5. Privacy note

Overflow answers come from third-party free providers, and some anonymous providers may log
prompts. Only general-knowledge conversation turns are eligible, with tools and the HA system
prompt removed. Device control, Away Mode, voice lock / guest PIN and private questions stay on
the Beelink.
