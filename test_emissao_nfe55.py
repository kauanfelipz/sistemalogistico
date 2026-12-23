import io
import json
import unittest
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from lxml import etree

import emissao_fiscal as emissao
import loja
from fiscal import NFE, FiscalError, parse_document
from test_danfe import KEY, authorized_xml


ISSUER = KEY[6:20]
CONFIG = {"ambiente": "homologacao", "emitente": {"cnpj": ISSUER}}


def simulated_xml():
    root = etree.fromstring(authorized_xml(environment="2"))
    note = root.find(NFE + "NFe")
    signature = etree.SubElement(note, emissao.DS + "Signature")
    info = etree.SubElement(signature, emissao.DS + "SignedInfo")
    reference = etree.SubElement(info, emissao.DS + "Reference", URI="#NFe" + KEY)
    etree.SubElement(reference, emissao.DS + "DigestValue").text = "ZGlnZXN0"
    etree.SubElement(signature, emissao.DS + "SignatureValue").text = "bW9jaw=="
    protocol = root.find(NFE + "protNFe")
    etree.SubElement(protocol[0], NFE + "digVal").text = "ZGlnZXN0"
    return etree.tostring(note), protocol


class EmissaoNfe55Tests(unittest.TestCase):
    def start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "loja.sqlite3"
        with loja.connect(self.database) as db:
            db.executescript(loja.SCHEMA + loja.access.SCHEMA)
            db.execute("INSERT INTO sales (request_key,sold_at,payment,total_cents) VALUES ('mock','2026-12-22','Pix',1000)")
        session = self.start_patch(patch("requests.Session")).return_value
        self.http = session.__enter__.return_value.request
        self.start_patch(patch("requests_pkcs12.Pkcs12Adapter"))
        self.start_patch(patch.object(emissao, "settings", return_value=CONFIG))
        self.start_patch(patch.object(emissao, "issuer_cnpj", return_value=ISSUER))
        self.start_patch(patch.object(loja.certificado_fiscal, "load",
                                      return_value=SimpleNamespace(pfx=b"mock", password="mock")))
        self.start_patch(patch.object(loja.certificado_fiscal, "inspect", return_value={"state": "valido"}))
        self.signed, self.protocol = simulated_xml()

    def reply(self, *, consult=False, protocol_env="2", digest="ZGlnZXN0", batch_rejection=None):
        envelope = etree.Element("{" + emissao.SOAP + "}Envelope")
        body = etree.SubElement(envelope, "{" + emissao.SOAP + "}Body")
        reply = etree.SubElement(body, NFE + ("retConsSitNFe" if consult else "retEnviNFe"))
        emissao.fields(reply, tpAmb="2", cStat=batch_rejection or ("100" if consult else "104"))
        if not batch_rejection:
            self.protocol[0].find(NFE + "tpAmb").text = protocol_env
            self.protocol[0].find(NFE + "digVal").text = digest
            reply.append(self.protocol)
        self.http.return_value = Mock(content=etree.tostring(envelope))

    def request(self, method, path, body=b"", *, permissions=("fiscal",), origin="http://localhost:8765",
                content_type="application/xml"):
        handler = loja.Handler.__new__(loja.Handler)
        handler.server = SimpleNamespace(database=self.database, lan=None, allowed_hosts={"localhost:8765"})
        handler.path = path
        handler.command = method
        handler.client_address = ("127.0.0.1", 50000)
        handler.connection = None
        handler.headers = Message()
        handler.headers["Host"] = "localhost:8765"
        handler.headers["Origin"] = origin
        handler.headers["Content-Type"] = content_type
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile = io.BytesIO(body)
        handler.respond = Mock()
        with patch.object(loja.access, "current_user", return_value={"username": "operador", "admin": False,
                                                                     "permissions": permissions}):
            handler.handle_request()
        return handler.respond.call_args.args

    def prepare_native(self):
        config = {
            "ambiente": "homologacao", "emitente": {"cnpj": ISSUER, "razao_social": "Emitente de Teste",
                "logradouro": "Rua de Teste", "numero": "1", "bairro": "Centro", "cep": "39400000",
                "ie": "0000000000000"},
            "nfe": {"serie": 7, "primeiro_numero": 10, "crt": "1", "pis_cst": "49", "cofins_cst": "99"},
            "nfce": {"serie": 7, "primeiro_numero": 1,
                "produtos": {"A": {"origem": "0", "gtin": "SEM GTIN", "unidade": "UN"}}},
        }
        self.start_patch(patch.object(emissao, "settings", return_value=config))
        self.start_patch(patch.object(loja, "now", return_value=loja.datetime(2026, 12, 22, tzinfo=loja.TZ)))
        with loja.connect(self.database) as db:
            loja.fiscal.migrate(db)
            loja.faturamento.migrate_costs(db)
            codes = json.dumps({"ncm":"85423190", "cfop":"5102", "icms_code":"102", "sn_activity":"1"})
            db.execute("INSERT INTO products (id,sku,name,price_cents,stock,fiscal_codes) VALUES (1,'A','Peça',1000,0,?)",
                       (codes,))
            db.execute("""INSERT INTO sale_lines(sale_id,product_id,sku,name,quantity,price_cents,fiscal_codes)
                          VALUES (1,1,'A','Peça',1,1000,?)""", (codes,))
            db.execute("""INSERT INTO fiscal_issues(model,environment,issuer,series,number,origin_id,signed,state,message)
                          VALUES ('65','2',?,7,99,2,x'00','autorizada','fixture')""", (ISSUER,))
        self.start_patch(patch("erpbrasil.assinatura.certificado.Certificado"))
        signer = self.start_patch(patch("erpbrasil.assinatura.assinatura.Assinatura")).return_value

        def sign(xml, reference):
            self.assertEqual(xml.nsmap, {None: NFE[1:-1]})
            info = xml.find(NFE + "infNFe")
            self.assertEqual(info.get("Id"), reference)
            self.assertEqual(info.get("versao"), "4.00")
            signature = etree.SubElement(xml, emissao.DS + "Signature")
            signed_info = etree.SubElement(signature, emissao.DS + "SignedInfo")
            ref = etree.SubElement(signed_info, emissao.DS + "Reference", URI="#" + reference)
            etree.SubElement(ref, emissao.DS + "DigestValue").text = "ZGlnZXN0"
            etree.SubElement(signature, emissao.DS + "SignatureValue").text = "bW9jaw=="
            return etree.tostring(xml, encoding="unicode")

        signer.assina_xml2.side_effect = sign
        return {"dest_doc":"52998224725", "dest_name":"Cliente de Teste", "dest_ind_ie":"9", "dest_ie":"",
                "dest_ibge":"3143302", "dest_city":"Montes Claros", "dest_uf":"MG", "dest_cep":"39400000",
                "dest_street":"Rua de Teste", "dest_number":"1", "dest_district":"Centro", "nature":"Venda de mercadoria",
                "operation":"1", "final_consumer":"1", "presence":"1", "freight":"9", "pix_type":"static"}

    def test_montagem_nativa_autoriza_e_baixa_danfe_sem_retransmitir(self):
        form = self.prepare_native()

        def authorize(*args, **kwargs):
            root = etree.fromstring(kwargs["data"])
            info = root.find(f".//{NFE}infNFe")
            ide = info.find(NFE + "ide")
            self.assertEqual([ide.findtext(NFE + field) for field in ("mod", "tpImp", "serie", "nNF", "tpAmb")],
                             ["55", "1", "7", "10", "2"])
            self.assertEqual(info.findtext(f"{NFE}dest/{NFE}enderDest/{NFE}cMun"), "3143302")
            self.assertEqual(info.findtext(f".//{NFE}PISOutr/{NFE}CST"), "49")
            self.assertEqual(info.findtext(f".//{NFE}COFINSOutr/{NFE}CST"), "99")
            self.assertEqual(info.findtext(f".//{NFE}PISOutr/{NFE}vPIS"), "0.00")
            self.assertEqual(info.findtext(f".//{NFE}COFINSOutr/{NFE}vCOFINS"), "0.00")
            self.protocol[0].find(NFE + "chNFe").text = info.get("Id")[3:]
            self.reply()
            return self.http.return_value

        self.http.side_effect = authorize
        endpoint = "/api/sales/1/fiscal/nfe55/montar?ambiente=2"
        status, raw, _ = self.request("POST", endpoint, json.dumps(form).encode(), content_type="application/json")
        result = json.loads(raw)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["state"], "autorizada")
        self.assertIsNone(result["pdf_error"])
        document_id = result["document_id"]
        with loja.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT number FROM fiscal_issues WHERE model='55'").fetchone()[0], 10)
            key = parse_document(db.execute("SELECT xml FROM fiscal_documents WHERE id=?", (document_id,)).fetchone()[0])["key"]
        path = self.database.parent / "nfe" / "homologacao" / (key + "-nfe.pdf")
        self.assertTrue(path.read_bytes().startswith(b"%PDF-"))
        self.request("POST", endpoint, json.dumps(form).encode(), content_type="application/json")
        self.http.assert_called_once()

    def test_campos_ausentes_bloqueiam_nf_e_antes_de_reservar_numero(self):
        form = self.prepare_native()
        for change, message in (
            ({"dest_ibge": "", "dest_city": "Cidade Inexistente"}, "IBGE"),
            ({"dest_ind_ie": "1"}, "inscrição estadual"),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(FiscalError, message):
                loja.issue_nfe55(self.database, 1, "2", form={**form, **change})
        with loja.connect(self.database, write=True) as db:
            db.execute("UPDATE products SET fiscal_codes=json_remove(fiscal_codes,'$.ncm')")
        with self.assertRaisesRegex(FiscalError, "NCM"):
            loja.issue_nfe55(self.database, 1, "2", form=form)
        with loja.connect(self.database) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM fiscal_issues WHERE model='55'").fetchone())
        self.http.assert_not_called()


    def test_tela_emite_nf_e_entrega_danfe_a4_com_chave(self):
        self.reply()
        endpoint = "/api/sales/1/fiscal/"
        status, raw, _ = self.request("POST", endpoint + "nfe55/emitir?ambiente=2", self.signed)
        self.assertEqual(status, 200)
        result = json.loads(raw)
        self.assertEqual(result["state"], "autorizada")
        self.assertNotIn("pdf_path", result)
        with loja.connect(self.database) as db:
            self.assertEqual(tuple(db.execute("SELECT actor,result FROM security_audit").fetchone()),
                             ("operador", "autorizada"))
        document_id = result["document_id"]
        status, pdf, content_type, name = self.request("GET", f"{endpoint}{document_id}/danfe")
        self.assertEqual((status, content_type, name), (200, "application/pdf", KEY + "-nfe.pdf"))
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertEqual(self.request("GET", f"/api/sales/2/fiscal/{document_id}/danfe")[0], 404)
        self.assertEqual(self.request("GET", f"{endpoint}{document_id}/danfe", permissions=())[0], 403)
        self.http.assert_called_once()

    def test_tela_exige_permissao_fiscal_e_origem_antes_do_envio(self):
        endpoint = "/api/sales/1/fiscal/nfe55/emitir?ambiente=2"
        self.assertEqual(self.request("POST", endpoint, self.signed, permissions=())[0], 403)
        self.assertEqual(self.request("POST", endpoint, self.signed, origin="http://outro.local")[0], 403)
        self.http.assert_not_called()

    def test_danfe_do_xml_autorizado_vinculado_funciona_offline(self):
        root = etree.fromstring(authorized_xml(environment="2"))
        root.replace(root[0], etree.fromstring(self.signed))
        root.replace(root[1], self.protocol)
        with loja.connect(self.database, write=True) as db:
            document = loja.fiscal.attach_document(db, "sales", 1, etree.tostring(root))[0]
        status, pdf, mime, _ = self.request("GET", f"/api/sales/1/fiscal/{document['id']}/danfe")
        self.assertEqual((status, mime), (200, "application/pdf"))
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.http.assert_not_called()

    def test_recusa_xml_com_total_de_outra_venda(self):
        signed = self.signed.replace(b"<vNF>10.00</vNF>", b"<vNF>20.00</vNF>")
        endpoint = "/api/sales/1/fiscal/nfe55/emitir?ambiente=2"
        status, raw, _ = self.request("POST", endpoint, signed)
        self.assertEqual(status, 409)
        self.assertIn("diverge do total", json.loads(raw)["error"])
        self.http.assert_not_called()

    def test_recusa_nf_e_de_entrada_na_venda(self):
        signed = self.signed.replace(b"<tpNF>1</tpNF>", b"<tpNF>0</tpNF>")
        endpoint = "/api/sales/1/fiscal/nfe55/emitir?ambiente=2"
        status, raw, _ = self.request("POST", endpoint, signed)
        self.assertEqual(status, 400)
        self.assertIn("NF-e de saída", json.loads(raw)["error"])
        self.http.assert_not_called()

    def test_emissao_autorizada_grava_nfeproc_e_danfe(self):
        self.reply()
        result = loja.issue_nfe55(self.database, 1, "2", signed=self.signed)
        self.assertEqual(result["state"], "autorizada")
        self.assertIsNone(result["pdf_error"])
        self.assertTrue(Path(result["pdf_path"]).read_bytes().startswith(b"%PDF-"))
        xml = Path(result["xml_path"]).read_bytes()
        self.assertEqual(parse_document(xml)["key"], KEY)
        with loja.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT xml FROM fiscal_documents").fetchone()[0], xml)
            self.assertEqual(db.execute("SELECT signed FROM fiscal_issues").fetchone()[0], self.signed)
            self.assertEqual(db.execute("SELECT result FROM security_audit").fetchone()[0], "autorizada")
        self.http.assert_called_once()
        self.assertTrue(self.http.call_args.args[1].endswith("/nfe2/services/NFeAutorizacao4"))
        request = etree.fromstring(self.http.call_args.kwargs["data"])
        self.assertEqual(request.findtext(f".//{NFE}enviNFe/{NFE}indSinc"), "1")
        self.assertEqual(loja.issue_nfe55(self.database, 1, "2")["xml_path"], result["xml_path"])
        self.http.assert_called_once()

    def test_timeout_nao_reenvia_e_consulta_preserva_xml_se_pdf_falhar(self):
        self.http.side_effect = requests.Timeout()
        self.assertEqual(loja.issue_nfe55(self.database, 1, "2", signed=self.signed)["state"], "pendente")
        with self.assertRaisesRegex(loja.Problem, "já tem envio"):
            loja.issue_nfe55(self.database, 1, "2", signed=self.signed)
        self.http.assert_called_once()
        self.http.side_effect = None
        self.reply(consult=True)
        with patch("brazilfiscalreport.danfe.Danfe", side_effect=ValueError("erro simulado")):
            result = loja.issue_nfe55(self.database, 1, "2")
        self.assertEqual(result["state"], "autorizada")
        self.assertIsNone(result["pdf_path"])
        self.assertIn("DANFE", result["pdf_error"])
        self.assertTrue(Path(result["xml_path"]).is_file())
        self.assertTrue(self.http.call_args.args[1].endswith("/nfe2/services/NFeConsultaProtocolo4"))
        self.assertIsNotNone(loja.issue_nfe55(self.database, 1, "2")["pdf_path"])
        self.assertEqual(self.http.call_count, 2)

    def test_protocolo_de_outro_ambiente_ou_digest_nao_autoriza(self):
        for env, digest in (("1", "ZGlnZXN0"), ("2", "b3V0cm8=")):
            with self.subTest(env=env, digest=digest):
                self.reply(protocol_env=env, digest=digest)
                with self.assertRaises(FiscalError):
                    emissao.send(CONFIG, SimpleNamespace(pfx=b"mock", password="mock"), "55", self.signed, False)

    def test_rejeicao_definitiva_preserva_snapshot_sem_marcar_envio_pendente(self):
        self.protocol[0].find(NFE + "cStat").text = "806"
        self.protocol[0].find(NFE + "xMotivo").text = "Rejeição: detalhe fiscal simulado"
        self.reply()
        result = loja.issue_nfe55(self.database, 1, "2", signed=self.signed)
        self.assertEqual(result["state"], "rejeitada")
        self.assertIn("806", result["message"])
        self.assertNotIn("detalhe fiscal simulado", result["message"])
        with loja.connect(self.database) as db:
            self.assertEqual(tuple(db.execute("SELECT state,signed FROM fiscal_issues").fetchone()),
                             ("rejeitada", self.signed))
            self.assertEqual(db.execute("SELECT result FROM security_audit").fetchone()[0], "rejeitada")

    def test_rejeicao_do_schema_do_lote_sem_protocolo_e_definitiva(self):
        self.reply(batch_rejection="225")
        result = loja.issue_nfe55(self.database, 1, "2", signed=self.signed)
        self.assertEqual(result["state"], "rejeitada")
        self.assertIn("225", result["message"])

    def test_recusa_namespace_prefixado_antes_de_reservar_envio(self):
        root = etree.fromstring(self.signed)
        prefixed = etree.Element(root.tag, nsmap={"nfe": NFE[1:-1]})
        prefixed.extend(list(root))
        with self.assertRaisesRegex(FiscalError, "sem prefixo"):
            loja.issue_nfe55(self.database, 1, "2", signed=etree.tostring(prefixed))
        self.http.assert_not_called()
        with loja.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM fiscal_issues").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
