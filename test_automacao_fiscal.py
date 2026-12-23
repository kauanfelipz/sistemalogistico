"""Testes locais (sem rede real) de CEP/IBGE, automação SEFAZ, Perfis Tributários e unificação fiscal de produtos."""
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

import cep_ibge
import configuracao_fiscal
import emissao_fiscal as emissao
import entradas_fiscais as entradas
import fiscal
import loja
from armazenamento_loja import criar_catalogo_local, initialize_catalog
from fiscal import NFE, FiscalError
from test_danfe import KEY


ISSUER_CNPJ = KEY[6:20]


def _mock_response(status_code=200, payload=None):
    resp = Mock()
    resp.status_code = status_code
    raw = json.dumps(payload).encode("utf-8") if payload is not None else b""
    resp.iter_content.return_value = [raw] if raw else []
    resp.__enter__ = Mock(return_value=resp)
    resp.__exit__ = Mock(return_value=False)
    return resp


def _mock_signer(xml, reference):
    signature = etree.SubElement(xml, emissao.DS + "Signature")
    signed_info = etree.SubElement(signature, emissao.DS + "SignedInfo")
    ref = etree.SubElement(signed_info, emissao.DS + "Reference", URI="#" + reference)
    etree.SubElement(ref, emissao.DS + "DigestValue").text = "ZGlnZXN0"
    etree.SubElement(signature, emissao.DS + "SignatureValue").text = "bW9jaw=="
    return etree.tostring(xml, encoding="unicode")


