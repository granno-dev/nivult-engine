#!/usr/bin/env bash
# Esegue un comando sotto un tetto di risorse (cgroup v2 via systemd-run).
# Se supera la memoria, il kernel uccide LUI e non la macchina.
# Uso: sotto-limite.sh <memoria> <cpu-quota> <comando...>
set -euo pipefail
MEM="${1:?memoria}"; CPU="${2:?cpu}"; shift 2
exec systemd-run --scope --quiet -p "MemoryMax=${MEM}" -p "CPUQuota=${CPU}" --unit "limite-$$-$(date +%s)" "$@"
