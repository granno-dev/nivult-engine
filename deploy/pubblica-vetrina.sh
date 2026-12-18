#!/usr/bin/env bash
# pubblica-vetrina.sh — committa e pusha le pagine SEO rigenerate, cosi'
# nivult.com (Cloudflare Pages, collegato a origin/main) si aggiorna da solo.
#
# Le pagine SEO nascono in /mnt/HC_Volume_106941692/vetrina-seo (fuori dal
# clone operativo: /opt/nivult/engine/vetrina non viene piu' sporco dal cron).
# La pubblicazione parte SEMPRE dalla vetrina di origin/main appena scaricato
# + le pagine generate:
#   - index.html, llms.txt, _redirects, terms, privacy, docs ecc. restano
#     quelli di origin/main (nessuna modifica fatta a mano su main persa);
#     su index.html e llms.txt si aggiornano solo i contatori live
#     (--solo-stats);
#   - se la generazione delle 05:50 e' fallita o non e' di oggi (UTC),
#     .generazione.json non e' di oggi e lo script esce 1 senza pubblicare
#     pagine vecchie;
#   - l'audit statico gira sull'albero GIA' assemblato nel worktree temporaneo
#     prima di committare e pushare (niente push forzato, niente modifiche al
#     clone che esegue i demoni).
set -uo pipefail
BASE=${NIVULT_ENGINE_DIR:-/opt/nivult/engine}
SEO_DIR=${NIVULT_VETRINA_SEO_DIR:-/mnt/HC_Volume_106941692/vetrina-seo}
LOG=${NIVULT_VETRINA_LOG:-/var/log/nivult-pagine-seo.log}
export GIT_SSH_COMMAND="${GIT_SSH_COMMAND:-ssh -i /root/.ssh/id_ed25519_github -o BatchMode=yes}"

oggi=$(date -u +%F)
if ! "$BASE/.venv/bin/python" - "$SEO_DIR/.generazione.json" "$oggi" <<'EOF'
import json, sys
try:
    info = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    sys.exit(1)
sys.exit(0 if info.get("date") == sys.argv[2] and info.get("ats_pages", 0) > 0 else 1)
EOF
then
  echo "$(date -Is) pagine SEO assenti o non generate oggi ($oggi) in $SEO_DIR: pubblicazione bloccata" >> "$LOG"
  exit 1
fi

TMP=$(mktemp -d "${NIVULT_SEO_TMPDIR:-/tmp}/nivult-seo-pubblica.XXXXXX")
cleanup() {
  git -C "$BASE" worktree remove --force "$TMP" >> "$LOG" 2>&1 || true
}
trap cleanup EXIT

cd "$BASE"
if ! git fetch -q origin main >> "$LOG" 2>&1; then
  echo "$(date -Is) fetch FALLITO: pubblicazione rinviata" >> "$LOG"
  exit 1
fi
if ! git worktree add --detach "$TMP" origin/main >> "$LOG" 2>&1; then
  echo "$(date -Is) worktree temporaneo FALLITO" >> "$LOG"
  exit 1
fi

# --delete agisce SOLO nel worktree temporaneo sulle tre directory generate:
# riproduce anche le pagine eliminate dal generatore, senza toccare il clone
# operativo ne' i file editoriali/statici di origin/main.
rsync -a --delete "$SEO_DIR/ats/" "$TMP/vetrina/ats/"
rsync -a --delete "$SEO_DIR/job-board/" "$TMP/vetrina/job-board/"
rsync -a --delete "$SEO_DIR/solutions/" "$TMP/vetrina/solutions/"
sitemap_files=(sitemap-ats.xml sitemap-jobboard.xml sitemap-sito.xml sitemap.xml)
for f in "${sitemap_files[@]}"; do
  cp "$SEO_DIR/$f" "$TMP/vetrina/$f"
done
if [[ -f "$SEO_DIR/sitemap-main.xml" ]]; then
  cp "$SEO_DIR/sitemap-main.xml" "$TMP/vetrina/sitemap-main.xml"
  sitemap_files+=(sitemap-main.xml)
fi

# Contatori live applicati alla homepage e a llms.txt di origin/main.
if ! (cd "$BASE" && "$BASE/.venv/bin/python" -m nivult.ats.pagine_seo \
      --solo-stats --vetrina "$TMP/vetrina" >> "$LOG" 2>&1); then
  echo "$(date -Is) aggiornamento contatori live FALLITO: pubblicazione bloccata" >> "$LOG"
  exit 1
fi

if ! "$BASE/.venv/bin/python" "$BASE/scripts/audit_ats_seo.py" \
    --vetrina "$TMP/vetrina" --dati "$BASE/dati/seo" >> "$LOG" 2>&1; then
  echo "$(date -Is) audit ATS FALLITO: pubblicazione bloccata" >> "$LOG"
  exit 1
fi

git -C "$TMP" add vetrina/ats vetrina/job-board vetrina/solutions \
    "${sitemap_files[@]/#/vetrina/}" vetrina/index.html vetrina/llms.txt
if git -C "$TMP" diff --cached --quiet; then
  exit 0
fi

data=$(date +%d/%m)
git -C "$TMP" -c user.name="nivult-bot" -c user.email="bot@nivult.com" commit -q \
    -m "seo: rigenerata automaticamente col dato del $data" || exit 0
if git -C "$TMP" push -q origin HEAD:main >> "$LOG" 2>&1; then
  echo "$(date -Is) vetrina pubblicata su origin/main" >> "$LOG"
else
  echo "$(date -Is) push FALLITO (main avanzato nel frattempo o chiave deploy)" >> "$LOG"
  exit 1
fi
