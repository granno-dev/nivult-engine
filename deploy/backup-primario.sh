#!/usr/bin/env bash
# Base backup fisico giornaliero dal primario, con cifratura ibrida streaming:
# password casuale in un piccolo CMS + dati AES-256-CBC/PBKDF2 via SFTP.
# Restore con la chiave privata tenuta fuori dal VPS:
#   openssl cms -decrypt -stream -inform DER -in BACKUP.key.enc \
#     -inkey nivult-backup-PRIVATE.pem -out backup-password
#   openssl enc -d -aes-256-cbc -pbkdf2 -pass file:backup-password -in BACKUP.enc \
#     | tar -xzf -
# Il secondo recipient CMS serve solo al test e viene eliminato.

set -euo pipefail

BASE=/opt/nivult
CONF="$BASE/backup.env"
RECIPIENT="$BASE/backup-recipient.pem"
STATE="$BASE/backup-state"
CONTAINER=nivult-db-1
DB_SUPERUSER=nivult
RETENTION=10
MIN_FREE_BYTES=$((30 * 1024**3))
START=$(date +%s)
STAMP=$(date +%F)
OUT="nivult-base-$STAMP-hybrid.tar.gz.enc"
KEY="$OUT.key.enc"
TMP=$(mktemp -d "$BASE/backups/.base-backup-$STAMP.XXXXXX")
PART=""
KEY_PART=""
ESITO_SCRITTO=0

log() { echo "$(date -Is) $*"; }
scrivi_stato() {
  local esito="$1" dettaglio="$2"
  printf '%s\t%s\t%s\n' "$esito" "$(date -Is)" "$dettaglio" > "$STATE.tmp.$$"
  mv -f "$STATE.tmp.$$" "$STATE"
  ESITO_SCRITTO=1
}
die() {
  log "ERRORE: $*"
  scrivi_stato failed "$*"
  exit 1
}
on_signal() {
  local sig="$1"
  trap - TERM INT
  die "interrotto ($sig)"
}

exec 9>/var/run/nivult-backup-primario.lock
if ! flock -n 9; then
  log "un altro backup e' in corso: salto"
  exit 0
fi

[ -r "$CONF" ] || die "manca $CONF"
[ -r "$RECIPIENT" ] || die "manca $RECIPIENT"
command -v rclone >/dev/null || die "rclone non installato"
# shellcheck source=/dev/null
. "$CONF"
: "${BACKUP_REMOTE_HOST:?}" "${BACKUP_REMOTE_USER:?}"
: "${BACKUP_REMOTE_PATH:=nivult}"
: "${BACKUP_REMOTE_PORT:=23}"
: "${BACKUP_SSH_KEY:=/root/.ssh/id_ed25519_storagebox}"