class CepIbgeTests(unittest.TestCase):
    def setUp(self):
        cep_ibge.limpar_cache_cep()

    def test_validacao_estrita_rejeita_ssrf_e_formatos_invalidos(self):
        for bad in ("39400-000", "3940000", "394000001", "http://evil", "../../etc", "3940abcd", ""):
            with self.subTest(cep=bad), self.assertRaises(FiscalError) as ctx:
                cep_ibge.buscar_cep(bad)
            self.assertEqual(ctx.exception.status, 400)

    def test_viacep_cache_e_privacidade_da_url(self):
        with patch("requests.get", return_value=_mock_response(200, {
            "cep": "39400-000",
            "logradouro": "Rua Marechal Deodoro",
            "bairro": "Centro",
            "localidade": "Montes Claros",
            "uf": "MG",
            "ibge": "3143302",
        })) as get:
            first = cep_ibge.buscar_cep("39400000")
            second = cep_ibge.buscar_cep("39400000")
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args.args[0], "https://viacep.com.br/ws/39400000/json/")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(first["ibge"], "3143302")
        self.assertEqual(first["fonte"], "viacep")
        self.assertEqual(second["fonte"], "cache")

    def test_fallback_viacep_para_brasilapi_e_ibge_offline(self):
        def fake_get(url, **kwargs):
            if "viacep.com.br" in url:
                raise requests.Timeout("timeout simulado")
            self.assertEqual(url, "https://brasilapi.com.br/api/cep/v2/01001000")
            return _mock_response(200, {
                "cep": "01001000",
                "state": "SP",
                "city": "Sao Paulo",
                "neighborhood": "Se",
                "street": "Praca da Se",
            })

        with patch("requests.get", side_effect=fake_get):
            result = cep_ibge.buscar_cep("01001000")
        self.assertEqual(result["fonte"], "brasilapi")
        self.assertEqual(result["uf"], "SP")
        self.assertEqual(result["ibge"], "3550308")
        self.assertEqual(result["municipio"], "São Paulo")

    def test_offline_retorna_503_e_nao_encontrado_retorna_404(self):
        with patch("requests.get", side_effect=requests.ConnectionError("sem rede")):
            with self.assertRaises(FiscalError) as ctx:
                cep_ibge.buscar_cep("39400000")
            self.assertEqual(ctx.exception.status, 503)
        with patch("requests.get", side_effect=[
            _mock_response(200, {"erro": True}),
            _mock_response(404),
        ]):
            with self.assertRaises(FiscalError) as ctx:
                cep_ibge.buscar_cep("99999999")
            self.assertEqual(ctx.exception.status, 404)

    def test_redirect_rejeitado_e_fallback_brasilapi(self):
        with patch("requests.get", side_effect=[
            _mock_response(302),
            _mock_response(200, {"state": "MG", "city": "Montes Claros", "neighborhood": "Centro", "street": "Rua A"}),
        ]):
            result = cep_ibge.buscar_cep("39400001")
        self.assertEqual(result["fonte"], "brasilapi")
        self.assertEqual(result["ibge"], "3143302")

    def test_resolver_offline_com_e_sem_acento_e_validacao_dv_uf(self):
        self.assertEqual(cep_ibge.resolver_municipio_ibge("sp", "sao paulo")["ibge"], "3550308")
        self.assertEqual(cep_ibge.resolver_municipio_ibge("MG", "Montes Claros")["ibge"], "3143302")
        self.assertEqual(cep_ibge.resolver_municipio_ibge("MG", "conego marinho")["ibge"], "3117836")
        self.assertIsNone(cep_ibge.resolver_municipio_ibge("MG", "Cidade Inexistente"))
        # Prefixo incompatível com UF
        with self.assertRaisesRegex(FiscalError, "UF"):
            cep_ibge.validar_codigo_ibge("3550308", "MG")
        # Dígito verificador inválido
        with self.assertRaisesRegex(FiscalError, "verificador"):
            cep_ibge.validar_codigo_ibge("3143303", "MG")
        # Formato inválido
        with self.assertRaises(FiscalError):
            cep_ibge.validar_codigo_ibge("314330", "MG")

    def test_endpoint_cep_exige_autenticacao(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db_path = Path(temp.name) / "loja.sqlite3"
        with loja.connect(db_path) as db:
            db.executescript(loja.SCHEMA + loja.access.SCHEMA)
        handler = loja.Handler.__new__(loja.Handler)
        handler.server = SimpleNamespace(database=db_path, lan=None, allowed_hosts={"localhost:8765"})
        handler.path = "/api/cep/39400000"
        handler.command = "GET"
        handler.client_address = ("127.0.0.1", 50000)
        handler.connection = None
        handler.headers = Message()
        handler.headers["Host"] = "localhost:8765"
        handler.respond = Mock()
        with patch.object(loja.access, "current_user", return_value=None):
            handler.handle_request()
        self.assertEqual(handler.respond.call_args.args[0], 401)

    def test_rate_limit_por_usuario_retorna_429(self):
        with patch("requests.get", return_value=_mock_response(200, {
            "logradouro": "Rua A", "bairro": "Centro", "localidade": "Montes Claros",
            "uf": "MG", "ibge": "3143302",
        })):
            for _ in range(cep_ibge.RATE_LIMIT_MAX):
                cep_ibge.buscar_cep("39400000", actor="operador1")
            with self.assertRaises(FiscalError) as ctx:
                cep_ibge.buscar_cep("39400000", actor="operador1")
            self.assertEqual(ctx.exception.status, 429)
            # Outro usuário mantém sua própria cota.
            self.assertEqual(cep_ibge.buscar_cep("39400000", actor="operador2")["ibge"], "3143302")

    def test_deduplicacao_in_flight_e_circuit_breaker(self):
        import threading

        started = threading.Event()
        release = threading.Event()

        def slow_get(url, **kwargs):
            started.set()
            release.wait(timeout=2)
            return _mock_response(200, {
                "logradouro": "Rua B", "bairro": "Centro", "localidade": "Montes Claros",
                "uf": "MG", "ibge": "3143302",
            })

        results = []
        errors = []
        with patch("requests.get", side_effect=slow_get) as get:
            def worker(actor):
                try:
                    results.append(cep_ibge.buscar_cep("39400002", actor=actor))
                except Exception as exc:
                    errors.append(exc)

            t1 = threading.Thread(target=worker, args=("u1",))
            t2 = threading.Thread(target=worker, args=("u2",))
            t1.start()
            self.assertTrue(started.wait(timeout=2))
            t2.start()
            threading.Event().wait(0.05)
            release.set()
            t1.join(timeout=2)
            t2.join(timeout=2)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(get.call_count, 1)

        # Circuit breaker abre após falhas consecutivas e falha rápido sem novas chamadas de rede.
        with patch("requests.get", side_effect=requests.ConnectionError("offline")) as get:
            for i in range(cep_ibge.CIRCUIT_FAILURE_THRESHOLD):
                with self.assertRaises(FiscalError) as ctx:
                    cep_ibge.buscar_cep(f"3940010{i}", actor="cb")
                self.assertEqual(ctx.exception.status, 503)
            calls_before = get.call_count
            with self.assertRaises(FiscalError) as ctx:
                cep_ibge.buscar_cep("39400999", actor="cb")
            self.assertEqual(ctx.exception.status, 503)
            self.assertEqual(get.call_count, calls_before)

    def test_payload_malformado_sem_coercao_silenciosa(self):
        with patch("requests.get", side_effect=[
            _mock_response(200, {"logradouro": {"ruim": 1}, "bairro": "Centro", "localidade": "Montes Claros", "uf": "MG", "ibge": "3143302"}),
            _mock_response(200, {"street": "Rua Segura", "neighborhood": "Centro", "city": "Montes Claros", "state": "MG"}),
        ]):
            result = cep_ibge.buscar_cep("39400003", actor="u1")
        self.assertEqual(result["fonte"], "brasilapi")
        self.assertEqual(result["logradouro"], "Rua Segura")

        with patch("requests.get", return_value=_mock_response(200, {
            "logradouro": ["x"], "bairro": "Centro", "localidade": "Montes Claros", "uf": "MG", "ibge": "3143302",
        })):
            with self.assertRaises(FiscalError) as ctx:
                cep_ibge.buscar_cep("39400004", actor="u1")
            self.assertEqual(ctx.exception.status, 503)

    def test_ibge_vazio_nao_e_cacheado_e_404_viacep_tenta_brasilapi(self):
        with patch("requests.get", side_effect=[
            _mock_response(200, {"logradouro": "Rua X", "bairro": "Centro", "localidade": "Vila Desconhecida", "uf": "MG", "ibge": ""}),
            _mock_response(200, {"logradouro": "Rua X", "bairro": "Centro", "localidade": "Montes Claros", "uf": "MG", "ibge": "3143302"}),
        ]) as get:
            r1 = cep_ibge.buscar_cep("39400005", actor="u1")
            r2 = cep_ibge.buscar_cep("39400005", actor="u1")
        self.assertEqual(r1["ibge"], "")
        self.assertEqual(r2["ibge"], "3143302")
        self.assertEqual(get.call_count, 2)

        with patch("requests.get", side_effect=[
            _mock_response(404),
            _mock_response(200, {"street": "Rua Nova", "neighborhood": "Centro", "city": "Montes Claros", "state": "MG"}),
        ]) as get:
            r3 = cep_ibge.buscar_cep("39400006", actor="u1")
        self.assertEqual(r3["fonte"], "brasilapi")
        self.assertEqual(r3["ibge"], "3143302")
        self.assertEqual(get.call_count, 2)

    def test_ibge_resolver_rejeita_entrada_longa(self):
        self.assertIsNone(cep_ibge.resolver_municipio_ibge("MGG", "Montes Claros"))
        self.assertIsNone(cep_ibge.resolver_municipio_ibge("MG", "A" * 101))
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db_path = Path(temp.name) / "loja.sqlite3"
        with loja.connect(db_path) as db:
            db.executescript(loja.SCHEMA + loja.access.SCHEMA)
        handler = loja.Handler.__new__(loja.Handler)
        handler.server = SimpleNamespace(database=db_path, lan=None, allowed_hosts={"localhost:8765"})
        handler.path = "/api/ibge/resolver?uf=MG&municipio=" + ("A" * 120)
        handler.command = "GET"
        handler.client_address = ("127.0.0.1", 50000)
        handler.connection = None
        handler.headers = Message()
        handler.headers["Host"] = "localhost:8765"
        handler.respond = Mock()
        with patch.object(loja.access, "current_user", return_value={"username": "op", "admin": False, "permissions": []}):
            handler.handle_request()
        self.assertEqual(handler.respond.call_args.args[0], 400)


class AutomacaoSefazPerfisTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cfg_path = Path(self.temp.name) / "fiscal.json"
        self.cfg = {
            "ambiente": "homologacao",
            "emitente": {
                "cnpj": ISSUER_CNPJ,
                "razao_social": "Over System Teste",
                "logradouro": "Rua Marechal Deodoro",
                "numero": "375",
                "bairro": "Centro",
                "municipio": "Montes Claros",
                "uf": "MG",
                "ibge": "3143302",
                "cep": "39400000",
                "ie": "0000000000000",
            },
            "perfis_tributarios": [
                {
                    "id": "mercadoria-normal",
                    "nome": "Mercadoria normal",
                    "tipo": "mercadoria",
                    "cfop_interno": "5102",
                    "cfop_interestadual": "6102",
                    "icms_code": "102",
                    "pis_cst": "49",
                    "cofins_cst": "99",
                    "sn_activity": "1",
                },
                {
                    "id": "st-monofasico",
                    "nome": "Substituição tributária / Monofásico",
                    "tipo": "mercadoria",
                    "cfop_interno": "5405",
                    "cfop_interestadual": "6404",
                    "icms_code": "500",
                    "pis_cst": "04",
                    "cofins_cst": "06",
                    "sn_activity": "1",
                },
            ],
            "nfe": {"serie": 1, "primeiro_numero": 1, "crt": "1"},
            "nfce": {"serie": 1, "primeiro_numero": 1},
        }
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.cred = SimpleNamespace(pfx=b"mock", password="mock")
        self.ts = loja.datetime(2026, 12, 23, 10, 30, 0, tzinfo=loja.TZ)

    def _build_xml(self, *, sale_lines, model, form, payment="Dinheiro", total_cents=1000):
        sale = {"lines": sale_lines, "total_cents": total_cents, "payment": payment}
        with patch("erpbrasil.assinatura.certificado.Certificado"), \
             patch("erpbrasil.assinatura.assinatura.Assinatura") as signer:
            signer.return_value.assina_xml2.side_effect = _mock_signer
            raw = emissao.goods_xml(self.cfg, self.cred, sale, form, 1, 1, self.ts, model=model)
        return etree.fromstring(raw)

    def test_xml_nfce_e_nfe_campos_automaticos_e_perfis_por_uf(self):
        line_normal = {
            "sku": "Z60",
            "name": "Cabo HDMI",
            "quantity": 2,
            "price_cents": 500,
            "discount_cents": 0,
            "fiscal_codes": {"ncm": "85444200"},
            "tax_profile": "mercadoria-normal",
            "origem": "0",
            "gtin": "SEM GTIN",
            "unidade_comercial": "UN",
            "cest": "",
        }
        # NFC-e 65
        nfce = self._build_xml(sale_lines=[line_normal], model="65", form={})
        ide = nfce.find(f"{NFE}infNFe/{NFE}ide")
        self.assertEqual([ide.findtext(NFE + k) for k in ("tpImp", "tpEmis", "procEmi", "finNFe", "idDest", "indFinal", "indPres", "cUF", "cMunFG")],
                         ["4", "1", "0", "1", "1", "1", "1", "31", "3143302"])
        self.assertEqual(ide.findtext(NFE + "verProc"), "Loja-1.0")
        self.assertEqual(nfce.findtext(f"{NFE}infNFe/{NFE}emit/{NFE}enderEmit/{NFE}cPais"), "1058")
        self.assertEqual(nfce.findtext(f"{NFE}infNFe/{NFE}emit/{NFE}enderEmit/{NFE}xPais"), "BRASIL")
        prod = nfce.find(f".//{NFE}det/{NFE}prod")
        self.assertEqual(prod.findtext(NFE + "cProd"), "Z60")
        self.assertEqual(prod.findtext(NFE + "cEAN"), "SEM GTIN")
        self.assertEqual(prod.findtext(NFE + "cEANTrib"), "SEM GTIN")
        self.assertEqual(prod.findtext(NFE + "uTrib"), "UN")
        self.assertEqual(prod.findtext(NFE + "qTrib"), "2")
        self.assertEqual(prod.findtext(NFE + "vUnTrib"), "5.00")
        self.assertEqual(prod.findtext(NFE + "CFOP"), "5102")
        self.assertEqual(nfce.findtext(f".//{NFE}pag/{NFE}detPag/{NFE}tPag"), "01")
        self.assertEqual(nfce.findtext(f".//{NFE}PISOutr/{NFE}CST"), "49")
        self.assertEqual(nfce.findtext(f".//{NFE}COFINSOutr/{NFE}CST"), "99")

        # NF-e 55 interestadual MG -> SP SEM informar dest_ibge, operation, final_consumer, presence, freight ou nature
        line_st = {**line_normal, "tax_profile": "st-monofasico", "cest": "2104900"}
        nfe_sp = self._build_xml(
            sale_lines=[line_st],
            model="55",
            form={
                "dest_doc": "52998224725",
                "dest_name": "Cliente Paulista",
                "dest_cep": "01001-000",
                "dest_uf": "SP",
                "dest_city": "Sao Paulo",
                "dest_street": "Praca da Se",
                "dest_number": "10",
                "dest_district": "Se",
                "dest_ind_ie": "9",
            },
        )
        ide_sp = nfe_sp.find(f"{NFE}infNFe/{NFE}ide")
        self.assertEqual([ide_sp.findtext(NFE + k) for k in ("tpImp", "tpEmis", "procEmi", "finNFe", "idDest", "indFinal", "indPres")],
                         ["1", "1", "0", "1", "2", "1", "1"])
        self.assertEqual(nfe_sp.findtext(f"{NFE}infNFe/{NFE}transp/{NFE}modFrete"), "9")
        ender_dest = nfe_sp.find(f"{NFE}infNFe/{NFE}dest/{NFE}enderDest")
        self.assertEqual(ender_dest.findtext(NFE + "cMun"), "3550308")
        self.assertEqual(ender_dest.findtext(NFE + "cPais"), "1058")
        self.assertEqual(ender_dest.findtext(NFE + "xPais"), "BRASIL")
        self.assertEqual(nfe_sp.findtext(f".//{NFE}det/{NFE}prod/{NFE}CFOP"), "6404")
        # CST 04 / 06 devem sair em PISNT / COFINSNT
        self.assertEqual(nfe_sp.findtext(f".//{NFE}PISNT/{NFE}CST"), "04")
        self.assertEqual(nfe_sp.findtext(f".//{NFE}COFINSNT/{NFE}CST"), "06")
        # Dígito verificador cDV deve bater com o último dígito da chave
        key = nfe_sp.find(f"{NFE}infNFe").get("Id")[3:]
        self.assertEqual(ide_sp.findtext(NFE + "cDV"), key[-1])
        self.assertEqual(len(ide_sp.findtext(NFE + "cNF")), 8)

    def test_gtin_nunca_recebe_codigo_interno(self):
        line_bad = {
            "sku": "Z60", "name": "Produto", "quantity": 1, "price_cents": 1000, "discount_cents": 0,
            "fiscal_codes": {"ncm": "85444200"}, "tax_profile": "mercadoria-normal",
            "origem": "0", "gtin": "Z60", "unidade_comercial": "UN", "cest": "",
        }
        with self.assertRaisesRegex(FiscalError, "código interno"):
            self._build_xml(sale_lines=[line_bad], model="65", form={})

    def test_configuracao_fiscal_salva_perfis_e_preserva_nfce_produtos_legado(self):
        self.cfg["nfce"]["produtos"] = {"Z60": {"origem": "0", "gtin": "SEM GTIN", "unidade": "UN"}}
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        edit = configuracao_fiscal.editor(self.cfg_path)
        settings = edit["settings"]
        settings["nfce"].pop("produtos", None)
        for sec in ("nfe", "nfce", "nfse"):
            for k in ("serie", "primeiro_numero"):
                if settings[sec].get(k) is not None:
                    settings[sec][k] = str(settings[sec][k])
        settings["perfis_tributarios"].append({
            "id": "", "nome": "Serviço técnico", "tipo": "servico", "pis_cst": "04", "cofins_cst": "04",
        })
        configuracao_fiscal.save(self.cfg_path, {"revision": edit["revision"], "settings": settings})
        saved = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertIn("Z60", saved["nfce"]["produtos"])
        self.assertTrue(any(p["id"] == "servico-tecnico" for p in saved["perfis_tributarios"]))


class ProdutosUnificacaoMigracaoTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="loja-fiscal-prod-")
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.db_path = self.dir / "loja.sqlite3"
        self.cat_path = self.dir / "produtos.db"
        self.cfg_path = self.dir / "fiscal.json"
        self.cfg = {
            "ambiente": "homologacao",
            "emitente": {
                "cnpj": ISSUER_CNPJ, "razao_social": "Loja Teste", "logradouro": "Rua A",
                "numero": "1", "bairro": "Centro", "municipio": "Montes Claros",
                "uf": "MG", "ibge": "3143302", "cep": "39400000", "ie": "0000000000000",
            },
            "perfis_tributarios": [{
                "id": "mercadoria-normal", "nome": "Mercadoria normal", "tipo": "mercadoria",
                "cfop_interno": "5102", "cfop_interestadual": "6102",
                "icms_code": "102", "pis_cst": "49", "cofins_cst": "49", "sn_activity": "1",
            }],
            "nfe": {"serie": 1, "primeiro_numero": 1, "crt": "1"},
            "nfce": {
                "serie": 1, "primeiro_numero": 1,
                "produtos": {
                    "z60": {"origem": "2", "gtin": "7891234567890", "unidade": "PC", "cest": "2104900"},
                    "NAO_EXISTE": {"origem": "0", "gtin": "SEM GTIN", "unidade": "UN"},
                },
            },
        }
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        patcher = patch.dict("os.environ", {"LOJA_FISCAL_CONFIG": str(self.cfg_path)})
        patcher.start()
        self.addCleanup(patcher.stop)

        criar_catalogo_local(self.cat_path)
        with loja.connect(self.db_path) as db:
            db.executescript(loja.SCHEMA + loja.access.SCHEMA)
            loja.faturamento.migrate_costs(db)
            fiscal.migrate(db)
            loja.migrate_customers_address(db)
        with loja.connect(self.db_path, catalog=self.cat_path) as db:
            initialize_catalog(db)
        with loja.connect(self.db_path, write=True, catalog=self.cat_path) as db:
            loja.save_product(db, {
                "sku": "Z60", "name": "Cabo Teste", "price_cents": 1500, "stock": 5,
                "tax_profile": "mercadoria-normal", "fiscal_codes": {"ncm": "85444200"},
            })

    def test_migracao_idempotente_copia_override_antigo_para_produto(self):
        with loja.connect(self.db_path, write=True, catalog=self.cat_path) as db:
            r1 = loja.migrar_produtos_nfce(db, self.cfg_path)
            r2 = loja.migrar_produtos_nfce(db, self.cfg_path)
            item = loja.product(db, 1)
        self.assertEqual(len(r1["migrados"]), 1)
        self.assertEqual(r1["migrados"][0]["sku"], "z60")
        self.assertEqual(r1["nao_encontrados"], ["NAO_EXISTE"])
        self.assertEqual(r2["migrados"], [])
        self.assertEqual(r2["ja_preenchidos"], ["z60"])
        self.assertEqual((item["origem"], item["gtin"], item["unidade_comercial"], item["cest"]),
                         ("2", "7891234567890", "PC", "2104900"))

    def test_importacao_xml_compra_preenche_somente_campos_vazios_sem_copiar_impostos(self):
        supplier_cnpj = "11222333000181"
        key = f"312612{supplier_cnpj}550010000000011000000011"
        xml = f"""<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">
          <NFe><infNFe Id="NFe{key}" versao="4.00">
            <ide><mod>55</mod><nNF>1</nNF><dhEmi>2026-12-20T10:00:00-03:00</dhEmi><tpAmb>1</tpAmb></ide>
            <emit><CNPJ>{supplier_cnpj}</CNPJ><xNome>Fornecedor Teste</xNome></emit>
            <dest><CNPJ>{ISSUER_CNPJ}</CNPJ></dest>
            <det nItem="1">
              <prod><cProd>FORN1</cProd><cEAN>7899999999999</cEAN><xProd>Fonte 12V</xProd>
                <NCM>85044021</NCM><CEST>2105000</CEST><CFOP>6102</CFOP><uCom>cx</uCom>
                <qCom>2</qCom><vProd>100.00</vProd></prod>
              <imposto><ICMS><ICMS00><orig>5</orig><CST>00</CST></ICMS00></ICMS></imposto>
            </det>
            <total><ICMSTot><vNF>100.00</vNF></ICMSTot></total>
          </infNFe></NFe>
          <protNFe versao="4.00"><infProt><tpAmb>1</tpAmb><chNFe>{key}</chNFe><nProt>131260000000001</nProt><cStat>100</cStat></infProt></protNFe>
        </nfeProc>""".encode("utf-8")
        note = entradas.read_note(xml, ISSUER_CNPJ, environment="1")
        parsed_item = json.loads(note["items"])[0]
        self.assertEqual((parsed_item["origem"], parsed_item["gtin"], parsed_item["unidade_comercial"],
                          parsed_item["ncm"], parsed_item["cest"]),
                         ("5", "7899999999999", "CX", "85044021", "2105000"))
        self.assertNotIn("cfop", parsed_item)
        self.assertNotIn("csosn", parsed_item)

        with loja.connect(self.db_path, write=True, catalog=self.cat_path) as db:
            # Produto existente já tem origem=0 manual; não deve sobrescrever sem overwrite=True
            loja.save_product(db, {
                "sku": "MANUAL", "name": "Fonte Manual", "price_cents": 8000, "stock": 1,
                "origem": "0",
            })
            item = loja.product(db, 2)
            loja.aplicar_dados_fiscais_xml(db, item, parsed_item, overwrite=False)
            after = loja.product(db, 2)
            self.assertEqual(after["origem"], "0")  # preservou ajuste manual!
            self.assertEqual(after["gtin"], "7899999999999")  # preencheu vazio!
            self.assertEqual(after["unidade_comercial"], "CX")
            self.assertEqual(after["cest"], "2105000")
            self.assertEqual(after["fiscal_codes"]["ncm"], "85044021")
            self.assertNotIn("cfop", after["fiscal_codes"])

    def test_padrao_seguro_em_lote_e_pendencias_sem_inventar_ncm(self):
        with loja.connect(self.db_path, write=True, catalog=self.cat_path) as db:
            pendentes_antes = loja.produtos_fiscais_pendentes(db, self.cfg)
            self.assertEqual(len(pendentes_antes["pendentes"]), 1)
            with self.assertRaises(loja.Problem):
                loja.aplicar_padrao_seguro_produtos(db, {"confirm": False}, "admin")
            res = loja.aplicar_padrao_seguro_produtos(db, {"confirm": True}, "admin")
            self.assertEqual(res["atualizados"], 1)
            item = loja.product(db, 1)
            self.assertEqual((item["origem"], item["gtin"], item["unidade_comercial"]), ("0", "SEM GTIN", "UN"))
            # NCM permanece o que estava (não inventou nada em produto sem NCM)
            loja.save_product(db, {"sku": "SEMCOD", "name": "Sem NCM", "price_cents": 100, "stock": 1})
            loja.aplicar_padrao_seguro_produtos(db, {"confirm": True}, "admin")
            sem = loja.product(db, 2)
            self.assertNotIn("ncm", sem["fiscal_codes"])
            self.assertEqual(sem["cest"], "")
            pendentes_depois = loja.produtos_fiscais_pendentes(db, self.cfg)
            self.assertEqual(len(pendentes_depois["pendentes"]), 1)
            self.assertIn("NCM", pendentes_depois["pendentes"][0]["missing"])

    def _bulk_request(self, path, payload, *, origin="http://localhost:8765", admin=True):
        body = json.dumps(payload).encode("utf-8")
        handler = loja.Handler.__new__(loja.Handler)
        handler.server = SimpleNamespace(
            database=self.db_path, catalog_database=self.cat_path, lan=None, allowed_hosts={"localhost:8765"}
        )
        handler.path = path
        handler.command = "POST"
        handler.client_address = ("127.0.0.1", 50000)
        handler.connection = None
        handler.headers = Message()
        handler.headers["Host"] = "localhost:8765"
        if origin is not None:
            handler.headers["Origin"] = origin
        handler.headers["Content-Type"] = "application/json"
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile = io.BytesIO(body)
        handler.respond = Mock()
        user = {"username": "admin" if admin else "fiscal", "admin": admin, "permissions": ["fiscal"]}
        with patch.object(loja.access, "current_user", return_value=user):
            handler.handle_request()
        return handler.respond.call_args.args

    def test_rotas_fiscais_em_lote_exigem_origin_retornam_200_e_auditam(self):
        for path, body in (
            ("/api/fiscal/produtos-padrao-seguro", {"confirm": True, "product_ids": [1]}),
            ("/api/fiscal/migrar-produtos-nfce", {}),
        ):
            with self.subTest(path=path, case="origin_ausente"):
                self.assertEqual(self._bulk_request(path, body, origin=None)[0], 403)
            with self.subTest(path=path, case="origin_invalido"):
                self.assertEqual(self._bulk_request(path, body, origin="http://outro.local")[0], 403)

        status1, raw1, _ = self._bulk_request("/api/fiscal/produtos-padrao-seguro", {"confirm": True, "product_ids": [1]})
        self.assertEqual(status1, 200, raw1)
        status2, raw2, _ = self._bulk_request("/api/fiscal/migrar-produtos-nfce", {})
        self.assertEqual(status2, 200, raw2)
        with loja.connect(self.db_path) as db:
            audits = {row["action"]: row["target"] for row in db.execute("SELECT action,target FROM security_audit")}
        self.assertIn("ids:1;atualizados:1", audits["POST /api/fiscal/produtos-padrao-seguro"])
        self.assertIn("migrados:", audits["POST /api/fiscal/migrar-produtos-nfce"])
        self.assertIn("nao_encontrados:1", audits["POST /api/fiscal/migrar-produtos-nfce"])


if __name__ == "__main__":
    unittest.main()
