# LocalSCV

Local LLM delegation system for Claude Code. Opus orchestrates, local models (Gemma 4 31B, Qwen 3.5 27B) do the grunt work via file-based IPC and tmux panes.

## How It Works

```
Claude Code (Opus)
  │
  │  /localscv "write tests for parse_config"
  │
  ├── tmux pane 1: local-worker.sh → Ollama (Gemma 4 31B Q8)
  └── tmux pane 2: local-worker.sh → Ollama (Qwen 3.5 27B Q8)
      │
      └── Opus reads outputs → reviews → accepts / combines
```

Worker tasks receive focused prompts (500-2000 tokens) instead of Claude Code's ~30-50K system prompt, eliminating the prefill bottleneck on local hardware.

## Modes

- **Specialist**: `/localscv --gemma "task"` or `/localscv --qwen "task"` — single model
- **Competitive**: `/localscv "task"` — fan-out to both models, Opus picks the best

## Requirements

- macOS with Apple Silicon (tested on M3 Ultra 96GB)
- [Ollama](https://ollama.com) 0.20+
- tmux
- jq

## Setup

```bash
ollama pull gemma4:31b-it-q8_0
ollama pull qwen3.5:27b-q8_0
```

## License

MIT
