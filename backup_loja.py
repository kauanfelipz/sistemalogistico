"""Cópia consistente dos dois bancos da loja, cifrada para uma chave pública GPG."""
import argparse
import os
import re
import sqlite3
import subprocess
import tarfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory, NamedTemporaryFile

from plataforma_loja import pasta_dados
from emissao_fiscal import settings_path


def backup(database, destination, recipient):
    if not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", recipient):
        raise ValueError("Informe a impressão digital completa da chave pública GPG.")
    destination = destination.resolve(strict=True)
    uri = database.resolve().as_uri() + "?mode=ro"
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        with closing(sqlite3.connect(uri, uri=True, timeout=30)) as snapshot:
            catalog = snapshot.execute("SELECT catalog_path FROM loja_catalogo WHERE id=1").fetchone()
            if not catalog:
                raise ValueError("Catálogo da loja sem vínculo.")
            snapshot.execute("ATTACH DATABASE ? AS catalog", (Path(catalog[0]).as_uri() + "?mode=ro",))
            snapshot.execute("BEGIN")
            snapshot.execute("SELECT (SELECT COUNT(*) FROM main.sqlite_schema), (SELECT COUNT(*) FROM catalog.sqlite_schema)").fetchone()
            for schema, filename in (("main", "loja.sqlite3"), ("catalog", "produtos.db")):
                with closing(sqlite3.connect(folder / filename)) as target:
                    snapshot.backup(target, name=schema)
                    if target.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                        raise ValueError("Falha na verificação da cópia do banco.")
                    if schema == "main":
                        with target:
                            target.execute("DELETE FROM account_sessions")
        config = settings_path()
        with tarfile.open(folder / "backup.tar", "w") as archive:
            for filename in ("loja.sqlite3", "produtos.db"):
                archive.add(folder / filename, arcname=filename)
            if config.exists():
                archive.add(config.resolve(), arcname="fiscal.json")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        output = destination / f"loja-{stamp}.tar.gpg"
        with NamedTemporaryFile(dir=destination) as encrypted:
            subprocess.run(["gpg", "--batch", "--trust-model", "always", "--encrypt",
                            "--recipient", recipient, "--output", "-", str(folder / "backup.tar")],
                           stdout=encrypted, check=True)
            os.fsync(encrypted.fileno())
            os.link(encrypted.name, output)
        return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--banco", type=Path, default=pasta_dados() / "loja.sqlite3")
    parser.add_argument("--destino", type=Path, required=True)
    parser.add_argument("--destinatario", required=True)
    args = parser.parse_args()
    try:
        print(backup(args.banco, args.destino, args.destinatario))
    except (ValueError, OSError, sqlite3.Error, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Backup interrompido: {error}\n")
