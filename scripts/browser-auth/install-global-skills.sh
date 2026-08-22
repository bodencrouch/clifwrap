#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SKILL_SRC="$ROOT/.agents/skills/clifwrap-browser-auth"
AGENT_SRC="$ROOT/.agents/agents/clifwrap-browser-auth.md"

link() {
  local dest="$1"
  mkdir -p "$(dirname "$dest")"
  ln -sfn "$2" "$dest"
  echo "OK $dest"
}

link "$HOME/.agents/skills/clifwrap-browser-auth" "$SKILL_SRC"
link "$HOME/.gemini/skills/clifwrap-browser-auth" "$SKILL_SRC"
link "$HOME/.codex/skills/clifwrap-browser-auth" "$SKILL_SRC"
link "$HOME/.claude/skills/clifwrap-browser-auth" "$SKILL_SRC"

link "$HOME/.claude/agents/clifwrap-browser-auth.md" "$AGENT_SRC"
mkdir -p "$HOME/.codex/agents" "$HOME/.gemini/agents" "$HOME/.agents/agents"
link "$HOME/.codex/agents/clifwrap-browser-auth.md" "$AGENT_SRC"
link "$HOME/.gemini/agents/clifwrap-browser-auth.md" "$AGENT_SRC"
link "$HOME/.agents/agents/clifwrap-browser-auth.md" "$AGENT_SRC"

# Editors/tools that keep their own dotfile config (not linked here) can point
# their skill/agent search paths at $HOME/.agents/{skills,agents} directly.
