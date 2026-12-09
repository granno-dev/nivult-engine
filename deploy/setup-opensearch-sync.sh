#!/usr/bin/env bash
#
# Credenziale del ruolo nivult_opensearch_sync (migrazione 0125) per
# nivult-opensearch-sync@.
#
# La migrazione crea il ruolo NOLOGIN e senza password: i segreti non
# stanno nei file versionati. Questo script:
#   1. assegna LOGIN + password al ruolo (database nivult_ats);
#   2. scrive /opt/nivult/opensearch-sync.env (root:root, 0600) con
#      API_LETTURA_DSN dedicato. Il drop-in
#      /etc/systemd/system/nivult-opensearch-sync@.service.d/10-ruolo-dedicato.conf
#      lo carica DOPO /opt/nivult/.env, quindi vince sul DSN condiviso
#      dell'API clienti.
#
# NON tocca /opt/nivult/.env. Password: OPENSEARCH_SYNC_PASSWORD
# dall'ambiente oppure generata (openssl rand -hex 24 = 48 char
# esadecimali, url-safe); rifiuta password con caratteri che rompono
# l'URL o lunghe < 32.
#
#   ./setup-opensearch-sync.sh            # assicura credenziale + env file
#   ./setup-opensearch-sync.sh --check    # solo verifiche, exit != 0 se manca

set -euo pipefail

CONTAINER=${CONTAINER:-nivult-db-1}
SUPERUSER=${SUPERUSER:-nivult}
DB=${DB:-nivult_ats}
HOST=${PGHOST:-127.0.0.1}
PORT=${PGPORT:-5432}
ROLE=nivult_opensearch_sync
ENV_FILE=${ENV_FILE:-/opt/nivult/opensearch-sync.env}

if [ "${1:-}" = "--check" ]; then
  problemi=0
  if [ ! -f "$ENV_FILE" ]; then
    echo "MANCA: $ENV_FILE"
    problemi=1
  else
    perm=$(stat -c '%a' "$ENV_FILE")
    owner=$(stat -c '%U' "$ENV_FILE")
    [ "$perm" = "600" ] || { echo "PERMESSI $perm != 600: $ENV_FILE"; problemi=1; }
    [ "$owner" = "root" ] || { echo "OWNER $owner != root: $ENV_FILE"; problemi=1; }
    grep -q "^API_LETTURA_DSN=postgresql://${ROLE}:" "$ENV_FILE" \
      || { echo "DSN non dedicato a ${ROLE} in ${ENV_FILE}"; problemi=1; }
  fi
  docker exec "$CONTAINER" psql -U "$SUPERUSER" -d "$DB" -tAc \
    "SELECT rolcanlogin FROM pg_roles WHERE rolname = '${ROLE}'" 2>/dev/null \
    | grep -q t || { echo "ruolo ${ROLE} senza LOGIN"; problemi=1; }
  if [ "$problemi" -eq 0 ]; then
    echo "check OK: ruolo ${ROLE} con LOGIN, ${ENV_FILE} (600, root)"
  else
    exit 1
  fi
  exit 0
fi

if [ -n "${OPENSEARCH_SYNC_PASSWORD:-}" ]; then
  PASSWORD=$OPENSEARCH_SYNC_PASSWORD
else
  PASSWORD=$(openssl rand -hex 24)
fi
case "$PASSWORD" in
  *@*|*:*|*/*) echo "OPENSEARCH_SYNC_PASSWORD con caratteri non url-safe" >&2; exit 1 ;;
esac
[ "${#PASSWORD}" -ge 32 ] || { echo "password più corta di 32 caratteri" >&2; exit 1; }

# LOGIN + password: la password viaggia nell'env del container e in psql -v,
# mai sulla riga di comando (visibile in ps a chiunque sulla macchina).
docker exec -i -e SYNC_PW="$PASSWORD" \
  "$CONTAINER" psql -U "$SUPERUSER" -d "$DB" -v ON_ERROR_STOP=1 <<'SQL'
\set sync_pw `echo "$SYNC_PW"`
ALTER ROLE nivult_opensearch_sync LOGIN PASSWORD :'sync_pw';
SQL

# env file scritto in modo atomico, solo root, con la variabile che
# il sync legge (vivo._DSN = os.environ["API_LETTURA_DSN"]).
tmp=$(mktemp "${ENV_FILE}.XXXXXX")
chmod 600 "$tmp"
printf 'API_LETTURA_DSN=postgresql://%s:%s@%s:%s/%s\n' \
  "$ROLE" "$PASSWORD" "$HOST" "$PORT" "$DB" > "$tmp"
chown root:root "$tmp"
mv "$tmp" "$ENV_FILE"

# prova di connessione col ruolo: stampa solo utente e database.
docker exec -i -e PGPASSWORD="$PASSWORD" "$CONTAINER" \
  psql -U "$ROLE" -h 127.0.0.1 -p 5432 -d "$DB" -tAc \
  "SELECT 'login ok: utente=' || current_user || ' db=' || current_database()"

echo "${ENV_FILE} scritto (root:root 0600): DSN utente=${ROLE} db=${DB} (password omessa)"
