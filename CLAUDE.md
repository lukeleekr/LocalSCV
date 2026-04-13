# localLLM — Local LLM Orchestration

## Project Overview
Claude Code orchestrates local LLM workers (Gemma 4 31B, Qwen 3.5 27B) via file-based IPC and tmux panes. Opus reviews; local models do grunt work.

## References
- [Design spec](docs/superpowers/specs/2026-04-13-local-llm-delegation-design.md)
- [Implementation plan](docs/superpowers/plans/2026-04-13-local-llm-implementation-plan.md)
- Prior design: `~/.claude/projects/-Users-lukelee-projects-orchestrate/memory/`

## Serving: Ollama (current), vllm-mlx (upgrade path)
- **Current**: Ollama 0.20+ — simple, stable, both models concurrent
- **Upgrade path**: vllm-mlx (EuroMLSys '26 paper, MCP native, 21-87% faster than llama.cpp). Would require ~30-50 LOC refactor in local-worker.sh (different API schema, streaming format)
- vllm-metal dropped: "community maintained," no benchmarks, text-only

## Models
- **Gemma 4 31B** Q8_0 — general reasoning
- **Qwen 3.5 27B** Q8_0 — coding / all-around
- **DeepSeek V3.2 Reasoner** (API fallback) — reasoning too large for local
- Both local models loaded concurrently (~65GB), ~20GB headroom on 96GB

## Architecture (Implemented)
Standalone file IPC + tmux panes. **Separate from Rocky — zero modifications to swarm-transport.sh.**
- Skill: `/localscv` — `--gemma`, `--qwen`, or default fan-out (competitive)
- Worker: `local-worker.sh` reads IPC files, calls Ollama streaming API, writes output
- IPC: `/tmp/claude-local/task-{ts}/{model}/{config.txt, output.md, status.txt}`

## Open Questions
1. Opus vs Sonnet as daily orchestrator (rate limits vs quality)
2. "When to delegate" heuristic — which tasks benefit from local vs staying on Opus

## Operational Notes
- Pull models: `ollama pull gemma4:31b-it-q8_0` / `ollama pull qwen3.5:27b-q8_0`
- Check loaded: `ollama ps` | Unload: `ollama stop <model>`
- Qwen 3.5 is a reasoning model — outputs CoT in `.thinking` field, not `.response`. Worker handles both.
- Default num_ctx: 8192 (worker tasks use ~10-500 tokens; 32K was wasteful)
- Floor: ~30s for normal prompt on Gemma 4 Q8 (inference dominates, worker overhead negligible)
