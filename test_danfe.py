import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import danfe_nfe
from fiscal import FiscalError


KEY = "31261200000000000191550010000000011000000010"


def authorized_xml(*, status="100", environment="1", tp_imp="1", issue_month="12"):
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">
  <NFe><infNFe Id="NFe{KEY}" versao="4.00">
    <ide>
      <cUF>31</cUF><cNF>00000001</cNF><natOp>Venda fictícia</natOp><mod>55</mod>
      <serie>1</serie><nNF>1</nNF><dhEmi>2026-{issue_month}-22T10:00:00-03:00</dhEmi>
      <tpNF>1</tpNF><idDest>1</idDest><cMunFG>3143302</cMunFG>
      <tpImp>{tp_imp}</tpImp><tpEmis>1</tpEmis><cDV>0</cDV><tpAmb>{environment}</tpAmb>
      <finNFe>1</finNFe><indFinal>1</indFinal><indPres>1</indPres><procEmi>0</procEmi><verProc>1</verProc>
    </ide>
    <emit>
      <CNPJ>00000000000191</CNPJ><xNome>Emitente Fictício</xNome>
      <enderEmit><xLgr>Rua Exemplo</xLgr><nro>1</nro><xBairro>Bairro Fictício</xBairro>
      <cMun>3143302</cMun><xMun>Montes Claros</xMun><UF>MG</UF><CEP>39400000</CEP></enderEmit>
      <IE>0000000000000</IE><CRT>1</CRT>
    </emit>
    <dest>
      <CNPJ>11111111000191</CNPJ><xNome>Destinatário Fictício</xNome>
      <enderDest><xLgr>Rua Amostra</xLgr><nro>2</nro><xBairro>Bairro Fictício</xBairro>
      <cMun>3143302</cMun><xMun>Montes Claros</xMun><UF>MG</UF><CEP>39400000</CEP></enderDest>
      <indIEDest>9</indIEDest>
    </dest>
    <det nItem="1">
      <prod><cProd>SIM-1</cProd><cEAN>SEM GTIN</cEAN><xProd>Produto de Teste</xProd><NCM>85423190</NCM>
      <CFOP>5102</CFOP><uCom>UN</uCom><qCom>1.00</qCom><vUnCom>10.00</vUnCom><vProd>10.00</vProd>
      <cEANTrib>SEM GTIN</cEANTrib><uTrib>UN</uTrib><qTrib>1.00</qTrib><vUnTrib>10.00</vUnTrib><indTot>1</indTot></prod>
      <imposto><ICMS><ICMSSN102><orig>0</orig><CSOSN>102</CSOSN></ICMSSN102></ICMS></imposto>
    </det>
    <total><ICMSTot><vBC>0.00</vBC><vICMS>0.00</vICMS><vBCST>0.00</vBCST><vST>0.00</vST>
      <vProd>10.00</vProd><vFrete>0.00</vFrete><vSeg>0.00</vSeg><vDesc>0.00</vDesc><vIPI>0.00</vIPI>
      <vII>0.00</vII><vPIS>0.00</vPIS><vCOFINS>0.00</vCOFINS><vOutro>0.00</vOutro><vNF>10.00</vNF>
    </ICMSTot></total>
    <transp><modFrete>0</modFrete><transporta><CNPJ>22222222000191</CNPJ><xNome>Transportadora Fictícia</xNome>
      <xEnder>Rua Amostra</xEnder><xMun>Montes Claros</xMun><UF>MG</UF></transporta>
      <vol><qVol>1</qVol><esp>Caixa</esp><pesoL>0.100</pesoL><pesoB>0.200</pesoB></vol></transp>
    <pag><detPag><tPag>01</tPag><vPag>10.00</vPag></detPag></pag>
    <infAdic><infCpl>Informação complementar do teste.</infCpl></infAdic>
  </infNFe></NFe>
  <protNFe versao="4.00"><infProt><tpAmb>{environment}</tpAmb><verAplic>MOCK</verAplic><chNFe>{KEY}</chNFe>
    <dhRecbto>2026-{issue_month}-22T10:00:01-03:00</dhRecbto><nProt>131260000000001</nProt>
    <cStat>{status}</cStat><xMotivo>Autorizado o uso da NF-e</xMotivo>
  </infProt></protNFe>
