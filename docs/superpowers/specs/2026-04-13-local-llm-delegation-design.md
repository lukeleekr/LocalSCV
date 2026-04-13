# Local LLM Delegation System — Design Spec

**Date**: 2026-04-13
**Author**: Rocky (Claude Opus 4.6) + Luke
**Status**: Draft

---

## 1. Problem

Claude Code sends ~30K-50K tokens of system prompt with every turn. At local model prefill speeds (~300 tok/s on M3 Ultra), this means 1-3 minutes before the model starts generating — even for trivial tasks. Direct `ollama run` responds in 2-3 seconds because it sends ~20 tokens.

Running local models as Claude Code replacements (via `cgemma`/`cqwen` aliases) is impractical. But running them as **workers** that receive focused prompts (500-2000 tokens) from an Opus orchestrator eliminates the prefill problem entirely.

## 2. Solution

A standalone delegation system where Opus (or any Claude Code orchestrator) dispatches focused tasks to local LLMs via file-based IPC and tmux panes. The user explicitly invokes delegation through a `/local` skill — no auto-delegation.

**This system is completely separate from Rocky.** Rocky handles Claude+Codex swarm orchestration and is not modified.

## 3. Architecture

```
Claude Code (Opus / Sonnet / any orchestrator)
  │
  │  User invokes: /local "write tests for parse_config"
  │                /local --qwen "summarize this module"
  │                /local "explain this function"  (fan-out to both models)
  │
  ├── tmux pane 1: local-worker.sh → Ollama (Gemma 4 31B)
  │     reads: /tmp/claude-local/task-{ts}/gemma4/prompt.md
  │     writes: /tmp/claude-local/task-{ts}/gemma4/output.md
  │
  ├── tmux pane 2: local-worker.sh → Ollama (Qwen 3.5 27B)
  │     reads: /tmp/claude-local/task-{ts}/qwen3.5/prompt.md
  │     writes: /tmp/claude-local/task-{ts}/qwen3.5/output.md
  │
  └── Opus reads outputs → reviews → accepts / combines / re-delegates
```

**Orchestrator-agnostic**: Works regardless of whether the orchestrator is Opus, Sonnet, or a future model (e.g., DeepSeek V4). The skill and worker script don't depend on Opus-specific behavior.

## 4. Model Lineup

| Model | Architecture | Quantization | Size (Q8) | Context | Role |
|-------|-------------|-------------|-----------|---------|------|
| Gemma 4 31B | Dense (31B active) | Q8_0 | ~33GB | 32K | General reasoning |
| Qwen 3.5 27B | Dense (27B active) | Q8_0 | ~20GB | 32K | Coding / all-around |

### Memory Budget (M3 Ultra 96GB)

| Component | Memory |
|-----------|--------|
| Gemma 4 31B Q8_0 | ~33GB |
| Qwen 3.5 27B Q8_0 | ~20GB |
| macOS + Claude Code | ~12GB |
| **Total base** | **~65GB** |
| **Headroom** | **~31GB** |

31GB headroom is comfortable for concurrent inference at 32K context ceiling. Worker tasks use ~2-4K actual tokens (KV cache ~0.5GB per model), so real headroom is even larger.

### Quantization Rationale

- **Q8_0 chosen over Q5_K_M**: With 31GB headroom, there's no memory pressure forcing lower quantization. Q8 is near-lossless (KL divergence 0.10-0.16). Since these models are already weaker than Opus, maximizing their output quality reduces Opus's review burden.
- **Q8_0 chosen over Q4_K_M**: Research shows a critical quality cliff between Q4 and Q5 — top-1 token agreement drops below 80% at Q4. Q8 stays above 99%.
- **32K context chosen over 64K/128K**: Worker tasks use 2-4K actual tokens. 32K is 8-16x more than needed. Halving from 64K to 32K reduces peak KV cache cost while leaving ample ceiling for rare large-context tasks.

### Quantization Source

Ollama's default tags only offer Q4_K_M and Q8_0. For Q8_0:
- Gemma 4: `ollama pull gemma4:31b-it-q8_0`
- Qwen 3.5 27B: `ollama pull qwen3.5:27b-q8_0` (or download Unsloth GGUF and import via Modelfile)

## 5. File IPC Protocol

### Directory Structure

Both modes use the same layout — prompt/context at root, model-specific I/O in subdirectories:

