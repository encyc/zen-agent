#!/usr/bin/env bash
# The single desktop gate: CI runs this directly so local and CI checks stay aligned.
# Usage: bash scripts/check-desktop.sh [--with-e2e] [--with-rust]
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
DESKTOP_DIR="$ROOT/desktop"

with_e2e=0
with_rust=0
for arg in "$@"; do
  case "$arg" in
    --with-e2e) with_e2e=1 ;;
    --with-rust) with_rust=1 ;;
    *)
      echo "usage: $0 [--with-e2e] [--with-rust]" >&2
      exit 2
      ;;
  esac
done

echo "==> desktop style guards"
pnpm --dir "$DESKTOP_DIR" lint:tokens
pnpm --dir "$DESKTOP_DIR" lint:motion
pnpm --dir "$DESKTOP_DIR" lint:elevation
pnpm --dir "$DESKTOP_DIR" lint:radius
pnpm --dir "$DESKTOP_DIR" lint:mix
pnpm --dir "$DESKTOP_DIR" lint:refs
pnpm --dir "$DESKTOP_DIR" lint:scales

echo "==> desktop eslint"
pnpm --dir "$DESKTOP_DIR" lint

echo "==> desktop unit tests"
pnpm --dir "$DESKTOP_DIR" test

echo "==> desktop typecheck & build"
pnpm --dir "$DESKTOP_DIR" build

if [ "$with_e2e" -eq 1 ]; then
  echo "==> desktop e2e"
  pnpm --dir "$DESKTOP_DIR" e2e
fi

if [ "$with_rust" -eq 1 ]; then
  echo "==> desktop rust check & tests"
  cargo check --workspace --tests --manifest-path "$DESKTOP_DIR/src-tauri/Cargo.toml"
  cargo test --workspace --manifest-path "$DESKTOP_DIR/src-tauri/Cargo.toml"
fi
