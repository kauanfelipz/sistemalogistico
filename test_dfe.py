import base64
import gzip
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from lxml import etree

import entradas_fiscais as entradas
import fiscal
import loja


DESTINATION = "11222333000181"
SUPPLIER = "12345678000195"
CFG = {"ambiente": "homologacao", "dfe": {"ambiente": "producao"},
       "emitente": {"cnpj": DESTINATION, "uf": "MG"}}
CREDENTIAL = SimpleNamespace(pfx=b"certificado-sintetico", password="senha-sintetica")
NS = fiscal.NFE[1:-1]


def key(uf="35", issuer=SUPPLIER, model="55"):
    base = f"{uf}2612{issuer}{model}001000000001100123456"
    check = 11 - sum(int(digit) * (2 + offset % 8) for offset, digit in enumerate(reversed(base))) % 11
    return base + str(check if check < 10 else 0)


def summary(access_key):
    return (f'<resNFe xmlns="{NS}"><chNFe>{access_key}</chNFe><CNPJ>{SUPPLIER}</CNPJ>'
            "<xNome>Fornecedor fictício</xNome><dhEmi>2026-12-04T09:00:00-03:00</dhEmi>"
            "<vNF>10.00</vNF><cSitNFe>1</cSitNFe></resNFe>").encode()


def full_note(access_key, destination=DESTINATION, *, aut_xml="", environment="1"):
    issuer = access_key[6:20]
    return (
        f'<nfeProc xmlns="{NS}"><NFe><infNFe Id="NFe{access_key}"><ide><mod>55</mod><nNF>1</nNF>'
        f"<tpAmb>{environment}</tpAmb><dhEmi>2026-12-04T09:00:00-03:00</dhEmi></ide>"
        f"<emit><CNPJ>{issuer}</CNPJ><xNome>Fornecedor fictício</xNome></emit>"
        f"<dest><CNPJ>{destination}</CNPJ></dest>{aut_xml}"
        '<det nItem="1"><prod><cProd>ABC</cProd><xProd>Produto fictício</xProd>'
        "<NCM>85177900</NCM><qCom>1.0000</qCom><uCom>UN</uCom><vProd>10.00</vProd></prod></det>"
        "<total><ICMSTot><vNF>10.00</vNF></ICMSTot></total>"
        f"</infNFe></NFe><protNFe><infProt><tpAmb>{environment}</tpAmb><chNFe>{access_key}</chNFe>"
        "<nProt>135260000000001</nProt><cStat>100</cStat></infProt></protNFe></nfeProc>"
    ).encode()


def doc_zip(xml, schema, nsu=1):
    content = base64.b64encode(gzip.compress(xml)).decode()
    return f'<docZip NSU="{nsu:015d}" schema="{schema}">{content}</docZip>'


def reply(code="138", *, docs=(), last=1, maximum=3, environment="1", reason="Documento(s) localizado(s)"):
    last_tag = "" if last is None else f"<ultNSU>{last:015d}</ultNSU>"
    max_tag = "" if maximum is None else f"<maxNSU>{maximum:015d}</maxNSU>"
    return (
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<retDistDFeInt xmlns="{NS}"><tpAmb>{environment}</tpAmb><cStat>{code}</cStat><xMotivo>{reason}</xMotivo>'
        f'{last_tag}{max_tag}<loteDistDFeInt>{"".join(docs)}</loteDistDFeInt>'
        '</retDistDFeInt></soap:Body></soap:Envelope>'
    ).encode()


class DFeTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="loja-dfe-")
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "loja.sqlite3"
        self.clock = datetime(2026, 12, 22, 9, tzinfo=loja.TZ)
        with loja.connect(self.database) as db:
            db.executescript("BEGIN;\n" + loja.SCHEMA + loja.access.SCHEMA + "\nCOMMIT;")
        self.start_patch(loja, "now", side_effect=lambda: self.clock)
        self.settings = self.start_patch(loja.emissao, "settings", return_value=CFG)
        self.load_certificate = self.start_patch(loja.certificado_fiscal, "load", return_value=CREDENTIAL)
        self.inspect_certificate = self.start_patch(loja.certificado_fiscal, "inspect", return_value={"state": "valido"})
        self.start_patch(requests.Session, "request", side_effect=AssertionError("Rede proibida no teste"))

    def start_patch(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_138_logs_summary_complete_and_event_without_sensitive_data(self):
        access_key = key()
        note = full_note(access_key)
        data = reply(docs=[
            doc_zip(summary(access_key), "resNFe_v1.01.xsd"),
            doc_zip(note, "procNFe_v4.00.xsd", 2),
            doc_zip(f'<resEvento xmlns="{NS}"/>'.encode(), "resEvento_v1.00.xsd", 3),
        ], last=3, maximum=3)
        with self.assertLogs("entradas_fiscais", level="INFO") as log:
            result = entradas.decode_reply(data, DESTINATION, 0)
        self.assertEqual((result.status, result.cursor, result.maximum, result.documents, result.wait),
                         ("138", 3, 3, 3, True))
        self.assertEqual([n["state"] for n in result.notes], ["resumo", "disponivel"])
        self.assertEqual(result.notes[1]["xml"], note)
        records = "\n".join(log.output)
        for value in ("xMotivo=Documento(s) localizado(s)", "ultNSU=000000000000003", "maxNSU=000000000000003",
                      "total_docZip=3", "NSU=000000000000001", "resNFe_v1.01.xsd", "procNFe_v4.00.xsd",
                      "resEvento_v1.00.xsd", f"bytes_descompactados={len(note)}"):
            self.assertIn(value, records)
        for value in (access_key, SUPPLIER, DESTINATION, "Fornecedor fictício", CREDENTIAL.password):
            self.assertNotIn(value, records)

    def test_137_and_656_enforce_persisted_cooldown_on_both_query_types(self):
        for code, cursor in (("137", 0), ("656", 2)):
            with self.subTest(code=code):
                self.clock += timedelta(hours=2)
                content = reply(code, last=cursor, maximum=cursor, reason="Consumo indevido" if code == "656"
                                else "Nenhum documento localizado")
                with patch.object(entradas, "soap_call", return_value=content) as transport:
                    response = loja.sync_supplier_notes(self.database)
                    self.assertIn("SEFAZ " + code, response["message"])
                    self.assertIn("hora", response["message"])
                    self.assertEqual(response["failed"], code == "656")
                    for query in (None, key()):
                        with self.assertRaisesRegex(loja.Problem, "próxima consulta") as error:
                            loja.sync_supplier_notes(self.database, query)
                        self.assertEqual(error.exception.status, 429)
                    transport.assert_called_once()
                with loja.connect(self.database) as db:
                    state = db.execute("SELECT last_nsu,retry_at FROM supplier_sync").fetchone()
                    self.assertEqual(state["last_nsu"], cursor)
                    self.assertGreaterEqual(state["retry_at"], self.clock.timestamp() + 3600)

    def test_cstat_137_by_key_is_explicit_and_does_not_reset_cursor(self):
        with loja.connect(self.database, write=True) as db:
            db.execute("INSERT INTO supplier_sync(destination,last_nsu) VALUES (?,42)", (DESTINATION,))
        with patch.object(entradas, "soap_call", return_value=reply("137", last=None, maximum=None)):
            result = loja.sync_supplier_notes(self.database, key())
        self.assertTrue(result["failed"])
        self.assertEqual(result["ult_nsu"], 42)
        self.assertIn("90 dias", result["message"])

    def test_key_normalization_model_and_request_uf(self):
        with patch.object(entradas, "soap_call", return_value=reply("137", last=None, maximum=None)) as transport:
            for uf in ("35", "41"):
                access_key = key(uf)
                formatted = " . ".join(access_key[i:i + 4] for i in range(0, 44, 4))
                self.assertEqual(entradas.normalize_query_key(formatted), access_key)
                entradas.request_batch(CFG, CREDENTIAL, DESTINATION, 0, access_key=formatted)
                args = transport.call_args.args
                self.assertEqual(args[2], entradas.DISTRIBUTION_URLS["1"])
                self.assertEqual(args[3], "NFeDistribuicaoDFe")
                self.assertEqual(args[5].findtext(f"{fiscal.NFE}consChNFe/{fiscal.NFE}chNFe"), access_key)
                self.assertEqual(args[5].findtext(fiscal.NFE + "cUFAutor"), "31")
                self.assertEqual(args[5].findtext(fiscal.NFE + "tpAmb"), "1")
            with self.assertRaisesRegex(fiscal.FiscalError, "modelo 65"):
                entradas.request_batch(CFG, CREDENTIAL, DESTINATION, 0, access_key=key(model="65"))
            with self.assertRaisesRegex(fiscal.FiscalError, "44 dígitos"):
                entradas.normalize_query_key("1234")
            wrong_check = key()[:-1] + str((int(key()[-1]) + 1) % 10)
            with self.assertRaisesRegex(fiscal.FiscalError, "chave de acesso da NF-e é inválida"):
                entradas.normalize_query_key(wrong_check)
            self.assertEqual(transport.call_count, 2)

    def test_configuration_environment_and_reply_mismatch(self):
        homologation = {"ambiente": "homologacao", "emitente": CFG["emitente"]}
        self.settings.return_value = homologation
        with patch.object(entradas, "soap_call", return_value=reply("137", environment="2")) as transport:
            with self.assertRaisesRegex(loja.Problem, "produção"):
                loja.sync_supplier_notes(self.database)
            transport.assert_not_called()
            entradas.request_batch(homologation, CREDENTIAL, DESTINATION, 0)
            args = transport.call_args.args
            self.assertEqual(args[2], entradas.DISTRIBUTION_URLS["2"])
            self.assertEqual(args[5].findtext(fiscal.NFE + "tpAmb"), "2")
        with self.assertRaisesRegex(fiscal.FiscalError, "tpAmb"):
            entradas.decode_reply(reply("137", environment="2"), DESTINATION, 0)

    def test_idempotence_and_preserve_dist_cursor_after_key_query(self):
        access_key = key()
        full = full_note(access_key)
        first = reply(docs=[doc_zip(summary(access_key), "resNFe_v1.01.xsd"),
                            doc_zip(full, "procNFe_v4.00.xsd", 2)], last=2, maximum=4)
        second = reply(docs=[doc_zip(full.replace(b"Produto", b"Mudado!"), "procNFe_v4.00.xsd", 2)],
                       last=None, maximum=None)
        third = reply("137", last=4, maximum=4)
        with patch.object(entradas, "soap_call", side_effect=[first, second, third]) as transport:
            self.assertEqual(loja.sync_supplier_notes(self.database)["ult_nsu"], 2)
            result = loja.sync_supplier_notes(self.database, access_key)
            self.assertEqual(result["ult_nsu"], 2)
            self.assertEqual(result["note_id"], 1)
            loja.sync_supplier_notes(self.database)
            body = transport.call_args.args[5]
            ns = fiscal.NFE
            self.assertEqual(body.findtext(f"{ns}distNSU/{ns}ultNSU"), "000000000000002")
            self.assertEqual(transport.call_count, 3)
        with loja.connect(self.database) as db:
            note = db.execute("SELECT xml,state FROM supplier_notes").fetchone()
            self.assertEqual(tuple(note), (full, "disponivel"))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM supplier_notes").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM supplier_verified").fetchone()[0], 1)

    def test_bad_doczip_preserves_cursor_and_rejects_doctype(self):
        hostile = b'<!DOCTYPE resNFe [<!ENTITY xx SYSTEM "file:///arquivo-ficticio">]><resNFe>&xx;</resNFe>'
        content = reply(docs=[doc_zip(hostile, "resNFe_v1.01.xsd")])
        with patch.object(entradas, "soap_call", return_value=content):
            result = loja.sync_supplier_notes(self.database)
        self.assertTrue(result["failed"])
        self.assertEqual(result["ult_nsu"], 0)
        self.assertIn("cursor foi preservado", result["message"])
        with self.assertRaisesRegex(fiscal.FiscalError, "DOCTYPE"):
            entradas.decode_reply(hostile, DESTINATION, 0)

    def test_why_key_lookup_fails_is_explicit(self):
        for code, expected in (("632", "90 dias"), ("640", "ator autorizado"), ("252", "Ambiente informado")):
            with self.subTest(code=code), patch.object(entradas, "soap_call", return_value=reply(
                    code, last=None, maximum=None, reason=f"{DESTINATION} {CREDENTIAL.password}")):
                result = loja.sync_supplier_notes(self.database, key())
                self.assertTrue(result["failed"])
                self.assertIn(expected, result["message"])
                self.assertNotIn(DESTINATION, result["message"])
                self.assertNotIn(CREDENTIAL.password, result["message"])

    def test_local_output_reads_saved_record_without_certificate_or_network(self):
        access_key = key("31", DESTINATION)
        receiver = "12345678000195"
        with loja.connect(self.database, write=True) as db:
            db.execute("""INSERT INTO sales(request_key, sold_at, payment, total_cents)
                          VALUES ('teste-saida','2026-12-01','Dinheiro',1000)""")
            fiscal.attach_document(db, "sales", 1, full_note(access_key, receiver))
        with patch.object(entradas, "soap_call") as transport:
            result = loja.sync_supplier_notes(self.database, access_key)
            self.assertEqual(result["download_url"], "/api/sales/1/fiscal/1")
            transport.assert_not_called()
            self.load_certificate.assert_not_called()

    def test_authorized_third_party_xml_does_not_enter_stock(self):
        access_key = key()
        note = full_note(access_key, "12345678000000", aut_xml=f"<autXML><CNPJ>{DESTINATION}</CNPJ></autXML>")
        content = reply(docs=[doc_zip(note, "procNFe_v4.00.xsd")], last=None, maximum=None)
        with patch.object(entradas, "soap_call", return_value=content):
            result = loja.sync_supplier_notes(self.database, access_key)
        self.assertIsNone(result["note_id"])
        self.assertEqual(result["download_xml"], note.decode())
        with loja.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM supplier_notes").fetchone()[0], 0)

    def test_certificate_failure_is_explicit_and_never_calls_sefaz(self):
        self.inspect_certificate.return_value = {"state": "expirado", "message": "O certificado A1 está vencido."}
        with patch.object(entradas, "soap_call") as transport:
            with self.assertRaisesRegex(fiscal.FiscalError, "vencido"):
                loja.sync_supplier_notes(self.database)
            transport.assert_not_called()

    def test_tls_and_network_errors_are_distinct(self):
        for exception, expected in ((requests.exceptions.SSLError("texto sigiloso"), "TLS"),
                                    (requests.ConnectionError("texto sigiloso"), "rede")):
            with self.subTest(exception=type(exception).__name__), patch("requests_pkcs12.Pkcs12Adapter", return_value=Mock()):
                self.start_patch(requests.Session, "post", side_effect=exception)
                with self.assertRaisesRegex(fiscal.FiscalError, expected) as error:
                    entradas.request_batch(CFG, CREDENTIAL, DESTINATION, 0)
                self.assertNotIn("texto sigiloso", str(error.exception))

    def test_science_event_requires_explicit_path_and_is_idempotent(self):
        access_key = key()
        content = reply(docs=[doc_zip(summary(access_key), "resNFe_v1.01.xsd")])
        with patch.object(entradas, "soap_call", return_value=content) as transport, patch.object(
                entradas, "signed_science_event", return_value=Mock()) as sign, patch.object(
                entradas, "send_science_event", return_value="135") as send:
            loja.sync_supplier_notes(self.database)
            sign.assert_not_called()
            send.assert_not_called()
            self.assertIn("registrada", loja.acknowledge_supplier_note(self.database, 1, "teste")["message"])
            self.assertIn("já foi registrada", loja.acknowledge_supplier_note(self.database, 1, "teste")["message"])
            with self.assertRaisesRegex(loja.Problem, "próxima consulta"):
                loja.sync_supplier_notes(self.database, access_key)
            sign.assert_called_once()
            send.assert_called_once()
            transport.assert_called_once()
        with loja.connect(self.database) as db:
            event = db.execute("SELECT action,target,result FROM security_audit").fetchone()
            self.assertEqual(tuple(event), ("POST /api/entradas/ciencia", "1", "registrada 135"))

    def test_ambiguous_science_event_result_does_not_allow_retry(self):
        with loja.connect(self.database, write=True) as db:
            entradas.save_note(db, entradas.read_summary(fiscal.xml_tree(summary(key())), DESTINATION),
                               from_sefaz=True)
        with patch.object(entradas, "signed_science_event", return_value=Mock()), patch.object(
                entradas, "send_science_event", side_effect=fiscal.FiscalError("Falha de rede.", 502)) as send:
            with self.assertRaisesRegex(loja.Problem, "permanece pendente"):
                loja.acknowledge_supplier_note(self.database, 1, "teste")
            with self.assertRaisesRegex(loja.Problem, "sem confirmação local"):
                loja.acknowledge_supplier_note(self.database, 1, "teste")
            send.assert_called_once()

    def test_science_soap_has_stable_inclusive_namespace_context(self):
        access_key = key()
        event_doc = (f'<retEnvEvento xmlns="{NS}"><tpAmb>1</tpAmb><cOrgao>91</cOrgao><cStat>128</cStat>'
                     f'<retEvento><infEvento><tpAmb>1</tpAmb><cOrgao>91</cOrgao><cStat>135</cStat>'
                     f'<chNFe>{access_key}</chNFe><tpEvento>210210</tpEvento><nSeqEvento>1</nSeqEvento>'
                     '</infEvento></retEvento></retEnvEvento>').encode()
        adapter = Mock()
        response = Mock(status_code=200)
        response.iter_content.return_value = [event_doc]
        fake_signer = Mock()
        original = []

        def sign(event, reference):
            info = event[0]
            self.assertEqual(reference, f"ID210210{access_key}01")
            self.assertEqual(info.findtext(fiscal.NFE + "cOrgao"), "91")
            self.assertEqual(info.findtext(fiscal.NFE + "tpEvento"), "210210")
            original.append(etree.tostring(info, method="c14n"))
            return etree.tostring(event, encoding=str)

        fake_signer.return_value.assina_xml2.side_effect = sign
        with patch("erpbrasil.assinatura.certificado.Certificado"), patch(
                "erpbrasil.assinatura.assinatura.Assinatura", fake_signer):
            event = entradas.signed_science_event(CREDENTIAL, DESTINATION, access_key, self.clock)
        with patch("requests_pkcs12.Pkcs12Adapter", return_value=adapter), patch.object(
                requests.Session, "post") as post:
            post.return_value.__enter__.return_value = response
            self.assertEqual(entradas.send_science_event(CFG, CREDENTIAL, event, access_key), "135")
            sent = etree.fromstring(post.call_args.kwargs["data"])
            nested = sent.find(f".//{fiscal.NFE}infEvento")
            self.assertEqual(etree.tostring(nested, method="c14n"), original[0])
            self.assertEqual(post.call_args.args[0], entradas.SCIENCE_URL)


if __name__ == "__main__":
    unittest.main()