```
/tmp/claude-local/task-{timestamp}/
├── prompt.md              # Orchestrator → Worker(s): self-contained task description
├── context.md             # Orchestrator → Worker(s): optional code/file snippets
├── gemma4/                # Present in specialist --gemma or competitive mode
│   ├── config.txt         # model=gemma4:31b-it-q8_0, temperature, max_tokens, num_ctx
│   ├── output.md          # Worker → Orchestrator: generated result
│   └── status.txt         # RUNNING | DONE | FAILED: reason
└── qwen3.5/               # Present in specialist --qwen or competitive mode
    ├── config.txt         # model=qwen3.5:27b-q8_0
    ├── output.md          # Worker → Orchestrator: generated result
    └── status.txt         # RUNNING | DONE | FAILED: reason
```

- **Specialist mode**: Only one model subdirectory is created
- **Competitive mode**: Both model subdirectories are created
- **Worker script always reads from**: `<task-dir>/<model>/` — consistent path regardless of mode

### File Formats

**prompt.md** — Self-contained task. No system prompt. Example:
```markdown
# Task: Write unit tests for parse_config

## Function under test
def parse_config(path: str) -> Config:
    ...

## Requirements
- Test happy path with valid YAML
- Test missing required fields
- Test malformed input
- Use pytest, match existing test style
```

**context.md** — Optional. Raw code/file contents the worker needs as reference. Pasted verbatim by the orchestrator.

**config.txt** — Key=value pairs, one per line:
```
model=gemma4:31b-it-q8_0
temperature=0.3
max_tokens=4096
num_ctx=32768
```

**status.txt** — Single line:
- `RUNNING` — worker is processing
- `DONE` — output.md is complete
- `FAILED: <reason>` — error (e.g., `FAILED: connection refused`, `FAILED: model not loaded`)

**output.md** — Raw model output. No wrapper format. Whatever the model generates goes here verbatim.

## 6. Components

### 6.1 `local-worker.sh` (~50 LOC)

Location: `localLLM/local-worker.sh`

A bash script that runs inside a tmux pane. Single responsibility: read task files, call Ollama, write result.

**Input**: Model subdirectory path (e.g., `/tmp/claude-local/task-001/gemma4`). Always the model-specific directory, never the task root.

**Path contract**: The worker reads inputs from two locations:
- `./config.txt` — from its own model subdirectory (the input path)
- `../prompt.md` and `../context.md` — from the parent task directory (shared across models)

This is the single invariant: worker receives model subdir, shared files are one level up.

**Dependencies**: `jq` (for safe JSON construction and stream parsing), `curl`.

**Behavior**:
1. Read `./config.txt` → extract model, temperature, max_tokens, num_ctx
2. Read `../prompt.md` (and `../context.md` if present, append to prompt)
3. Write `RUNNING` to `./status.txt` (atomic: write to `.status.tmp`, then `mv`)
4. Build Ollama request body using `jq` (safe JSON escaping for prompts containing quotes, newlines, code)
5. Call Ollama `/api/generate` with **streaming enabled**
6. Parse streamed NDJSON: extract `.response` field from each chunk, detect `.done==true` terminal frame
7. Stream parsed tokens to both **stdout** (visible in tmux pane) and `./output.md` (file)
8. On success: write `DONE` to `./status.txt` (atomic `mv`)
9. On error: write `FAILED: <reason>` to `./status.txt` (covers: connection refused, model not found, JSON parse error, OOM)

**Streaming is critical.** Without it, the tmux pane sits blank for 30-60 seconds. With streaming, the user sees the local model generating tokens in real time.

**API call** (Ollama `/api/generate`, safe construction):
```bash
# Build JSON body safely with jq (handles quotes, newlines, code in prompts)
BODY=$(jq -n \
  --arg model "$MODEL" \
  --arg prompt "$PROMPT" \
  --argjson temp "$TEMP" \
  --argjson max_tokens "$MAX_TOKENS" \
  --argjson num_ctx "$NUM_CTX" \
  '{model: $model, prompt: $prompt, stream: true, options: {temperature: $temp, num_predict: $max_tokens, num_ctx: $num_ctx}}')

# Stream and parse NDJSON response
curl -sN http://localhost:11434/api/generate -d "$BODY" | while IFS= read -r line; do
  token=$(echo "$line" | jq -r '.response // empty')
  done_flag=$(echo "$line" | jq -r '.done // false')
  [ -n "$token" ] && printf '%s' "$token" | tee -a ./output.md
  [ "$done_flag" = "true" ] && break
done
```