</nfeProc>'''.encode("utf-8")


class DanfeTests(unittest.TestCase):
    def test_nfce_pdf_exige_protocolo_assinatura_e_qr_original(self):
        key = KEY[:20] + "65" + KEY[22:]
        xml = (authorized_xml(environment="2").replace(KEY.encode(), key.encode())
               .replace(b"<mod>55</mod>", b"<mod>65</mod>")
               .replace(b"<tpImp>1</tpImp>", b"<tpImp>4</tpImp>"))
        signature = (f'<Signature xmlns="http://www.w3.org/2000/09/xmldsig#"><SignedInfo>'
                     f'<Reference URI="#NFe{key}"><DigestValue>ZGlnZXN0</DigestValue></Reference>'
                     '</SignedInfo><SignatureValue>bW9jaw==</SignatureValue></Signature>').encode()
        xml = xml.replace(b"</infNFe></NFe>", b"</infNFe><infNFeSupl><qrCode>https://exemplo.invalid/qr</qrCode></infNFeSupl>" + signature + b"</NFe>")
        xml = xml.replace(b"<cStat>100</cStat>", b"<digVal>ZGlnZXN0</digVal><cStat>100</cStat>")
        with patch("brazilfiscalreport.danfce.Danfce") as generator:
            generator.return_value.output.return_value = b"%PDF-exemplo"
            self.assertEqual(danfe_nfe.pdf_bytes(xml, "65"), b"%PDF-exemplo")
            self.assertIn("https://exemplo.invalid/qr", generator.call_args.kwargs["xml"])
            with self.assertRaises(FiscalError):
                danfe_nfe.pdf_bytes(xml.replace(b"<qrCode>https://exemplo.invalid/qr</qrCode>", b""), "65")
            self.assertEqual(danfe_nfe.pdf_bytes(xml.replace(b"<cStat>100</cStat>", b"<cStat>150</cStat>"), "65"), b"%PDF-exemplo")
            with self.assertRaises(FiscalError):
                danfe_nfe.pdf_bytes(xml.replace(b"<cStat>100</cStat>", b"<cStat>110</cStat>"), "65")
            with self.assertRaises(FiscalError):
                danfe_nfe.pdf_bytes(xml.replace(b"<digVal>ZGlnZXN0</digVal>", b"<digVal>b3V0cm8=</digVal>"), "65")

    def assert_a4_portrait(self, path):
        data = path.read_bytes()
        self.assertTrue(data.startswith(b"%PDF-"))
        self.assertGreater(len(data), 1000)
        width, height = map(float, re.search(br"/MediaBox\s*\[0\s+0\s+([\d.]+)\s+([\d.]+)\]", data).groups())
        self.assertAlmostEqual(width * 25.4 / 72, 210, places=1)
        self.assertAlmostEqual(height * 25.4 / 72, 297, places=1)

    def test_danfe_a4_em_ambos_os_leiautes_e_regeneracao(self):
        for month in ("11", "12"):
            with self.subTest(month=month), TemporaryDirectory() as directory:
                xml = authorized_xml(issue_month=month)
                saved = danfe_nfe.export_authorized(xml, directory)
                self.assertIsNone(saved["pdf_error"])
                xml_path = Path(saved["xml_path"])
                pdf_path = Path(saved["pdf_path"])
                self.assertEqual(xml_path.read_bytes(), xml)
                self.assertEqual(pdf_path.name, KEY + "-nfe.pdf")
                self.assert_a4_portrait(pdf_path)
                pdf_path.unlink()
                self.assertEqual(danfe_nfe.regenerate(xml_path), pdf_path)
                self.assert_a4_portrait(pdf_path)

    def test_pdf_falhou_xml_preservado_e_regeneracao(self):
        with TemporaryDirectory() as directory:
            xml = authorized_xml(environment="2")
            output_dir = Path(directory) / "nfe"
            with patch("brazilfiscalreport.danfe.Danfe", side_effect=RuntimeError("detalhe privado")):
                saved = danfe_nfe.export_authorized(xml, output_dir)
            self.assertIn("DANFE", saved["pdf_error"])
            self.assertNotIn("detalhe privado", saved["pdf_error"])
            self.assertIsNone(saved["pdf_path"])
            xml_path = Path(saved["xml_path"])
            self.assertEqual(xml_path.parent.name, "homologacao")
            if os.name == "posix":
                for folder in (output_dir, xml_path.parent):
                    self.assertEqual(folder.stat().st_mode & 0o077, 0)
            self.assertEqual(xml_path.read_bytes(), xml)
            self.assert_a4_portrait(danfe_nfe.regenerate(xml_path))

    def test_autorizacao_tardia_preserva_xml_sem_danfe(self):
        with TemporaryDirectory() as directory:
            xml = authorized_xml(status="150")
            saved = danfe_nfe.export_authorized(xml, directory)
            self.assertEqual(Path(saved["xml_path"]).read_bytes(), xml)
            self.assertIn("cStat 100", saved["pdf_error"])
            self.assertIsNone(saved["pdf_path"])

    def test_chave_alfanumerica_preserva_xml_sem_danfe_code_128c(self):
        with TemporaryDirectory() as directory:
            key = KEY[:6] + "A" + KEY[7:]
            xml = authorized_xml().replace(KEY.encode(), key.encode())
            saved = danfe_nfe.export_authorized(xml, directory)
            xml_path = Path(saved["xml_path"])
            self.assertEqual(xml_path.read_bytes(), xml)
            self.assertIsNone(saved["pdf_path"])
            self.assertIn("Code 128C", saved["pdf_error"])
            with self.assertRaisesRegex(FiscalError, "Code 128C"):
                danfe_nfe.regenerate(xml_path)

    def test_nao_sobrescreve_xml_da_mesma_chave_e_ambiente(self):
        with TemporaryDirectory() as directory:
            xml = authorized_xml(tp_imp="2")
            saved = danfe_nfe.export_authorized(xml, directory)
            self.assertIn("tpImp 1", saved["pdf_error"])
            self.assertEqual(danfe_nfe.export_authorized(xml, directory), saved)
            with self.assertRaisesRegex(FiscalError, "XML diferente"):
                danfe_nfe.export_authorized(authorized_xml(), directory)
            self.assertEqual(Path(saved["xml_path"]).read_bytes(), xml)

    def test_rejeita_nota_sem_autorizacao_e_doctype(self):
        with TemporaryDirectory() as directory:
            invalid = (authorized_xml(status="539"),
                       authorized_xml().replace(b"<nfeProc ", b"<!DOCTYPE nfeProc><nfeProc ", 1))
            for xml in invalid:
                with self.assertRaises(FiscalError):
                    danfe_nfe.export_authorized(xml, directory)
            self.assertFalse(list(Path(directory).iterdir()))
