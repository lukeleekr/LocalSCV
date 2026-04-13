# localLLM — Local LLM Orchestration

## What
Claude Code stays as sole harness. Opus orchestrates/reviews. Local models do grunt work via file-based IPC.

## Architecture
```
Tier 1: Opus/Sonnet (orchestrator + reviewer)
Tier 2: Local LLM workers via vllm-mlx (OpenAI-compatible endpoint)
  IPC: /tmp/claude-swarm/task-NNN/{prompt,context,output,status,review}.md
Tier 3: (deferred) Own CLI, ~2K LOC learning exercise
```

## Serving: vllm-mlx (NOT vllm-metal)
- vllm-metal dropped: "community maintained," no benchmarks, text-only
- vllm-mlx: EuroMLSys '26 paper, MCP native, multimodal, 21-87% faster than llama.cpp
- Fallback: Ollama 0.19+ (MLX backend) for quick single-user dev

## Models

### Local (96GB budget, via vllm-mlx)
| Model | Params | Mem Q4 | Role |
|---|---|---|---|
| Gemma 4 31B | 31B dense | ~18GB | General reasoning |
| Qwopus 27B | 27B dense | ~16GB | Agent/coding (Claude-distilled) |
| Qwen 3.5 35B | 35B dense | ~20GB | All-around workhorse |
- 2-3 models concurrent at Q4 (~54GB total), leaves ~40GB for context + OS

### Cloud API (cheap fallback)
| Model | Provider | Cost | Role |
|---|---|---|---|
| DeepSeek V3.2 Reasoner | DeepSeek API | ~$0.14/M input | Reasoning tasks too large for local |

## Rocky Integration
Extend `swarm-transport.sh` with `local-llm` agent type (~100-200 LOC).

## Sprint Plan
- Day 1: Install vllm-mlx, serve model, write `local-worker.sh`, manual spike
- Day 2: Add `local-llm` agent type to Rocky
- Day 3: Concurrent tasks, error handling, real BAU test

## Open Questions
1. Opus vs Sonnet as daily orchestrator (rate limits)
2. "When to delegate" skill — how Opus decides local vs cloud
3. Prompt templates per model (Qwen vs Gemma quirks)
4. Concurrent worker budget — 2-3 small or 1 large?
5. MCP-native routing vs file-based IPC (vllm-mlx supports MCP)
6. Model-to-task assignment strategy

## Prior Work
- Design originated in `~/projects/orchestrate/` (Apr 9, 2026)
- Hermes Agent extensively evaluated then dropped (zero-migration-cost CC path)
- Full reference: `~/.claude/projects/-Users-lukelee-projects-orchestrate/memory/`
