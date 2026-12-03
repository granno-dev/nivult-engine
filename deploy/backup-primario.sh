#!/usr/bin/env bash
# Base backup fisico giornaliero dal primario, cifrato CMS in streaming e
# caricato via SFTP senza copie locali multi-GB.
#
# Restore con la chiave privata tenuta fuori dal VPS:
#   openssl cms -decrypt -stream -inform DER -in nivult-base-AAAA-MM-GG.tar.gz.enc \
#     -inkey nivult-backup-PRIVATE.pem | tar -xzf -
# Il secondo recipient creato a ogni run serve solo al test e viene eliminato.

set -euo pipefail

BASE=/opt/nivult
CONF="$BASE/backup.env"
RECIPIENT="$BASE/backup-recipient.pem"
STATE="$BASE/backup-state"
CONTAINER=nivult-db-1
DB_SUPERUSER=nivult
RETENTION=21
MIN_FREE_BYTES=$((30 * 1024**3))
START=$(date +%s)
STAMP=$(date +%F)
OUT="nivult-base-$STAMP.tar.gz.enc"
TMP=$(mktemp -d "$BASE/backups/.base-backup-$STAMP.XXXXXX")
PART=""

log() { echo "$(date -Is) $*"; }
die() {
  log "ERRORE: $*"
  printf 'failed\t%s\t%s\n' "$(date -Is)" "$*" > "$STATE"
  exit 1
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

cleanup() {
  if [ -f "$TMP/verify-key.pem" ]; then
    shred -u "$TMP/verify-key.pem" 2>/dev/null || rm -f "$TMP/verify-key.pem"
  fi
  rm -rf "$TMP"
  if [ -n "$PART" ]; then
    rclone deletefile "$REMOTE/$PART" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

WAL_KEEP=$(docker exec "$CONTAINER" psql -U "$DB_SUPERUSER" -d nivult_ats -tAc \
  "SELECT pg_size_bytes(setting || 'MB') FROM pg_settings WHERE name='wal_keep_size'") \
  || die "wal_keep_size non leggibile"
[ "$WAL_KEEP" -ge 34359738368 ] || die "wal_keep_size < 32GB: insufficiente per un backup lungo"
LIBERO=$(ssh "${SSH_OPTS[@]}" "$SB" "df -B1 /home" | tail -1 | awk '{print $4}') \
  || die "spazio Storage Box non leggibile"
[[ "$LIBERO" =~ ^[0-9]+$ ]] || die "spazio Storage Box non numerico"
[ "$LIBERO" -ge "$MIN_FREE_BYTES" ] || die "meno di 30 GiB liberi sulla Storage Box"

# CMS e' gia' cifratura ibrida AES-256. Il recipient temporaneo consente un
# test reale senza lasciare sul VPS una chiave privata permanente.
openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
  -keyout "$TMP/verify-key.pem" -out "$TMP/verify-cert.pem" \
  -subj /CN=nivult-backup-verify >/dev/null 2>&1 \
  || die "recipient temporaneo non creato"
PART="$OUT.part"
log "base backup -> $OUT (fetch, gzip livello 1, checkpoint spread, max 50 MB/s)"
docker exec "$CONTAINER" pg_basebackup -U "$DB_SUPERUSER" -D - -Ft -X fetch \
  -Z client-gzip:1 \
  --checkpoint=spread --max-rate=50M --manifest-checksums=SHA256 \
  | openssl cms -encrypt -aes-256-cbc -binary -stream -outform DER \
      -recip "$RECIPIENT" -recip "$TMP/verify-cert.pem" \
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
rclone moveto "$REMOTE/$PART" "$REMOTE/$OUT" || die "rename remoto fallito"
PART=""

log "upload verificato: $SIZE byte; test decifratura streaming e indice tar"
rclone cat "$REMOTE/$OUT" \
  | openssl cms -decrypt -stream -inform DER \
      -recip "$TMP/verify-cert.pem" -inkey "$TMP/verify-key.pem" \
  | tar -xOzf - backup_label PG_VERSION backup_manifest > "$TMP/indice" \
  || die "decifratura streaming o indice tar fallita"
grep -Eq 'START (WAL LOCATION|TIME)' "$TMP/indice" || die "backup_label non valida"
grep -q '^17' "$TMP/indice" || die "PG_VERSION 17 non trovata"
grep -q 'PostgreSQL-Backup-Manifest-Version' "$TMP/indice" || die "backup_manifest assente"
shred -u "$TMP/verify-key.pem" 2>/dev/null || rm -f "$TMP/verify-key.pem"

# La retention parte soltanto dopo upload, hash e restore-smoke riusciti.
mapfile -t FILES < <(rclone lsf "$REMOTE" | grep -E \
  '^nivult-(base-)?[0-9]{4}-[0-9]{2}-[0-9]{2}.*\.enc$' | sort -r)
for ((i=RETENTION; i<${#FILES[@]}; i++)); do
  log "retention: ${FILES[$i]}"
  rclone deletefile "$REMOTE/${FILES[$i]}" || die "retention fallita su ${FILES[$i]}"
done

DURATION=$(($(date +%s) - START))
printf 'ok\t%s\t%s byte\t%s s\tsha256 %s\n' "$(date -Is)" "$SIZE" "$DURATION" "$LOCAL_HASH" > "$STATE"
log "backup completato e verificato: $SIZE byte in ${DURATION}s"