**Error detection in stream**: If any chunk contains an `error` field (`jq -r '.error // empty'`), the worker writes `FAILED: <error message>` and exits.

### 6.2 `/local` Skill (~100 LOC)

Location: `localLLM/skills/local/SKILL.md`

A Claude Code skill that orchestrates the delegation cycle.

**Invocation**:
- `/local "write tests for parse_config"` — competitive (fan-out to both models)
- `/local --gemma "write tests for parse_config"` — specialist (Gemma only)
- `/local --qwen "summarize this module"` — specialist (Qwen only)

**Behavior**:

1. **Parse arguments**: Extract model flag (if any) and task description
2. **Create task directory**: `/tmp/claude-local/task-{timestamp}/`
3. **Compose prompt.md**: The orchestrator writes a focused, self-contained prompt:
   - Task description from user input
   - Relevant code context (the orchestrator reads files and pastes relevant snippets)
   - Clear success criteria
4. **Write config.txt**: Model name, temperature (default 0.3), max_tokens (default 4096), num_ctx (32768)
5. **Spawn tmux pane(s)**:
   - **Precondition**: Must be running inside an active tmux session. If `$TMUX` is unset, the skill reports an error and suggests `tmux` or using `ollama run` directly.
   - Specialist: one pane via `tmux split-window -h -c "<task-dir>" "bash <abs-path>/local-worker.sh <task-dir>/<model>"`
   - Competitive: two panes (one per model), same pattern
   - All paths are **absolute** — both the worker script path and the task directory. Pane working directory is set explicitly via `-c`.
6. **Poll for completion**: Check `status.txt` every 3 seconds until all workers report `DONE` or `FAILED`
7. **Read output(s)**: Read `output.md` from each worker
8. **Review gate**: The orchestrator evaluates the output:
   - Specialist: accept, reject with reason, or re-delegate
   - Competitive: compare both outputs, pick the best, or merge elements from each
9. **Present result**: Show the accepted output to the user in the main conversation
10. **Cleanup**: Task directory persists in `/tmp/` (auto-cleaned on reboot). No manual cleanup needed.

**Error handling**:
- If Ollama is not running: `FAILED: connection refused` → skill reports to user
- If model not loaded: `FAILED: model not found` → skill suggests `ollama pull <model>`
- If worker times out (>120s no output): skill reports timeout, suggests checking `ollama ps`

## 7. Dispatch Modes

### Specialist Mode

One model, one pane. Use when you know which model is better for the task, or for fast one-off delegation.

```
User: /local --gemma "convert this YAML config to TOML"

Opus: [writes prompt.md with the YAML content]
      [spawns tmux pane: local-worker.sh → Gemma 4]
      [polls status.txt]
      [reads output.md]
      [presents TOML result]
```

### Competitive Mode

Both models, two panes. Use when you want the best output regardless of which model produces it, or when learning model strengths.

```
User: /local "write a retry decorator with exponential backoff"

Opus: [writes shared prompt.md]
      [spawns 2 tmux panes: Gemma + Qwen]
      [polls both status.txt files]
      [reads both output.md files]
      [compares: "Gemma's version handles jitter better, Qwen's has cleaner type hints"]
      [presents merged result or picks the best]
```

### Multiple Independent Tasks

The user can invoke `/local` multiple times for different tasks. Each gets its own task directory and tmux pane(s). The orchestrator tracks all active tasks.

```
User: /local --gemma "write tests for parse_config"
User: /local --qwen "add docstrings to the api module"

Opus: [2 panes running in parallel]
      [collects results independently]
```

## 8. What the Orchestrator Does

The orchestrator (Opus, Sonnet, etc.) is responsible for:

1. **Prompt composition**: Reading relevant source files and composing a focused, self-contained prompt that gives the local model everything it needs without the 50K system prompt overhead
2. **Model selection**: In specialist mode, the user specifies. In competitive mode, both are used.
3. **Quality review**: Reading worker output and evaluating correctness, completeness, style consistency
4. **Result integration**: Applying accepted output to the codebase (writing files, editing code)
5. **Re-delegation**: If output is poor, composing a refined prompt and re-running

