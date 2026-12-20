#!/usr/bin/env bash
# Fill an empty production index from the development database on this machine: cards and their chunks, nothing else.
#
#   bash infra/host/seed.sh   # after the first deploy, with the development containers up
#
# It only ever writes into an empty index, so running it again changes nothing.
set -euo pipefail

from=${SEED_FROM:-anveshak-dev-postgres-1}
to=${SEED_TO:-anveshak-postgres-1}

have=$(docker exec "$to" psql -U postgres -d anveshak -Atc "SELECT count(*) FROM cards")
if [[ $have != 0 ]]; then
  echo "seed: production holds $have cards already; nothing is changed"
  exit 0
fi
# one transaction: a dump that breaks off leaves the index empty, so it can be run again
docker exec "$from" pg_dump -U postgres -d anveshak --data-only -t cards -t chunks |
  docker exec -i "$to" psql -U postgres -d anveshak -q -v ON_ERROR_STOP=1 --single-transaction > /dev/null
echo "seed: production holds $(docker exec "$to" psql -U postgres -d anveshak -Atc "SELECT count(*) FROM cards") cards"
