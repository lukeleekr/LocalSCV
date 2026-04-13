#!/usr/bin/env bash
# local-worker.sh — Read IPC files, call Ollama streaming API, write output.
# Usage: bash local-worker.sh /absolute/path/to/model-subdir
# Reads: ./config.txt, ../prompt.md, ../context.md (optional)
# Writes: ./status.txt, ./output.md (streamed)
set -euo pipefail

MODEL_DIR="${1:?Usage: local-worker.sh <model-subdir>}"

if [[ ! -d "$MODEL_DIR" ]]; then
  echo "ERROR: directory not found: $MODEL_DIR" >&2
  exit 1
fi
cd "$MODEL_DIR"

if [[ ! -f config.txt ]]; then
  echo "ERROR: config.txt not found in $MODEL_DIR" >&2
  exit 1
fi

# --- Atomic status writer ---
write_status() {
  printf '%s' "$1" > .status.tmp && mv .status.tmp status.txt
}

# --- Read config (key=value) ---
MODEL=$(grep '^model=' config.txt | cut -d= -f2-)
TEMP=$(grep '^temperature=' config.txt | cut -d= -f2- || echo "0.3")
MAX_TOKENS=$(grep '^max_tokens=' config.txt | cut -d= -f2- || echo "4096")
NUM_CTX=$(grep '^num_ctx=' config.txt | cut -d= -f2- || echo "32768")

: "${MODEL:?config.txt missing model= field}"
TEMP="${TEMP:-0.3}"
MAX_TOKENS="${MAX_TOKENS:-4096}"
NUM_CTX="${NUM_CTX:-32768}"

# --- Read prompt ---
if [[ ! -f ../prompt.md ]]; then
  write_status "FAILED: prompt.md not found"
  exit 1
fi
PROMPT=$(cat ../prompt.md)

if [[ -f ../context.md ]]; then
  PROMPT="${PROMPT}

---
# Context

$(cat ../context.md)"
fi

# --- Start ---
write_status "RUNNING"
: > output.md

# --- Build JSON via jq ---
BODY=$(jq -n \
  --arg model "$MODEL" \
  --arg prompt "$PROMPT" \
  --argjson temp "$TEMP" \
  --argjson max_tokens "$MAX_TOKENS" \
  --argjson num_ctx "$NUM_CTX" \
  '{model: $model, prompt: $prompt, stream: true,
    options: {temperature: $temp, num_predict: $max_tokens, num_ctx: $num_ctx}}')

echo ">>> local-worker: model=$MODEL temp=$TEMP max_tokens=$MAX_TOKENS"
echo ">>> Calling Ollama..."
echo ""

# --- Stream + parse NDJSON ---
# Disable pipefail for curl|while — we check PIPESTATUS manually after.
set +o pipefail

curl -sN http://localhost:11434/api/generate -d "$BODY" 2>/dev/null | \
while IFS= read -r line || [[ -n "$line" ]]; do
  err=$(printf '%s' "$line" | jq -r '.error // empty' 2>/dev/null)
  if [[ -n "$err" ]]; then
    printf '\n>>> ERROR from Ollama: %s\n' "$err" >&2
    printf '%s' "FAILED: $err" > .status.tmp && mv .status.tmp status.txt
    exit 1
  fi

  # Handle both .response and .thinking (Qwen 3.5 reasoning models)
  token=$(printf '%s' "$line" | jq -r '.response // empty' 2>/dev/null)
  thinking=$(printf '%s' "$line" | jq -r '.thinking // empty' 2>/dev/null)

  # Prefer response, fall back to thinking tokens
  if [[ -n "$token" ]]; then
    printf '%s' "$token" | tee -a output.md
  elif [[ -n "$thinking" ]]; then
    printf '%s' "$thinking" | tee -a output.md
  fi

  done_flag=$(printf '%s' "$line" | jq -r '.done // false' 2>/dev/null)
  [[ "$done_flag" == "true" ]] && break
done

CURL_EXIT=${PIPESTATUS[0]}
set -o pipefail

echo ""

# --- Determine final status ---
CURRENT=$(cat status.txt 2>/dev/null || echo "")

if [[ "$CURRENT" == FAILED* ]]; then
  echo ">>> $CURRENT" >&2
  exit 1
fi

if [[ $CURL_EXIT -ne 0 && "$CURRENT" == "RUNNING" ]]; then
  write_status "FAILED: connection refused (is Ollama running?)"
  echo ">>> FAILED: connection refused" >&2
  exit 1
fi

write_status "DONE"
echo ">>> DONE. Output written to output.md"