The orchestrator does NOT:
- Modify Rocky or any existing swarm infrastructure
- Auto-delegate without user invocation
- Send the full Claude Code system prompt to local models

## 9. Ollama Configuration

### Required Ollama Setup

```bash
# Flash Attention (already configured per prior session)
# Set in /opt/homebrew/opt/ollama/homebrew.mxcl.ollama.plist:
# OLLAMA_FLASH_ATTENTION=1

# Pull models
ollama pull gemma4:31b-it-q8_0
ollama pull qwen3.5:27b-q8_0

# Verify
ollama list
```

### Runtime Model Management

Both models can be loaded simultaneously (~53GB). Ollama manages model loading automatically — the first API call to a model triggers loading if not already resident.

To check loaded models: `ollama ps`
To unload a model: `ollama stop <model>`

### Context Window Override

The worker script passes `num_ctx=32768` per request via the API `options` field. This overrides any Modelfile default without requiring a custom Modelfile.

## 10. Non-Goals (Explicit Exclusions)

- **No Rocky integration**: This system does not touch Rocky's swarm-transport.sh, agents.yaml, or any Claude+Codex config
- **No auto-delegation**: Opus does not autonomously decide to delegate. The user invokes `/local` explicitly.
- **No MCP server**: Local models are called via Ollama's HTTP API from a bash script, not wrapped in an MCP server
- **No standalone Claude Code mode**: The `cgemma`/`cqwen` aliases remain as-is but are not part of this system. For quick ad-hoc Q&A, use `ollama run gemma4` directly.
- **No vllm-mlx (Day 1)**: Ollama is the serving layer. vllm-mlx is a future backend migration — the worker's request builder and stream parser would need adaptation (different API schema, streaming format, model naming). Not a trivial drop-in, but isolated to `local-worker.sh`.
- **No model-to-task routing heuristic**: The user picks the model (or uses competitive mode). No automated "Gemma for X, Qwen for Y" logic.
- **No conversation protocol**: Tasks are one-shot. If the output is bad, the orchestrator writes a new task with a refined prompt. No multi-turn question/answer exchange with workers.

## 11. File Inventory

| File | Location | ~LOC | Purpose |
|------|----------|------|---------|
| `local-worker.sh` | `localLLM/local-worker.sh` | ~80 | Read prompt, build JSON via jq, call Ollama (streaming + NDJSON parse), write output atomically |
| `/local` skill | `localLLM/skills/local/SKILL.md` | ~120 | Orchestrate: parse args → write files → spawn pane (abs paths) → poll → review → handle partial/failure |
| IPC | `/tmp/claude-local/task-*` | — | Ephemeral file exchange, auto-cleaned on reboot |

**Total new code: ~200 LOC.** Dependencies: Ollama (already installed), tmux (already in use), `jq` (for safe JSON construction/parsing — verify with `which jq`).

## 12. Upgrade Path

| Change | What to modify | Impact |
|--------|---------------|--------|
| Add a 3rd model | `config.txt` model field + competitive mode spawns 3 panes | ~5 LOC in skill |
| Switch to vllm-mlx | Adapt request builder + stream parser in `local-worker.sh` (different API schema, streaming format, model naming) | ~30-50 LOC refactor |
| Increase context | Change `num_ctx` in config.txt default | 0 LOC |
| Change quantization | `ollama pull` a different tag, update config.txt default | 0 LOC |
| Add auto-delegation | Add CLAUDE.md instruction + routing heuristic in skill | ~30 LOC in skill |
| Pipeline mode (model A → model B) | Chain two task directories in skill | ~20 LOC in skill |

## 13. Success Criteria

1. `/local --gemma "task"` spawns a visible tmux pane, streams output, and returns result to the orchestrator within 60 seconds for a typical worker task **with warm models** (already loaded in Ollama). Cold-start may add 10-30s per model for initial loading — the skill should detect and report this.
2. `/local "task"` (competitive) spawns two panes, both complete, orchestrator compares and presents best result. If one worker fails or times out, the orchestrator presents the successful result with a note about the failure.
3. Worker prompts are self-contained (<4K tokens). No Claude Code system prompt leaks into local model context.
4. Both models loaded simultaneously with >20GB headroom on 96GB M3 Ultra
5. Zero modifications to Rocky, Claude Code settings, or existing shell aliases