export RCLONE_CONFIG_NIVULT_TYPE=sftp
export RCLONE_CONFIG_NIVULT_HOST="$BACKUP_REMOTE_HOST"
export RCLONE_CONFIG_NIVULT_USER="$BACKUP_REMOTE_USER"
export RCLONE_CONFIG_NIVULT_PORT="$BACKUP_REMOTE_PORT"
export RCLONE_CONFIG_NIVULT_KEY_FILE="$BACKUP_SSH_KEY"
export RCLONE_CONFIG_NIVULT_KNOWN_HOSTS_FILE=/root/.ssh/known_hosts
REMOTE="nivult:$BACKUP_REMOTE_PATH"
SSH_OPTS=(-n -p "$BACKUP_REMOTE_PORT" -i "$BACKUP_SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes)
SB="$BACKUP_REMOTE_USER@$BACKUP_REMOTE_HOST"

# 11/12/2026: il riavvio automatico delle 04:00 ha ucciso il backup lasciando
# in backup-state l'ok della notte prima (fallimento silenzioso). Ora ogni
# TERM/INT o uscita anomala (set -e, pipefail) scrive failed prima di pulire.
cleanup() {
  local rc=$?
  trap - EXIT TERM INT
  if [ "$rc" -ne 0 ] && [ "$ESITO_SCRITTO" -eq 0 ]; then
    log "ERRORE: interrotto (uscita anomala, codice $rc)"
    scrivi_stato failed "interrotto (uscita anomala, codice $rc)"
  fi
  rm -f "$STATE.tmp.$$"
  for file in verify-key.pem password restore-password; do
    if [ -f "$TMP/$file" ]; then
      shred -u "$TMP/$file" 2>/dev/null || rm -f "$TMP/$file"
    fi
  done
  rm -rf "$TMP"
  if [ -n "$PART" ]; then
    rclone deletefile "$REMOTE/$PART" >/dev/null 2>&1 || true
  fi
  if [ -n "$KEY_PART" ]; then
    rclone deletefile "$REMOTE/$KEY_PART" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT
trap 'on_signal TERM' TERM
trap 'on_signal INT' INT

WAL_KEEP=$(docker exec "$CONTAINER" psql -U "$DB_SUPERUSER" -d nivult_ats -tAc \
  "SELECT pg_size_bytes(setting || 'MB') FROM pg_settings WHERE name='wal_keep_size'") \
  || die "wal_keep_size non leggibile"
[ "$WAL_KEEP" -ge 34359738368 ] || die "wal_keep_size < 32GB: insufficiente per un backup lungo"
LIBERO=$(ssh "${SSH_OPTS[@]}" "$SB" "df -B1 /home" | tail -1 | awk '{print $4}') \
  || die "spazio Storage Box non leggibile"
[[ "$LIBERO" =~ ^[0-9]+$ ]] || die "spazio Storage Box non numerico"
[ "$LIBERO" -ge "$MIN_FREE_BYTES" ] || die "meno di 30 GiB liberi sulla Storage Box"

# Il CMS contiene solo una password casuale: il restore non alloca il
# contenuto multi-GB. Il recipient temporaneo serve al test e poi sparisce.
openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
  -keyout "$TMP/verify-key.pem" -out "$TMP/verify-cert.pem" \
  -subj /CN=nivult-backup-verify >/dev/null 2>&1 \
  || die "recipient temporaneo non creato"
openssl rand -base64 48 > "$TMP/password" || die "password casuale non creata"
chmod 600 "$TMP/password"
openssl cms -encrypt -aes-256-cbc -binary -stream -outform DER \
  -recip "$RECIPIENT" -recip "$TMP/verify-cert.pem" \
  -in "$TMP/password" -out "$TMP/key.enc" || die "cifratura password fallita"
KEY_PART="$KEY.part"
rclone copyto "$TMP/key.enc" "$REMOTE/$KEY_PART" || die "upload password fallito"
PART="$OUT.part"
log "base backup -> $OUT (fetch, gzip livello 1, checkpoint spread, max 50 MB/s)"
docker exec "$CONTAINER" pg_basebackup -U "$DB_SUPERUSER" -D - -Ft -X fetch \
  -Z client-gzip:1 \
  --checkpoint=spread --max-rate=50M --manifest-checksums=SHA256 \
  | openssl enc -aes-256-cbc -pbkdf2 -pass "file:$TMP/password" \
  | tee >(sha256sum > "$TMP/sha256") \
  | rclone rcat "$REMOTE/$PART" \
  || die "base backup, cifratura o upload falliti"
[ -s "$TMP/sha256" ] || die "checksum locale assente"
LOCAL_HASH=$(cut -d' ' -f1 "$TMP/sha256")

SIZE=$(rclone lsjson --stat "$REMOTE/$PART" | python3 -c \
  'import json,sys; print(json.load(sys.stdin)["Size"])') \
  || die "file remoto non leggibile"
[ "$SIZE" -ge 500 ] || die "file remoto troppo piccolo"
REMOTE_HASH=$(ssh "${SSH_OPTS[@]}" "$SB" \
  "sha256sum '$BACKUP_REMOTE_PATH/$PART'" | cut -d' ' -f1)
[ "$REMOTE_HASH" = "$LOCAL_HASH" ] || die "SHA-256 remoto diverso"
rclone moveto "$REMOTE/$PART" "$REMOTE/$OUT" || die "rename dati remoto fallito"
PART=""
rclone moveto "$REMOTE/$KEY_PART" "$REMOTE/$KEY" || die "rename password remoto fallito"
KEY_PART=""

log "upload verificato: $SIZE byte; test decifratura streaming e indice tar"
rclone cat "$REMOTE/$KEY" \
  | openssl cms -decrypt -stream -inform DER \
      -recip "$TMP/verify-cert.pem" -inkey "$TMP/verify-key.pem" > "$TMP/restore-password" \
  || die "decifratura della password fallita"
cmp -s "$TMP/password" "$TMP/restore-password" || die "password ripristinata diversa"
rclone cat "$REMOTE/$OUT" \
  | openssl enc -d -aes-256-cbc -pbkdf2 -pass "file:$TMP/restore-password" \
  | tar -xOzf - backup_label PG_VERSION backup_manifest > "$TMP/indice" \
  || die "decifratura streaming o indice tar fallita"
grep -Eq 'START (WAL LOCATION|TIME)' "$TMP/indice" || die "backup_label non valida"
grep -q '^17' "$TMP/indice" || die "PG_VERSION 17 non trovata"
grep -q 'PostgreSQL-Backup-Manifest-Version' "$TMP/indice" || die "backup_manifest assente"
shred -u "$TMP/verify-key.pem" 2>/dev/null || rm -f "$TMP/verify-key.pem"
# Rimuove solo l'eventuale tentativo CMS multi-GB di oggi, ormai sostituito.
rclone deletefile "$REMOTE/nivult-base-$STAMP.tar.gz.enc" >/dev/null 2>&1 || true

# La retention parte soltanto dopo upload, hash e restore-smoke riusciti.
mapfile -t FILES < <(rclone lsf "$REMOTE" | grep -E \
  '^nivult-(base-)?[0-9]{4}-[0-9]{2}-[0-9]{2}(-hybrid)?\.(sql|tar)\.gz\.enc$' | sort -r)
for ((i=RETENTION; i<${#FILES[@]}; i++)); do
  log "retention: ${FILES[$i]}"
  rclone deletefile "$REMOTE/${FILES[$i]}" || die "retention fallita su ${FILES[$i]}"
  if [[ "${FILES[$i]}" == nivult-base-* ]]; then
    rclone deletefile "$REMOTE/${FILES[$i]}.key.enc" >/dev/null 2>&1 || true
  fi
done

DURATION=$(($(date +%s) - START))
scrivi_stato ok "$SIZE byte	$DURATION s	sha256 $LOCAL_HASH"
log "backup completato e verificato: $SIZE byte in ${DURATION}s"
