# Local LLM Delegation System — Implementation Plan

**Spec**: `docs/superpowers/specs/2026-04-13-local-llm-delegation-design.md`
**Date**: 2026-04-13
**Scope**: ~200 LOC (local-worker.sh + /localscv skill)

---

## Prerequisites

- [x] Ollama v0.20.2 installed
- [x] jq 1.7.1 installed
- [x] tmux available
- [ ] `gemma4:31b-it-q8_0` pulled (34GB) — in progress
- [ ] `qwen3.5:27b-q8_0` pulled (30GB) — in progress

## Phase 1: `local-worker.sh` (~80 LOC)

**Location**: `/Users/lukelee/projects/localLLM/local-worker.sh`

**Input**: Absolute path to model subdirectory (e.g., `/tmp/claude-local/task-001/gemma4`)

**Steps**:
1. Parse `./config.txt` for model, temperature, max_tokens, num_ctx
2. Read `../prompt.md` + optional `../context.md`
3. Write `RUNNING` to `./status.txt` atomically (write .tmp, mv)
4. Build JSON body via `jq -n` (safe escaping)
5. `curl -sN` to Ollama `/api/generate` with streaming
6. Parse NDJSON stream: extract `.response`, detect `.done==true`, check `.error`
7. Tee tokens to stdout (tmux visibility) + `./output.md`
8. On success: write `DONE` to status. On error: write `FAILED: <reason>`

**Verification**: Create test IPC directory, run worker against a small model, confirm output.md + status.txt.

## Phase 2: `/localscv` Skill (~120 LOC)

**Location**: TBD by Skill-Creator (likely `~/.claude/commands/` or similar)
**Created via**: `skill-creator:skill-creator` skill (per user instruction + memory)

**Behavior** (from spec §6.2, renamed `/local` → `/localscv`):
1. Parse args: `--gemma`, `--qwen`, or default (competitive fan-out)
2. Create `/tmp/claude-local/task-{timestamp}/` + model subdirs
3. Compose `prompt.md` from user task + relevant code context
4. Write `config.txt` per model subdir
5. Spawn tmux pane(s) via `tmux split-window -h` with absolute paths
6. Poll `status.txt` every 3s until DONE/FAILED
7. Read `output.md`, review, present result
8. Error handling: Ollama down, model missing, timeout (>120s)

**Key changes from spec**:
- Skill name: `/localscv` (not `/local`)
- Worker script path: absolute path to `local-worker.sh`

## Phase 3: End-to-End Test

**Depends on**: Phases 1+2 + models pulled

Test matrix:
1. Specialist mode: `/localscv --gemma "explain what jq does"`
2. Specialist mode: `/localscv --qwen "write a fibonacci function in Python"`
3. Competitive mode: `/localscv "write a retry decorator"`
4. Error: Ollama stopped → expect FAILED message
5. Error: Wrong model name → expect helpful error

## Wave Grouping

| Wave | Tasks | Parallel? |
|------|-------|-----------|
| 1 | local-worker.sh + model pulls (background) | Yes |
| 2 | /localscv skill via Skill-Creator | No (depends on Wave 1) |
| 3 | E2E testing | No (depends on Wave 1+2 + models) |

## Spec Deviations

| Spec says | Plan says | Why |
|-----------|-----------|-----|
| `/local` skill | `/localscv` skill | User renamed (SCV from StarCraft) |
| Q8 models ~53GB total | 64GB actual (34+30) | Registry sizes differ from estimates |
| ~31GB headroom | ~20GB headroom | Still sufficient for 2-4K token tasks |
| Skill at `localLLM/skills/local/SKILL.md` | Via Skill-Creator | User wants skill-creator workflow |
