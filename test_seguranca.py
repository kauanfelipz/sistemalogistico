"""Regressões de autorização, origem do XML e migração do A1."""
import base64
import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import acesso_rede as access
import certificado_fiscal as certificado
import entradas_fiscais as entradas
import loja


class SegurancaTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(access.SCHEMA + entradas.SCHEMA)

    def test_desativar_e_redefinir_invalidam_sessoes(self):
        loja.add_account(self.db, "operador", "senha-antiga")
        cookie = access.login(self.db, "operador", "senha-antiga").split(";")[0]

        def update(action, **values):
            loja.manage_accounts(self.db, "PUT", {"id": 1, "action": action, **values})

        update("disable")
        self.assertIsNone(access.current_user(self.db, cookie))
        self.assertIsNone(access.login(self.db, "operador", "senha-antiga"))
        update("enable")
        self.assertIsNone(access.current_user(self.db, cookie))
        cookie = access.login(self.db, "operador", "senha-antiga").split(";")[0]
        update("password", password="nova-senha")
        self.assertIsNone(access.current_user(self.db, cookie))
        self.assertIsNone(access.login(self.db, "operador", "senha-antiga"))
        self.assertIsNotNone(access.login(self.db, "operador", "nova-senha"))

    def test_xml_oficial_substitui_importado(self):
        note = dict(access_key="teste", destination="loja", number="1", supplier="Empresa",
                    supplier_doc="fornecedor", issued_on="2026-12-21", amount_cents=100,
                    state="disponivel", xml=b"importado", items="[]")
        identifier = entradas.save_note(self.db, note)

        def detail():
            return entradas.note_detail(self.db, "loja", identifier)

        self.assertFalse(detail()["verified"])
        entradas.save_note(self.db, {**note, "state": "resumo", "xml": None}, from_sefaz=True)
        self.assertFalse(detail()["verified"])
        entradas.save_note(self.db, {**note, "xml": b"oficial"}, from_sefaz=True)
        entradas.save_note(self.db, note)
        self.assertTrue(detail()["verified"])
        self.assertEqual(detail()["xml"], b"oficial")

    def test_migracao_preserva_credencial_se_cofre_indisponivel(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "loja"
            path = certificado.credential_path(db)
            original = json.dumps({"password": "senha-teste", "pfx": base64.b64encode(b"teste").decode()})
            path.write_text(original)
            with patch.object(certificado, "vault", side_effect=certificado.FiscalError("Cofre fechado")):
                with self.assertRaises(certificado.FiscalError):
                    certificado.migrate(db)
            self.assertEqual(path.read_text(), original)
