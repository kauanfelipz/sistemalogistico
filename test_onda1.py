import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import assistente_os
import loja
from armazenamento_loja import criar_catalogo_local, initialize_catalog


class Onda1Test(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="loja-onda1-")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.original = self.folder / "original"
        self.original.mkdir()
        self.database = self.original / "loja.sqlite3"
        self.catalog = self.original / "produtos.db"
        settings = patch.dict("os.environ", {"LOJA_FISCAL_CONFIG": str(self.folder / "fiscal-de-teste.json")})
        settings.start()
        self.addCleanup(settings.stop)
        criar_catalogo_local(self.catalog)
        with loja.connect(self.catalog, write=True) as db:
            db.execute("""INSERT INTO produtos(nome,descricao,condicao,preco,estoque)
                          VALUES ('Adaptador','Adaptador de teste','novo',5,0)""")
        with loja.connect(self.database) as db:
            db.executescript(loja.SCHEMA + loja.access.SCHEMA)
            loja.faturamento.migrate_costs(db)
            loja.fiscal.migrate(db)
        with loja.connect(self.database, catalog=self.catalog) as db:
            initialize_catalog(db)

    def test_limite_estoque_migracao_e_cadastro(self):
        with loja.connect(self.database, catalog=self.catalog) as db:
            initialize_catalog(db)  # Reaplicação não perde dados e mantém a migração idempotente.
            self.assertIsNone(loja.product(db, 1)["stock_minimum"])
        with loja.connect(self.database, write=True, catalog=self.catalog) as db:
            data = {"sku": "TESTE", "name": "Produto fictício", "description": "Teste",
                    "condition": "novo", "price_cents": 500, "stock": 4, "stock_minimum": 5}
            item = loja.save_product(db, data)
            self.assertEqual(item["stock_minimum"], 5)
            data.update(revision=item["revision"], stock=2)
            data.pop("stock_minimum")
            item = loja.save_product(db, data, item["id"])
            self.assertEqual((item["stock"], item["stock_minimum"]), (2, 5))
            data.update(revision=item["revision"], stock_minimum=None)
            self.assertIsNone(loja.save_product(db, data, item["id"])["stock_minimum"])
            for schema in ("main", "catalog"):
                self.assertEqual(db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0], "delete")

    def receipt_request(self, response_error=None):
        handler = loja.Handler.__new__(loja.Handler)
        handler.server = SimpleNamespace(database=self.database, catalog_database=self.catalog,
                                         lan=None, allowed_hosts={"localhost:8765"})
        handler.path = "/api/entradas/receber"
        handler.command = "POST"
        handler.client_address = ("127.0.0.1", 50000)
        handler.connection = None
        handler.headers = Message()
        handler.headers["Host"] = "localhost:8765"
        handler.headers["Content-Type"] = "application/json"
        payload = json.dumps({"request_key": "entrada-teste", "supplier": "Fornecedor de teste",
                              "received_on": "2026-01-01", "lines": [{"product_id": 1, "quantity": 10}]}).encode()
        handler.headers["Content-Length"] = str(len(payload))
        handler.rfile = io.BytesIO(payload)
        handler.respond = Mock(side_effect=response_error)
        user = {"username": "operador", "admin": False, "permissions": ["fiscal"]}
        with patch.object(loja.access, "current_user", return_value=user):
            handler.handle_request()
        status, body, _ = handler.respond.call_args.args
        self.assertEqual(status, 201)
        return json.loads(body)

    def test_entrada_repetida_depois_de_perder_resposta(self):
        with self.assertRaises(BrokenPipeError):
            self.receipt_request(BrokenPipeError("resposta perdida após o commit"))
        self.assertEqual(self.receipt_request(), {"id": 1, "already_received": True})
        with loja.connect(self.database, catalog=self.catalog) as db:
            self.assertEqual(db.execute("SELECT estoque FROM catalog.produtos").fetchone()[0], 10)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM stock_receipts").fetchone()[0], 1)
            audit = db.execute("SELECT actor, action, target, result FROM security_audit").fetchall()
            self.assertEqual(list(map(tuple, audit)), [("operador", "POST /api/entradas/receber", "1", "concluída")])
            self.assertEqual(loja.dispatch(db, "GET", "/api/entradas/recebimentos/pendente",
                                           {"request_key": ["entrada-teste"]}, {}), {"id": 1})
            for schema in ("main", "catalog"):
                self.assertEqual(db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0], "delete")

    def test_falha_na_auditoria_reverte_recebimento_e_estoque(self):
        with loja.connect(self.database, write=True) as db:
            db.execute("""CREATE TRIGGER teste_auditoria BEFORE INSERT ON security_audit
                          BEGIN SELECT RAISE(ABORT, 'falha simulada'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "falha simulada"):
            self.receipt_request()
        with loja.connect(self.database, catalog=self.catalog) as db:
            self.assertEqual(db.execute("SELECT estoque FROM catalog.produtos").fetchone()[0], 0)
            for table in ("stock_receipts", "stock_receipt_items", "security_audit"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_revinculacao_explicita_preserva_venda_e_estoque(self):
        with loja.connect(self.database, write=True, catalog=self.catalog) as db:
            db.execute("UPDATE catalog.produtos SET estoque=10")
            sale = loja.register_sale(db, {"request_key": "venda-teste", "payment": "Dinheiro",
                                           "lines": [{"product_id": 1, "quantity": 2, "price_cents": 500}]})
        restored = self.folder / "cópia restaurada"
        restored.mkdir()
        new_database = restored / self.database.name
        new_catalog = restored / self.catalog.name
        shutil.copy2(self.database, new_database)
        shutil.copy2(self.catalog, new_catalog)
        self.original.rename(self.folder / "original guardado")

        with loja.connect(new_database, catalog=new_catalog) as db:
            with self.assertRaisesRegex(ValueError, "vinculada a outro catálogo"):
                initialize_catalog(db)
        command = [sys.executable, "-B", str(loja.ROOT / "backup_loja.py"), "--banco", str(new_database),
                   "--catalog-database", str(new_catalog)]
        refused = subprocess.run(command, capture_output=True)
        self.assertEqual(refused.returncode, 2)
        relinked = subprocess.run([*command, "--revincular-catalogo"], capture_output=True, encoding="utf-8",
                                  env={**os.environ, "PYTHONIOENCODING": "utf-8"}, check=True)
        self.assertIn(str(self.catalog), relinked.stdout)
        self.assertIn(str(new_catalog), relinked.stdout)
        with loja.connect(new_database, catalog=new_catalog) as db:
            initialize_catalog(db)
            self.assertEqual(loja.sale(db, sale["id"])["total_cents"], 1000)
            self.assertEqual(db.execute("SELECT estoque FROM catalog.produtos").fetchone()[0], 8)
            audit = db.execute("SELECT action, target, result FROM security_audit").fetchone()
            self.assertEqual(tuple(audit), ("Revincular catálogo", f"{self.catalog}\n{new_catalog}", "concluída"))

    def test_gemini_envia_somente_texto_revisado_sem_telefone(self):
        with loja.connect(self.database, write=True) as db:
            db.execute("""INSERT INTO orders(request_key,customer,phone,equipment,received_on,condition_notes)
                          VALUES ('os-teste','Cliente fictício','','Inversor','2026-01-01','')""")
        telephone = "(00) 91234-5678"
        email = "cliente@example.test"
        test_password = "valor-ficticio-para-teste"
        notes = {"brief": f"Revisar placa. Contato {telephone}.", "brand": "Exemplo", "model": "X1",
                 "findings": f"E-mail: {email}; senha={test_password}"}
        gemini = ("gemini-teste", "credencial-ficticia")
        with patch.object(assistente_os, "build_opener") as build:
            preview = loja.draft_order(self.database, 1, notes, gemini)["preview"]
            self.assertEqual(preview["equipment"], "Inversor")
            self.assertNotIn(telephone, preview["brief"])
            self.assertNotIn(email, preview["findings"])
            self.assertNotIn(test_password, preview["findings"])
            edited = {**preview, "brief": f"Inspecionar conexões e placa. {telephone}"}
            confirmed = loja.draft_order(self.database, 1, {**edited, "send": True}, gemini)["preview"]
            build.assert_not_called()

            draft = {"diagnosis": "Diagnóstico fictício", "work_needed": "Inspecionar placa"}
            response = {"candidates": [{"finishReason": "STOP",
                                        "content": {"parts": [{"text": json.dumps(draft)}]}}]}
            transport = build.return_value.open
            transport.return_value.__enter__.return_value.read.return_value = json.dumps(response).encode()
            self.assertEqual(loja.draft_order(self.database, 1, {**confirmed, "send": True}, gemini), draft)
            transport.assert_called_once()
            body = json.loads(transport.call_args.args[0].data)
            outbound = body["contents"][0]["parts"][0]["text"]
            self.assertNotIn(telephone, outbound)
            self.assertNotIn(email, outbound)
            self.assertNotIn(test_password, outbound)
            self.assertEqual(json.loads(outbound)["serviço solicitado"], "Inspecionar conexões e placa. [***]")
