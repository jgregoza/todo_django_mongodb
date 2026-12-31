#!/usr/bin/env python3
"""Descarga los últimos respaldos de TaskPilot desde PythonAnywhere a tu equipo.

Uso típico semanal (Programador de tareas de Windows, cron o lanzamiento manual):

    set PA_API_TOKEN=...
    python scripts/download_backup.py --dest "C:\\Users\\yo\\OneDrive\\TaskPilotBackups"

Descarga la copia más reciente de la base de datos (db_*.sqlite3) y de las
imágenes (media_*.tar.gz) que el despliegue diario deja en ~/backups/ del
servidor, comprueba su integridad y rota las copias locales.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

API_BASE = "https://www.pythonanywhere.com/api/v0/user"
USER_AGENT = "taskpilot-backup/1.0 (Python)"
DEFAULT_USER = "jzamora"
DB_PREFIX = "db_"
DB_SUFFIX = ".sqlite3"
MEDIA_PREFIX = "media_"
MEDIA_SUFFIX = ".tar.gz"


class BackupError(RuntimeError):
    """Error controlado del proceso de respaldo externo."""


def _request(url: str, token: str, timeout: int = 120):
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Token {token}",
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
        },
    )
    return urllib.request.urlopen(request, timeout=timeout)


def parse_backup_names(payload) -> list[str]:
    """Extrae nombres de archivo de la respuesta JSON de la Files API."""
    if isinstance(payload, dict):
        payload = payload.get("files") or payload.get("entries") or []
    if not isinstance(payload, list):
        raise BackupError("Respuesta inesperada al listar los respaldos remotos.")

    names: list[str] = []
    for item in payload:
        if isinstance(item, dict):
            name = str(item.get("name") or "")
        else:
            name = str(item)
        name = name.strip().rstrip("/").rsplit("/", 1)[-1]
        if name:
            names.append(name)
    return names


def select_latest(names: list[str]) -> tuple[str | None, str | None]:
    """Devuelve (último db, último media) según el sello UTC del nombre."""
    databases = sorted(
        name
        for name in names
        if name.startswith(DB_PREFIX) and name.endswith(DB_SUFFIX)
    )
    media = sorted(
        name
        for name in names
        if name.startswith(MEDIA_PREFIX) and name.endswith(MEDIA_SUFFIX)
    )
    return (
        databases[-1] if databases else None,
        media[-1] if media else None,
    )


def list_remote_backups(user: str, token: str) -> list[str]:
    url = f"{API_BASE}/{user}/files/path/home/{user}/backups/"
    try:
        with _request(url, token, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise BackupError(f"Files API respondió HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise BackupError(f"No se pudo listar los respaldos remotos: {exc}") from exc
    return parse_backup_names(payload)


def download_backup(user: str, token: str, filename: str, destination: Path) -> Path:
    """Descarga un archivo a un .part temporal y lo renombra al completarse."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    url = f"{API_BASE}/{user}/files/path/home/{user}/backups/{filename}"
    partial = destination.with_name(destination.name + ".part")
    try:
        with _request(url, token) as response, open(partial, "wb") as target:
            shutil.copyfileobj(response, target)
        if partial.stat().st_size == 0:
            raise BackupError(f"El archivo descargado {filename} está vacío.")
        os.replace(partial, destination)
    except urllib.error.HTTPError as exc:
        partial.unlink(missing_ok=True)
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise BackupError(f"Files API respondió HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, OSError) as exc:
        partial.unlink(missing_ok=True)
        raise BackupError(f"Fallo al descargar {filename}: {exc}") from exc
    except BackupError:
        partial.unlink(missing_ok=True)
        raise
    return destination


def validate_sqlite_backup(path: Path) -> None:
    """Comprueba que el archivo sea una base SQLite íntegra y legible."""
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            result = connection.execute("PRAGMA integrity_check").fetchone()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise BackupError(f"El respaldo SQLite {path.name} no es válido: {exc}") from exc
    if not result or result[0] != "ok":
        raise BackupError(f"El respaldo SQLite {path.name} no pasó integrity_check.")


def validate_media_backup(path: Path) -> None:
    """Comprueba que el tar.gz de imágenes se pueda leer y no tenga rutas inseguras."""
    try:
        with tarfile.open(path, "r:gz") as archive:
            members = archive.getmembers()
    except (tarfile.TarError, OSError) as exc:
        raise BackupError(f"El respaldo de imágenes {path.name} no es válido: {exc}") from exc
    if not any(member.isfile() for member in members):
        raise BackupError(f"El respaldo de imágenes {path.name} no contiene archivos.")
    for member in members:
        parts = Path(member.name).parts
        if member.name.startswith("/") or ".." in parts:
            raise BackupError(f"Ruta insegura dentro de {path.name}: {member.name}")


def rotate_local(destination: Path, keep: int) -> list[Path]:
    """Conserva solo las `keep` copias locales más recientes de cada tipo."""
    removed: list[Path] = []
    for pattern in (f"{DB_PREFIX}*{DB_SUFFIX}", f"{MEDIA_PREFIX}*{MEDIA_SUFFIX}"):
        backups = sorted(destination.glob(pattern), key=lambda path: path.name)
        for stale in backups[:-keep] if len(backups) > keep else []:
            stale.unlink(missing_ok=True)
            removed.append(stale)
    return removed


def run(args: argparse.Namespace) -> int:
    token = (args.token or os.getenv("PA_API_TOKEN") or "").strip()
    if not token:
        raise BackupError("Falta el token: usa --token o la variable PA_API_TOKEN.")
    user = (args.user or os.getenv("PA_USERNAME") or DEFAULT_USER).strip()
    destination = Path(args.dest).expanduser().resolve()

    names = list_remote_backups(user, token)
    latest_db, latest_media = select_latest(names)
    if not latest_db and not latest_media:
        raise BackupError("No hay respaldos db_*.sqlite3 ni media_*.tar.gz en el servidor.")

    if args.dry_run:
        print(f"Última BD:      {latest_db or '(ninguna)'}")
        print(f"Últimas fotos:  {latest_media or '(ninguna)'}")
        print(f"Destino:        {destination}")
        return 0

    destination.mkdir(parents=True, exist_ok=True)
    for filename, validator in (
        (latest_db, validate_sqlite_backup),
        (latest_media, validate_media_backup),
    ):
        if not filename:
            print("Aviso: no hay respaldo de ese tipo en el servidor.")
            continue
        target = destination / filename
        print(f"Descargando {filename} ...")
        download_backup(user, token, filename, target)
        try:
            validator(target)
        except BackupError:
            target.unlink(missing_ok=True)
            raise
        print(f"Verificado: {target} ({target.stat().st_size} bytes)")

    for stale in rotate_local(destination, args.keep):
        print(f"Copia local antigua eliminada: {stale.name}")
    print("Respaldo externo completado.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Descarga y verifica los últimos respaldos de TaskPilot."
    )
    parser.add_argument(
        "--user",
        default=None,
        help="Usuario de PythonAnywhere (por defecto PA_USERNAME o jzamora).",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Token de API de PythonAnywhere (por defecto PA_API_TOKEN).",
    )
    parser.add_argument(
        "--dest",
        default="backups/external",
        help="Carpeta local de destino (por ejemplo una carpeta de OneDrive).",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=8,
        help="Copias locales que se conservan de cada tipo (por defecto 8).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Solo muestra qué archivos se descargarían, sin descargar nada.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.keep < 1:
        parser.error("--keep debe ser al menos 1.")
    try:
        return run(args)
    except BackupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
