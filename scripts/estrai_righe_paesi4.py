"""Estrae in sola lettura (db-lettura.sh) le righe di ats_jobs + offerte_dettagli
per una lista di job_id, in JSONL.gz, nel formato atteso da valuta_fascia_a.
Uso: estrai_righe_paesi4.py IDS.txt OUT.jsonl.gz [lotto]"""
import gzip
import subprocess
import sys
import time

SQL = """SELECT row_to_json(t) FROM (
SELECT j.id, j.platform_id, j.slug, j.location, j.city, j.country,
       j.geoname_id, j.geo_status, j.geo_snapshot_version, j.remote_scope,
       j.dq_version, j.dq_normalized_at, j.content_updated_at, j.raw,
       j.profiled_at, j.tec_v1_at,
       d.job_id AS detail_job_id, d.state, d.postal_code, d.latitude,
       d.longitude, d.geo_da
  FROM ats_jobs j LEFT JOIN offerte_dettagli d ON d.job_id = j.id
 WHERE j.id = ANY('{%s}'::uuid[])) t;
"""


def main(ids_path, out_path, lotto=500):
    with open(ids_path) as fi:
        ids = [x.strip() for x in fi if x.strip()]
    n = 0
    with gzip.open(out_path, "wt", encoding="utf-8") as out:
        for i in range(0, len(ids), lotto):
            sql = SQL % ",".join(ids[i:i + lotto])
            r = subprocess.run(  # noqa: PLW1510
                ["/root/nivult-work/.claude/bin/db-lettura.sh", "nivult_ats", "-At"],
                input=sql, capture_output=True, text=True, timeout=120)
            if r.returncode:
                sys.exit(f"errore lotto {i}: {r.stderr[:300]}")
            out.write(r.stdout)
            n += r.stdout.count("\n")
            print(i, n, flush=True)
            time.sleep(0.3)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 500)
