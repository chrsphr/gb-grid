#!/usr/bin/env bash
# Pull Peterhead output and system prices from the prod gb-grid DB into analysis/data/.
# Read-only: every SQL file sets default_transaction_read_only = on.
# Access path matches the ops notes: ssh to the host, then psql inside the NixOS container.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
host="${GB_GRID_SSH_HOST:-deploy@192.168.1.2}"
out="$here/data"
mkdir -p "$out"

remote_psql='sudo nixos-container run gb-grid -- runuser -u gb_grid -- psql -qX -v ON_ERROR_STOP=1 -d gb_grid'

for name in peterhead_hh system_prices peterhead_bm_hh wind_constraint_hh; do
  tmp="$out/$name.csv.tmp"
  ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" "$remote_psql" < "$here/sql/$name.sql" > "$tmp"
  mv "$tmp" "$out/$name.csv"
  rows=$(( $(wc -l < "$out/$name.csv") - 1 ))
  echo "wrote $out/$name.csv ($rows rows)"
done
