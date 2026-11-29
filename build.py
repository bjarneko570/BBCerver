#!/usr/bin/env python3
"""
Baut die Online-Version der Stats-Seite (fuer GitHub Pages).

Holt die Stats per FTP, verschluesselt sie mit dem Seiten-Passwort und legt
alles in den Ordner _site/. Die Zugangsdaten kommen aus Umgebungsvariablen
(bei GitHub: Settings -> Secrets and variables -> Actions).

Der Verlauf (taegliche Zwischenstaende) liegt verschluesselt im Branch
"history" des Projekts und wird bei jedem Lauf aktualisiert.

WICHTIG: Dieses Skript gibt keine Spielerdaten und keine Passwoerter aus,
weil die Logs bei oeffentlichen GitHub-Projekten fuer alle sichtbar sind.
"""
import base64
import gzip
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

os.environ["CRAFTSTATS_ENV"] = "1"

from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402

import server  # noqa: E402

ITERATIONS = 300_000
OUT = Path(__file__).resolve().parent / "_site"
HISTORY_BRANCH = "history"
HISTORY_NAME = "history.enc"


def fail(msg):
    print("FEHLER:", msg, flush=True)
    sys.exit(1)


def b64(b):
    return base64.b64encode(b).decode()


def encrypt(password, obj):
    plain = gzip.compress(json.dumps(obj, separators=(",", ":")).encode("utf-8"))
    salt, iv = secrets.token_bytes(16), secrets.token_bytes(12)
    key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS, 32)
    return {"v": 1, "iter": ITERATIONS, "salt": b64(salt), "iv": b64(iv),
            "data": b64(AESGCM(key).encrypt(iv, plain, None))}


def decrypt(password, enc):
    d = lambda k: base64.b64decode(enc[k])
    key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), d("salt"), int(enc["iter"]), 32)
    return json.loads(gzip.decompress(AESGCM(key).decrypt(d("iv"), d("data"), None)))


# --------------------------- Verlauf im Branch "history" ----------------------
def git(*args, data=None, env=None):
    return subprocess.run(["git", *args], input=data, capture_output=True, env=env)


def in_actions():
    return os.environ.get("GITHUB_ACTIONS") == "true"


def load_history(password):
    if not in_actions():
        return
    if git("fetch", "--depth=1", "origin", HISTORY_BRANCH).returncode != 0:
        print("Verlauf: noch keiner vorhanden, wird neu angelegt.", flush=True)
        return
    r = git("show", f"FETCH_HEAD:{HISTORY_NAME}")
    if r.returncode != 0:
        return
    try:
        hist = decrypt(password, json.loads(r.stdout))
    except Exception:
        print("Verlauf: konnte nicht entschluesselt werden (Passwort geaendert?) - startet neu.", flush=True)
        return
    server.HISTORY_FILE.write_text(json.dumps(hist, separators=(",", ":")), encoding="utf-8")
    print(f"Verlauf: {len(hist.get('days', {}))} Tage geladen.", flush=True)


def save_history(password):
    if not in_actions() or not server.HISTORY_FILE.exists():
        return
    hist = json.loads(server.HISTORY_FILE.read_text(encoding="utf-8"))
    blob = json.dumps(encrypt(password, hist)).encode()
    sha = git("hash-object", "-w", "--stdin", data=blob).stdout.decode().strip()
    tree = git("mktree", data=f"100644 blob {sha}\t{HISTORY_NAME}\n".encode()).stdout.decode().strip()
    env = dict(os.environ, GIT_AUTHOR_NAME="github-actions[bot]", GIT_COMMITTER_NAME="github-actions[bot]",
               GIT_AUTHOR_EMAIL="41898282+github-actions[bot]@users.noreply.github.com",
               GIT_COMMITTER_EMAIL="41898282+github-actions[bot]@users.noreply.github.com")
    commit = git("commit-tree", tree, "-m", "Verlauf aktualisieren", env=env).stdout.decode().strip()
    # Immer nur ein einziger Commit im Branch -> das Projekt waechst nicht
    r = git("push", "--force", "origin", f"{commit}:refs/heads/{HISTORY_BRANCH}")
    print("Verlauf: gespeichert." if r.returncode == 0 else "Verlauf: speichern fehlgeschlagen.", flush=True)


# ------------------------------------------------------------------------------
def main():
    password = os.environ.get("SITE_PASSWORD", "")
    if len(password) < 6:
        fail("Das Secret SITE_PASSWORD fehlt oder ist kuerzer als 6 Zeichen. "
             "Ohne Passwort wird aus Sicherheitsgruenden nichts veroeffentlicht.")
    if not server.CFG["ftp"]["host"] or not server.CFG["ftp"]["user"]:
        fail("Die Secrets FTP_HOST und/oder FTP_USER fehlen.")

    server.CACHE.mkdir(exist_ok=True)
    load_history(password)
    server.do_sync()                      # speichert dabei auch den heutigen Stand im Verlauf
    if server.STATE["sync_error"]:
        fail("Stats konnten nicht geladen werden: " + server.STATE["sync_error"])
    server.resolve_missing_names()
    save_history(password)

    payload = server.build_payload()
    payload["status"] = server.get_status()
    payload["status_checked"] = time.time()
    payload["mode"] = "online"
    payload.pop("stats_path", None)
    mc = server.CFG.get("minecraft", {})
    if mc.get("host"):
        # Ohne MC_PORT: nur der Hostname, damit SRV-Eintraege (eigener Port) automatisch gefunden werden
        payload["status_target"] = {"host": mc["host"], "port": int(os.environ["MC_PORT"]) if os.environ.get("MC_PORT", "").strip() else None}

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir()
    enc = encrypt(password, payload)
    (OUT / "data.enc.json").write_text(json.dumps(enc), encoding="utf-8")

    html = (server.PUBLIC / "index.html").read_text(encoding="utf-8")
    html = html.replace("</head>", "<script>window.CRAFTSTATS_STATIC=true</script>\n</head>", 1)
    (OUT / "index.html").write_text(html, encoding="utf-8")
    (OUT / ".nojekyll").write_text("", encoding="utf-8")
    (OUT / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")

    days = len((payload.get("history") or {}).get("days", {}))
    print(f"Fertig: {len(payload['players'])} Spieler, {days} Tage Verlauf, "
          f"Daten verschluesselt ({len(enc['data']) * 3 // 4 // 1024} KB).", flush=True)


if __name__ == "__main__":
    main()
