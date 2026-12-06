#!/usr/bin/env bash
set -euo pipefail

primary_status="${1:-}"
cleanup_status="${2:-}"

for status in "$primary_status" "$cleanup_status"; do
  if [[ ! "$status" =~ ^(0|[1-9][0-9]*)$ ]] || (( 10#$status > 255 )); then
    exit 64
  fi
done

if (( 10#$primary_status != 0 )); then
  exit "$primary_status"
fi

exit "$cleanup_status"
