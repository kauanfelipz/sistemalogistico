"""Adaptador do Secret Service do desktop Linux, executado pelo Python do sistema."""
import sys

import gi
gi.require_version("Secret", "1")
from gi.repository import Secret


def main():
    action, identifier = sys.argv[1:]
    schema = Secret.Schema.new("br.loja.CertificadoA1", Secret.SchemaFlags.NONE,
                               {"id": Secret.SchemaAttributeType.STRING})
    attrs = {"id": identifier}
    if action == "guardar":
        password = sys.stdin.buffer.read().decode("utf-8")
        if not Secret.password_store_sync(schema, attrs, Secret.COLLECTION_DEFAULT,
                                          "Certificado fiscal da loja", password, None):
            return 1
    elif action == "ler":
        password = Secret.password_lookup_sync(schema, attrs, None)
        if password is None:
            return 1
        sys.stdout.buffer.write(password.encode("utf-8"))
    elif action == "remover":
        Secret.password_clear_sync(schema, attrs, None)
    else:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
