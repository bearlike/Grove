#!/usr/bin/env bash
# Grove installer for Linux + macOS.
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/bearlike/Grove/current/tools/install.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/bearlike/Grove/current/tools/install.sh | bash -s -- --git=<spec>
#
# What it does:
#   1. Installs `uv` if it's not already on PATH (via Astral's official script).
#   2. Installs Grove as a uv tool: the published release, which carries the
#      prebuilt web dashboard.
#   3. Verifies the install and names the next command, `grove setup`.
#
# Grove's distribution name is `grove-factory`: the name `grove` on PyPI
# belongs to an unrelated log-collection framework, so a bare
# `uv tool install grove` installs the wrong product.
#
# Env knobs: GROVE_REF (a branch or tag to install from git instead of the
#            release; a git install has no prebuilt dashboard),
#            GROVE_REPO (owner/name, with GROVE_REF)

set -euo pipefail

REPO="${GROVE_REPO:-bearlike/Grove}"
REF="${GROVE_REF:-}"

SOURCE="grove-factory"
if [ -n "${REF}" ]; then
  SOURCE="grove-factory @ git+https://github.com/${REPO}@${REF}"
fi

for arg in "${@:-}"; do
  case "$arg" in
    --git=*)   SOURCE="${arg#--git=}" ;;
    "" )       ;;
    *)
      echo "unknown flag: $arg" >&2
      echo "usage: install.sh [--git=<spec>]   (env: GROVE_REF, GROVE_REPO)" >&2
      exit 2
      ;;
  esac
done

if ! command -v uv >/dev/null 2>&1; then
  echo "uv not found — installing via Astral's installer..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  # uv places its binary under ~/.local/bin (or similar); make it visible now.
  export PATH="${HOME}/.local/bin:${HOME}/.cargo/bin:${PATH}"
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "uv installer ran but the binary is not on PATH." >&2
  echo "Open a new shell or add ~/.local/bin to PATH and re-run." >&2
  exit 1
fi

echo "installing grove from: ${SOURCE}"
uv tool install --force "${SOURCE}"

echo
if ! grove version; then
  echo "install verification failed: 'grove version' did not run." >&2
  echo "If 'grove' is not found, add ~/.local/bin to PATH and re-run this script." >&2
  exit 1
fi

echo
# A release from before `grove setup` existed still installs; point it at the TUI.
if grove setup --help >/dev/null 2>&1; then
  echo "next:  $(command -v grove) setup     # agents, background services, skills, your shell"
else
  echo "next:  cd <your git repo> && grove"
fi
