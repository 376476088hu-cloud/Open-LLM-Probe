# Open-LLM-Probe

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-brightgreen.svg)](#quick-start)
[![Schedule](https://img.shields.io/badge/schedule-every%206%20hours-orange.svg)](.github/workflows/auto-run.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-lightgrey.svg)](#license)

**Open-LLM-Probe** is an open-source global Large Language Model (LLM) API latency and reachability benchmarking tool. It periodically probes major LLM API gateways worldwide, breaks down network latency into **DNS**, **TCP**, **TLS**, **TTFB**, and **Total** response time, and appends structured measurements to a versioned `latency_records.csv` dataset via GitHub Actions.

## Features

- **Zero External Dependencies**: Built entirely on the Python 3 standard library (`socket`, `ssl`, `http.client`, `csv`, `logging`, `argparse`), requiring no `pip install` locally or in CI.
- **Decomposed Latency Metrics**: Separately measures DNS resolution, TCP connection setup, TLS handshake, HTTP Time-to-First-Byte (TTFB), and total end-to-end latency in milliseconds.
- **Zero-Key Default Mode + Optional Authenticated Mode**: Works immediately without API keys by probing API gateway endpoints and verifying live HTTP responses. When provider API keys are supplied via environment variables or GitHub Secrets, requests automatically switch to authenticated mode.
- **Automated 6-Hour Collection**: Includes a ready-to-use GitHub Actions workflow (`.github/workflows/auto-run.yml`) that runs every 6 hours (`0 */6 * * *`), logs results, and commits new rows to `latency_records.csv`.
- **Append-Only Analytical Schema**: Produces clean, UTF-8 CSV records ready for pandas, DuckDB, Grafana, or Jupyter analysis.

## Monitored Providers

| Provider | Endpoint | Optional API Key Env Var |
| :--- | :--- | :--- |
| **OpenAI** | `https://api.openai.com/v1/models` | `OPENAI_API_KEY` |
| **Anthropic** | `https://api.anthropic.com/v1/models` | `ANTHROPIC_API_KEY` |
| **Google Gemini** | `https://generativelanguage.googleapis.com/v1beta/models` | `GEMINI_API_KEY` |
| **DeepSeek** | `https://api.deepseek.com/models` | `DEEPSEEK_API_KEY` |
| **Mistral AI** | `https://api.mistral.ai/v1/models` | `MISTRAL_API_KEY` |
| **Groq** | `https://api.groq.com/openai/v1/models` | `GROQ_API_KEY` |
| **OpenRouter** | `https://openrouter.ai/api/v1/models` | `OPENROUTER_API_KEY` |
| **xAI** | `https://api.x.ai/v1/models` | `XAI_API_KEY` |
| **Alibaba Qwen** | `https://dashscope.aliyuncs.com/compatible-mode/v1/models` | `DASHSCOPE_API_KEY` |

> **Note on Unauthenticated Probing**: Without an API key, most LLM gateways return HTTP `401` or `403` (while public catalog endpoints such as OpenRouter return `200`). Receiving an expected auth-layer response confirms that DNS, TLS, edge routing, and the API gateway itself are reachable; these records are marked `auth_mode=unauthenticated` and `status=ok`.

## Project Structure

```text
Open-LLM-Probe/
├── .github/
│   └── workflows/
│       └── auto-run.yml      # GitHub Actions scheduled workflow (every 6 hours)
├── probe.py                  # Standalone Python latency probe script
├── latency_records.csv       # Generated on first run; appended on subsequent runs
└── README.md                 # Project documentation
```

## Quick Start

### Prerequisites

- Python **3.10+** (standard library only, no third-party packages required)

### Run Locally

```bash
# Probe all configured providers once and append to ./latency_records.csv
python probe.py

# Run 3 iterations per provider with a 15-second socket timeout
python probe.py --runs 3 --timeout 15

# Probe specific providers only
python probe.py --providers OpenAI DeepSeek OpenRouter

# Write results to a custom CSV path and tag the probe origin
python probe.py --output custom_records.csv --source home-fiber-tokyo
```

### CLI Options

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--output` | `<script_dir>/latency_records.csv` | Destination CSV file path (created if missing, appended otherwise). |
| `--timeout` | `10.0` | Socket timeout in seconds per connection/read phase. |
| `--runs` | `1` | Number of sequential probe cycles to execute. |
| `--providers` | *(all)* | Space-separated list of provider names to include (case-insensitive substring match). |
| `--source` | `PROBE_SOURCE` env / auto | Label recorded in the `probe_source` column (`github-actions` in CI, `local` otherwise). |
| `--log-level` | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

## Output Schema (`latency_records.csv`)

Each probe appends one row per provider per iteration with the following columns:

| Column | Type | Description |
| :--- | :--- | :--- |
| `timestamp_utc` | ISO-8601 string | UTC timestamp when the probe started (e.g., `2026-12-03T12:00:00Z`). |
| `probe_source` | string | Origin tag of the runner (`github-actions-ubuntu`, `local`, or custom `--source`). |
| `provider` | string | LLM provider display name. |
| `endpoint` | URL | Full HTTPS endpoint URL probed. |
| `auth_mode` | string | `authenticated` if the provider API key env var was set; otherwise `unauthenticated`. |
| `status` | string | Probe outcome: `ok`, `auth_error`, `rate_limited`, `server_error`, `http_error`, `timeout`, or `error`. |
| `http_status` | integer / empty | HTTP status code returned by the API gateway (empty on network failure). |
| `resolved_ip` | string / empty | IPv4/IPv6 address connected to during the probe. |
| `dns_ms` | float / empty | DNS resolution time in milliseconds. |
| `tcp_ms` | float / empty | TCP handshake time in milliseconds. |
| `tls_ms` | float / empty | TLS handshake time in milliseconds. |
| `ttfb_ms` | float / empty | Time from sending the HTTP request to receiving response headers (ms). |
| `total_ms` | float / empty | Total end-to-end time from DNS lookup start to response headers received (ms). |
| `error` | string | Empty on reachable HTTP responses; concise error reason on failures or timeouts. |

## GitHub Actions Automation

`.github/workflows/auto-run.yml` automates data collection on GitHub-hosted runners:

1. **Schedule**: Triggers automatically every 6 hours via `cron: '0 */6 * * *'` (`00:00`, `06:00`, `12:00`, `18:00` UTC).
2. **Manual Trigger**: Supports on-demand runs via **Actions -> Scheduled LLM Latency Probe -> Run workflow** (`workflow_dispatch`).
3. **Auto-Commit**: Appends new measurements to `latency_records.csv`, rebases onto the target branch, and pushes the updated CSV using `GITHUB_TOKEN` (`permissions: contents: write`).
4. **Optional Secrets**: To enable authenticated probing in CI, add any of the API key environment variables listed in [Monitored Providers](#monitored-providers) under **Settings -> Secrets and variables -> Actions**. Unconfigured secrets are skipped automatically.

## Contributing

Contributions are welcome! To add a new LLM provider, add a `ProviderTarget` entry to `PROVIDERS` in `probe.py` and document the endpoint in this `README.md`.

## License

Released under the [MIT License](https://opensource.org/licenses/MIT).
