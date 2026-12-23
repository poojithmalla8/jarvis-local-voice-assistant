# Live Read-Only Internet Tools for Jarvis

Jarvis (`ai-brain-llm-router`) now gives **both** the local Ollama model (`jarvis:latest`) and FreeLLMAPI overflow models strictly read-only, privacy-gated live internet tools for general companion requests—without hardcoded per-query answers.

## Tools Exposed (`ai-brain/llm-router/live_tools.py`)

1. **`weather_forecast(location, days=5)`** — Open-Meteo geocoding (state/country disambiguation) + 1–16 day forecast (free, zero API keys, 3s timeout, 10-minute in-memory TTL cache).
2. **`web_search(query, category="general", time_range="")`** — Local self-hosted SearXNG bound strictly to `127.0.0.1:8894` (free, zero API keys, 4s timeout, 3-minute TTL cache).
3. **`web_fetch(url)`** — Read-only HTTP `GET` with SSRF guard, HTML-to-text extraction capped at 4,500 chars / 256 KB, 4s timeout, max 3 redirects, 5-minute TTL cache.

## Privacy & Security Controls

- **Strictly HTTP `GET` only:** no request bodies, no cookies, no `Referer`, `Origin`, `X-Forwarded-For`, `X-Real-IP`, or `Authorization` headers; `Accept-Encoding: identity` (prevents gzip-bomb expansion).
- **Outbound privacy scrubber (`check_outbound_privacy`):** fails closed before any outbound request if text/URL contains IPv4/IPv6 addresses, MAC addresses, `*.ts.net` domains, local hostnames, Home Assistant entity IDs, JWTs/API keys/tokens, email addresses, phone numbers, street addresses, or long base64/hex exfiltration payloads. Allows general city names and 5-digit US zip codes.
- **SSRF & redirect guard (`validate_public_url`):** allows only `http`/`https`, blocks userinfo (`@`), blocks literal/obfuscated IPs (decimal/hex/octal), resolves DNS and rejects private, loopback, link-local, multicast, reserved, unspecified, CGNAT/Tailscale (`100.64.0.0/10`), metadata (`169.254.0.0/16`), and IPv6-mapped IPv4 targets on both initial URL and every redirect.
- **Prompt-injection isolation:** tool outputs are wrapped as untrusted external data, and the server-side tool loop executes **only** `weather_forecast`, `web_search`, and `web_fetch`. Home Assistant smart-home tools are never exposed or executable in this loop and never sent to FreeLLMAPI.
- **Cloud history sanitization (`sanitize_messages_for_cloud`):** strips prior Home Assistant tool calls, tool results, and smart-home turns before sending a general question to FreeLLMAPI, eliminating conversation history pinning without leaking home context.
- **Loopback-only binding:** SearXNG (`127.0.0.1:8894`) and `ai-brain-llm-router` (`127.0.0.1:8892`) are never bound to `0.0.0.0`, LAN, or Tailscale Funnel.

## Known Limitations & Residual Risks

- Direct outbound TCP connections still expose the home router's **public** IP to destination servers (hiding the public IP requires an egress VPN/Tor proxy, which adds latency).
- Standard DNS resolution before `httpx` connect has a theoretical TOCTOU DNS-rebinding window unless pinned at the transport layer.
- Live retail store pickup inventory (Target/Best Buy/Walmart/Amazon) and live highway traffic ETAs typically require authenticated APIs or JS-rendered apps; Jarvis is instructed to report honestly when live inventory or ETA cannot be verified rather than guessing.
