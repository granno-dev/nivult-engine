"""Vetrina SEO fuori dal repo: staging atomico, pubblicazione da origin/main, cron.

Nessun DB reale, nessuna rete, nessun percorso di produzione toccato: i test
end-to-end usano repository git locali in tmp_path.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nivult.ats import pagine_seo as ps

ROOT = Path(__file__).resolve().parents[1]
DATI = ROOT / "dati" / "seo"
SCRIPT_PUBBLICA = ROOT / "deploy" / "pubblica-vetrina.sh"
SCRIPT_CRON = ROOT / "deploy" / "cron.sh"
VETRINA_SEO_ATTESA = Path("/mnt/HC_Volume_106941692/vetrina-seo")


def _manifest_vetrina() -> dict:
    return {
        "date": datetime.now(UTC).date().isoformat(),
        "companies_rows": 73_736,
        "vetrina": {
            "offerte": 6_344_291, "aziende": 73_736, "paesi": 248,
            "piattaforme": 66, "nuove_24h": 71_855,
            "chiuse_24h": 72_188, "chiuse_storico": 4_645_258,
        },
    }


def _impronte(radice: Path) -> dict[str, str]:
    return {
        str(p.relative_to(radice)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(radice.rglob("*")) if p.is_file()
    }


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
         *args],
        cwd=cwd, check=True, capture_output=True, text=True)
    return out.stdout.strip()


def test_default_coerente_tra_generatore_e_audit(monkeypatch):
    import ast

    import audit_ats_seo

    # conftest.py imposta NIVULT_VETRINA_SEO_DIR su tmp per tutti i test:
    # il default di produzione si verifica sul fallback dichiarato nei moduli.
    for modulo in (ps, audit_ats_seo):
        albero = ast.parse(Path(modulo.__file__).read_text(encoding="utf-8"))
        assegnazione = next(
            n for n in albero.body
            if isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "VETRINA_SEO_DEFAULT"
                for t in n.targets))
        get_env = next(
            n for n in ast.walk(assegnazione.value)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "get")
        assert ast.literal_eval(get_env.args[1]) == str(VETRINA_SEO_ATTESA)
    assert Path(os.environ["NIVULT_VETRINA_SEO_DIR"]).is_relative_to(Path("/tmp"))
    monkeypatch.setenv("NIVULT_VETRINA_SEO_DIR", "/tmp/altra-vetrina")
    assert Path(os.environ["NIVULT_VETRINA_SEO_DIR"]) == Path("/tmp/altra-vetrina")
    assert audit_ats_seo.main.__defaults__ is None  # main() legge argparse


def test_audit_cartella_mancante_esce_1_senza_traceback(tmp_path, monkeypatch, capsys):
    import audit_ats_seo

    monkeypatch.setattr(sys, "argv", ["audit_ats_seo.py", "--vetrina", str(tmp_path / "assente")])
    assert audit_ats_seo.main() == 1
    assert "vetrina SEO non trovata" in capsys.readouterr().err


def _base_minima(dest: Path) -> None:
    for rel in ("index.html", "llms.txt", "privacy.html", "terms.html",
                "docs/index.html", "_redirects", "sitemap.xml"):
        src = ROOT / "vetrina" / rel
        dst = dest / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    (dest / "ats" / "vecchio").mkdir(parents=True)
    (dest / "ats" / "vecchio" / "index.html").write_text("vecchio")


def _due_piattaforme_finte(monkeypatch, fallisci_su: str | None = None):
    monkeypatch.setattr(ps, "leggi_manifest_export", _manifest_vetrina)
    monkeypatch.setattr(ps, "ats_database_url", lambda: "postgresql://fake/fake")
    monkeypatch.setattr(ps, "fill_rate_export", dict)
    monkeypatch.setattr(ps, "piattaforme", lambda conn: [
        {"slug": "greenhouse", "name": "Greenhouse"},
        {"slug": "lever", "name": "Lever"},
    ])
    monkeypatch.setattr(ps, "misura", lambda conn, slug, fr=None: ps.Misure(
        attive=1_000, aziende=10,
        ultimo=datetime(2026, 12, 17, tzinfo=UTC),
        ultimo_fetch=datetime(2026, 12, 17, tzinfo=UTC)))

    class _Conn:
        def execute(self, *_a, **_k):
            return type("R", (), {"fetchone": lambda self: (2_000, datetime(2026, 12, 17, tzinfo=UTC))})()

        def close(self):
            pass

    monkeypatch.setattr(ps.psycopg, "connect", lambda *_a, **_k: _Conn())
    pagina_reale = ps.pagina_ats

    def pagina_forse_ko(plat, *a, **k):
        if plat["slug"] == fallisci_su:
            raise RuntimeError(f"boom {fallisci_su}")
        return pagina_reale(plat, *a, **k)

    monkeypatch.setattr(ps, "pagina_ats", pagina_forse_ko)


def test_generazione_atomica_fallimento_non_tocca_precedente_ne_base(tmp_path, monkeypatch):
    base = tmp_path / "repo" / "vetrina"
    target = tmp_path / "vetrina-seo"
    _base_minima(base)
    shutil.copytree(base, target)
    (target / ".generazione.json").write_text('{"date": "2026-12-16", "ats_pages": 1}')
    prima_base = _impronte(base)
    prima_target = _impronte(target)

    _due_piattaforme_finte(monkeypatch, fallisci_su="lever")
    with pytest.raises(RuntimeError, match="boom lever"):
        ps.main(["--vetrina", str(target), "--vetrina-base", str(base), "--dati", str(DATI)])

    assert _impronte(base) == prima_base, "vetrina-base modificata durante la generazione"
    assert _impronte(target) == prima_target, "target parzialmente sovrascritto dopo errore"
    assert not list(tmp_path.glob(".vetrina-seo.build-*")), "staging non ripulito"


def test_generazione_riuscita_swap_atomico_e_sorgente_intatta(tmp_path, monkeypatch):
    base = tmp_path / "repo" / "vetrina"
    target = tmp_path / "vetrina-seo"
    _base_minima(base)
    prima_base = _impronte(base)
    _due_piattaforme_finte(monkeypatch)

    assert ps.main(["--vetrina", str(target), "--vetrina-base", str(base), "--dati", str(DATI)]) == 0
    info = json.loads((target / ".generazione.json").read_text())
    assert info["date"] == datetime.now(UTC).date().isoformat()
    assert info["ats_pages"] == 2
    assert (target / "ats" / "greenhouse" / "index.html").is_file()
    assert (target / "ats" / "lever" / "index.html").is_file()
    assert not (target / "ats" / "vecchio").exists(), "orfano non rimosso dopo swap"
    assert _impronte(base) == prima_base, "vetrina-base sporca dopo generazione riuscita"
    assert not list(tmp_path.glob(".vetrina-seo.*")), "directory temporanee residue"


def test_generazione_rifiuta_output_dentro_base(tmp_path):
    base = tmp_path / "vetrina"
    _base_minima(base)
    prima = _impronte(base)
    assert ps.main(["--offline", "--vetrina", str(base), "--vetrina-base", str(base),
                    "--dati", str(DATI)]) == 2
    assert _impronte(base) == prima


def test_solo_stats_preserva_modifiche_manual_index_e_llms(tmp_path, monkeypatch):
    target = tmp_path / "checkout-main"
    target.mkdir()
    home = (ROOT / "vetrina" / "index.html").read_text(encoding="utf-8")
    (target / "index.html").write_text(home.replace("</body>", "<!-- MANUALE-MAIN --></body>"))
    llms = (ROOT / "vetrina" / "llms.txt").read_text(encoding="utf-8")
    (target / "llms.txt").write_text(llms.replace("</body>", "") + "\n## Sezione manuale\n")
    monkeypatch.setattr(ps, "leggi_manifest_export", _manifest_vetrina)

    assert ps.main(["--solo-stats", "--vetrina", str(target), "--dati", str(DATI)]) == 0
    nuova_home = (target / "index.html").read_text(encoding="utf-8")
    assert "<!-- MANUALE-MAIN -->" in nuova_home
    assert 'data-stat="jobs">6.3M+<' in nuova_home
    assert 'data-stat="platforms">60+<' in nuova_home
    nuovo_llms = (target / "llms.txt").read_text(encoding="utf-8")
    assert "## Sezione manuale" in nuovo_llms and "6.3M+" in nuovo_llms


def _prepara_repo_pubblicazione(tmp_path: Path) -> tuple[Path, Path, Path]:
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    (seed / "vetrina").mkdir(parents=True)
    for rel in ("index.html", "llms.txt", "_redirects", "account.html",
                "asset-crediti.html", "robots.txt", "privacy.html", "terms.html",
                "docs/index.html", "sitemap.xml", "sitemap-ats.xml",
                "sitemap-jobboard.xml", "sitemap-sito.xml"):
        dst = seed / "vetrina" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "vetrina" / rel, dst)
    for d in ("ats", "job-board", "solutions"):
        shutil.copytree(ROOT / "vetrina" / d, seed / "vetrina" / d)
    shutil.copy2(ROOT / "vetrina" / "sitemap-sito.xml", seed / "vetrina" / "sitemap-sito.xml")
    _git(seed, "init", "-b", "main")
    _git(seed, "add", "vetrina")
    _git(seed, "commit", "-m", "base")
    _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "-u", "origin", "main")

    base = tmp_path / "engine"
    _git(tmp_path, "clone", str(origin), str(base))
    (base / ".venv" / "bin").mkdir(parents=True)
    wrapper = base / ".venv" / "bin" / "python"
    wrapper.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n')
    wrapper.chmod(0o755)
    (base / "dati").mkdir()
    (base / "dati" / "seo").symlink_to(DATI)
    (base / "scripts").mkdir()
    shutil.copy2(ROOT / "scripts" / "audit_ats_seo.py", base / "scripts" / "audit_ats_seo.py")

    # Modifica manuale su main DOPO il clone operativo: non deve mai andare persa.
    other = tmp_path / "other"
    _git(tmp_path, "clone", str(origin), str(other))
    idx = other / "vetrina" / "index.html"
    idx.write_text(idx.read_text(encoding="utf-8").replace(
        "</body>", "<!-- MANUALE-SU-MAIN --></body>"))
    (other / "vetrina" / "terms.html").write_text("<html>TERMINI-MANUALI-MAIN</html>")
    red = other / "vetrina" / "_redirects"
    red.write_text(red.read_text(encoding="utf-8") + "/manuale/* / 301\n")
    _git(other, "add", "vetrina")
    _git(other, "commit", "-m", "modifica manuale su main")
    _git(other, "push", "origin", "main")
    head_manuale = _git(other, "rev-parse", "HEAD")

    seo = tmp_path / "vetrina-seo"
    shutil.copytree(base / "vetrina", seo)
    # File statici stantii nella cartella generata: NON devono essere copiati.
    (seo / "index.html").write_text("<html>STANTIO</html>")
    (seo / "_redirects").write_text("/stantio / 301\n")
    (seo / ".generazione.json").write_text(json.dumps({
        "date": datetime.now(UTC).date().isoformat(), "ats_pages": 28}))
    exports = tmp_path / "exports"
    exports.mkdir()
    (exports / "manifest-ultimo.json").write_text(json.dumps(_manifest_vetrina()))
    return origin, base, other, seo, head_manuale


def _lancia_pubblica(base: Path, seo: Path, tmp_path: Path) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "NIVULT_ENGINE_DIR": str(base),
        "NIVULT_VETRINA_SEO_DIR": str(seo),
        "NIVULT_VETRINA_LOG": str(tmp_path / "pagine-seo.log"),
        "NIVULT_SEO_TMPDIR": str(tmp_path),
        "NIVULT_EXPORT_DIR": str(tmp_path / "exports"),
        "GIT_SSH_COMMAND": "/bin/true",
        "PYTHONPATH": str(ROOT / "src"),
    }
    return subprocess.run(["bash", str(SCRIPT_PUBBLICA)], check=False, env=env,
                          capture_output=True, text=True, timeout=120)


def test_pubblica_vetrina_da_origin_main_senza_perdere_manuali(tmp_path):
    _origin, base, other, seo, _head_manuale = _prepara_repo_pubblicazione(tmp_path)
    idx_other = other / "vetrina" / "index.html"
    prima = idx_other.read_text(encoding="utf-8")
    idx_other.write_text(re.sub(r'(data-stat="jobs">)[^<]+(<)', r"\g<1>1+\g<2>", prima))
    _git(other, "add", "vetrina/index.html")
    _git(other, "commit", "-m", "contatore volutamente diverso")
    _git(other, "push", "origin", "main")

    res = _lancia_pubblica(base, seo, tmp_path)
    assert res.returncode == 0, res.stderr + (tmp_path / "pagine-seo.log").read_text()
    _git(other, "pull", "-q", "origin", "main")
    pubblicata = (other / "vetrina" / "index.html").read_text(encoding="utf-8")
    assert "<!-- MANUALE-SU-MAIN -->" in pubblicata
    assert 'data-stat="jobs">6.3M+<' in pubblicata
    assert "TERMINI-MANUALI-MAIN" in (other / "vetrina" / "terms.html").read_text()
    red_pub = (other / "vetrina" / "_redirects").read_text(encoding="utf-8")
    assert "/manuale/* / 301" in red_pub
    assert "/ats/bundesanstellung/* /ats/ 301" in red_pub
    assert "/stantio" not in red_pub
    # Il clone operativo non e' stato toccato e non ha worktree residui.
    assert _git(base, "rev-parse", "HEAD") != _git(other, "rev-parse", "HEAD")
    assert _git(base, "status", "--short", "--", "vetrina") == ""
    assert len(_git(base, "worktree", "list").splitlines()) == 1

    # Generazione non di oggi: bloccata prima ancora del fetch/worktree.
    head_prima = _git(other, "rev-parse", "HEAD")
    ieri = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    (seo / ".generazione.json").write_text(json.dumps({"date": ieri, "ats_pages": 28}))
    res_vecchia = _lancia_pubblica(base, seo, tmp_path)
    assert res_vecchia.returncode == 1
    assert "pubblicazione bloccata" in (tmp_path / "pagine-seo.log").read_text()
    _git(other, "fetch", "-q", "origin")
    assert _git(other, "rev-parse", "origin/main") == head_prima

    # Audit fallito sull'albero assemblato: niente push e worktree pulito.
    (seo / ".generazione.json").write_text(json.dumps({
        "date": datetime.now(UTC).date().isoformat(), "ats_pages": 28}))
    hub = seo / "ats" / "index.html"
    hub.write_text(hub.read_text(encoding="utf-8") + '<a href="/ats/bundesanstellung/">x</a>')
    res_audit = _lancia_pubblica(base, seo, tmp_path)
    assert res_audit.returncode == 1
    log = (tmp_path / "pagine-seo.log").read_text()
    assert "audit ATS FALLITO" in log
    _git(other, "fetch", "-q", "origin")
    assert _git(other, "rev-parse", "origin/main") == head_prima
    assert len(_git(base, "worktree", "list").splitlines()) == 1


def test_cron_sostituisce_vecchia_riga_0550_senza_duplicarla(tmp_path):
    vecchia = (
        '50 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" '
        '/opt/nivult/.env | head -1 | cut -d= -f2-) '
        'ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" '
        'API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb '
        '.venv/bin/python -m nivult.ats.pagine_seo >> /var/log/nivult-pagine-seo.log '
        '2>&1 && /opt/nivult/engine/deploy/pubblica-vetrina.sh')
    (tmp_path / "crontab-attuale").write_text(
        f"17 4 * * * /usr/local/bin/altro-lavoro\n# nivult\n{vecchia}\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "crontab"
    fake.write_text('#!/usr/bin/env bash\n[[ "${1:-}" == "-l" ]] && cat "$FAKE_CRONTAB"\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
           "FAKE_CRONTAB": str(tmp_path / "crontab-attuale")}
    res = subprocess.run(["bash", str(SCRIPT_CRON), "--print"],
                         env=env, capture_output=True, text=True, check=True)
    righe_seo = [r for r in res.stdout.splitlines()
                 if r.startswith("50 5 * * *") and "pagine_seo" in r]
    assert len(righe_seo) == 1
    assert "--vetrina /mnt/HC_Volume_106941692/vetrina-seo" in righe_seo[0]
    assert "non elencate in deploy/cron.sh" not in res.stdout
    assert "17 4 * * * /usr/local/bin/altro-lavoro" in res.stdout
