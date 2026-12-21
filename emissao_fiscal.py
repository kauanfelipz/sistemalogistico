"""Emissão local para o varejo presencial e os reparos em Montes Claros/MG."""
import base64
import gzip
import json
import os
import re
import secrets
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from plataforma_loja import pasta_dados
from fiscal import FiscalError, NFE, NFSE, NFSE_KEY

MUNICIPIO = "3143302"
SOAP = "http://www.w3.org/2003/05/soap-envelope"
WSDL = "http://www.portalfiscal.inf.br/nfe/wsdl/"
ENV = {"homologacao": "2", "producao": "1"}
NUMBER_LIMITS = {"65": (999, 999999999), "NFSe": (49999, 999999999999999)}
HOMOLOGATION_START = "ibs_cbs_homologacao_desde"
FORMAS = {"Dinheiro": "01", "Cartão de crédito": "03", "Cartão de débito": "04", "Outro": "99"}


def required(data, name):
    value = data.get(name)
    if value is None or value == "":
        raise FiscalError(f"Preencha {name} na configuração ou no cadastro fiscal.")
    return value


def settings_path():
    return Path(os.getenv("LOJA_FISCAL_CONFIG") or pasta_dados() / "fiscal.json")


def read_settings(path, *, allow_missing=False):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if allow_missing:
            return {}
        raise FiscalError("Abra Fiscal e cadastre o emitente em Configurar emissão.", 503) from None
    except (OSError, ValueError, RecursionError):
        raise FiscalError("Não foi possível ler a configuração fiscal do servidor.", 503) from None
    if not isinstance(data, dict):
        raise FiscalError("Não foi possível ler a configuração fiscal do servidor.", 503)
    return data


def settings():
    data = read_settings(settings_path())
    environment = data.get("ambiente")
    if not isinstance(environment, str) or environment not in ENV:
        raise FiscalError("Defina o ambiente de emissão em Fiscal → Configurar emissão.")
    return data


def issuer_cnpj(cfg):
    try:
        from pynfsenacional.documentos import cnpj_valido
    except ImportError:
        raise FiscalError("Instale as dependências fiscais de requirements.txt no servidor.", 503) from None
    issuer = cfg.get("emitente")
    cnpj = issuer.get("cnpj") if isinstance(issuer, dict) else None
    if not isinstance(cnpj, str) or not re.fullmatch(r"[A-Z0-9]{12}[0-9]{2}", cnpj) or not cnpj_valido(cnpj):
        raise FiscalError("Informe um CNPJ válido no cadastro do emitente.")
    return cnpj


def model_configured(cfg, model):
    section = cfg.get("nfce" if model == "65" else "nfse")
    return isinstance(section, dict) and bool(section.get("serie") and section.get("primeiro_numero"))


def money(cents):
    return f"{Decimal(cents) / 100:.2f}"


def parse_homologation_start(value):
    try:
        start = date.fromisoformat(value)
        if start.isoformat() == value:
            return start
    except (TypeError, ValueError):
        pass
    raise FiscalError("Confira a data de início dos testes com IBS/CBS em Fiscal → Configurar emissão.")


def homologation_ibs_cbs(cfg, issued_on):
    start = cfg.get(HOMOLOGATION_START)
    if cfg["ambiente"] == "homologacao" and start:
        return issued_on >= parse_homologation_start(start)
    return None


def service_amount(order):
    detail = order["document"]
    total = detail.get("service_price_cents") or 0
    for line in detail.get("items", []):
        kind = line.get("fiscal_kind") or ("part" if line.get("product_id") else "")
        if not kind:
            raise FiscalError("Classifique as peças e os serviços avulsos e salve a OS.")
        if kind == "service":
            total += (line["quantity_milli"] * line["price_cents"] + 500) // 1000
    return total


def service_xml(cfg, credential, order, form, series, number, timestamp):
    from pynfsenacional.config import ClienteConfig, LEIAUTE_NT009_SN, LEIAUTE_V102, validar_retencao, validar_tomador
    from pynfsenacional.dps import montar_dps
    from pynfsenacional.assinatura import assinar_dps

    detail = order["document"]
    if order["stage"] == "Cancelada" or order["revision"] != form.get("revision"):
        raise FiscalError("Reabra a OS e confira a situação e os valores antes de emitir.", 409)
    value = form.get("amount_cents")
    if type(value) is not int or not 0 < value <= service_amount(order):
        raise FiscalError("Informe o valor final dos serviços entre um centavo e o total bruto de serviços.")
    try:
        competence = date.fromisoformat(form.get("competence", ""))
    except (ValueError, TypeError):
        raise FiscalError("Informe a data de competência do serviço.") from None
    if competence > timestamp.date():
        raise FiscalError("A competência do serviço não pode estar no futuro.")
    desc = order["work_needed"].strip()
    extra = [x["name"] for x in detail.get("items", []) if x.get("fiscal_kind") == "service"]
    description = " · ".join(filter(None, [desc, *extra]))
    if not description:
        raise FiscalError("Descreva o serviço prestado na OS.")
    codes = detail.get("fiscal_codes", {})
    conf = cfg["nfse"]
    ibs = {k: codes.get(v, "") for k, v in (("cIndOp","operation"), ("CST","ibs_cbs_cst"), ("cClassTrib","ibs_cbs_class"))}
    test_ibs_cbs = homologation_ibs_cbs(cfg, timestamp.date())
    rtc = competence.year >= 2027 if test_ibs_cbs is None else test_ibs_cbs
    layout = conf.get("leiaute", "20261208")
    regime = required(conf, "regime")
    activity = codes.get("sn_activity", "")
    if test_ibs_cbs is False:
        # O leiaute de teste do Simples exige campos que ainda não fazem parte desta etapa.
        if layout == LEIAUTE_NT009_SN:
            layout = LEIAUTE_V102
        if isinstance(regime, dict):
            regime = {key: field for key, field in regime.items() if key != "regApIBSCBSSN"}
        activity = ""
        ibs = {}
    if rtc and (not all(ibs.values()) or layout == "20261208"):
        raise FiscalError("Para gerar NFS-e com IBS/CBS, configure o leiaute do Simples aplicável e complete cIndOp, CST e cClassTrib na OS.")
    service = {"codigo_municipio_prestacao": MUNICIPIO, "cTribNac": required(codes, "national_service"),
               "cTribMun": codes.get("municipal_service", ""), "cNBS": codes.get("nbs", ""),
               "cAtvSN": activity, "tributos": required(conf, "tributos"),
               "ibscbs": ibs if any(ibs.values()) or rtc else {}}
    payer = {"cpf_cnpj": detail["customer_doc"], "nome": order["customer"]} if detail.get("customer_doc") else None
    client = ClienteConfig.from_dict({
        "id": "loja", "nome_cliente": cfg["emitente"]["razao_social"], "ambiente": cfg["ambiente"],
        "certificado": {"path": "", "senha": ""}, "leiaute": layout,
        "prestador": {"cnpj": cfg["emitente"]["cnpj"], "codigo_municipio": MUNICIPIO,
                      "inscricao_municipal": conf.get("inscricao_municipal"), "regime": regime},
        "servico": service})
    errors = client.validar() + validar_tomador(payer) + validar_retencao(client, payer)
    if errors:
        raise FiscalError(" ".join(errors))
    unsigned = montar_dps(client, numero=str(number), serie=str(series), descricao=description,
                          valor=money(value), tomador=payer, ambiente=cfg["ambiente"],
                          dh_emi=timestamp.isoformat(timespec="seconds"), d_comp=competence.isoformat())
    return assinar_dps(unsigned, pkcs12_data=credential.pfx, senha=credential.password).encode()


def access_key(cnpj, series, number, timestamp, code):
    base = f"31{timestamp:%y%m}{cnpj}65{series:03}{number:09}1{code}"
    total = sum((ord(char) - 48) * (2 + i % 8) for i, char in enumerate(reversed(base)))
    digit = 11 - total % 11
    return base + str(digit if digit < 10 else 0)


def add(parent, name, value=None):
    from lxml import etree
    child = etree.SubElement(parent, NFE + name)
    if value is not None:
        child.text = str(value)
    return child


def fields(parent, **values):
    for name, value in values.items():
        if value is not None:
            add(parent, name, value)


def goods_payment(info, sale, form):
    from pynfsenacional.documentos import cnpj_valido

    if sale["payment"] == "Pix":
        pix_type = form.get("pix_type")
        if pix_type not in ("static", "dynamic"):
            raise FiscalError("Selecione Pix por chave/QR fixo ou Pix com QR gerado para a venda.")
        method = "20" if pix_type == "static" else "17"
    else:
        method = FORMAS[sale["payment"]]
    payment = add(add(info, "pag"), "detPag")
    fields(payment, tPag=method, xPag=required(form, "payment_description") if method == "99" else None,
           vPag=money(sale["total_cents"]))
    if method not in ("03", "04", "17"):
        return

    integration = form.get("integration")
    if integration not in ("1", "2"):
        raise FiscalError("Informe se o pagamento foi integrado ou recebido em maquininha/aplicativo separado.")
    acquirer, authorization, brand = (form.get(key, "") for key in ("acquirer", "authorization", "brand"))
    if not all(isinstance(value, str) for value in (acquirer, authorization, brand)):
        raise FiscalError("Informe os dados do comprovante de pagamento em texto.")
    acquirer = re.sub(r"[.\s/-]", "", acquirer.upper())
    authorization = authorization.strip()
    brand = brand.strip() if method != "17" else ""
    authorization_label = "ID EndToEnd do Pix (E2E)" if method == "17" else "código de autorização do cartão"
    if integration == "1" and (not acquirer or not authorization):
        raise FiscalError(f"Para pagamento integrado, informe o CNPJ da instituição de pagamento e o {authorization_label}.")
    if acquirer and (not re.fullmatch(r"[A-Z0-9]{12}[0-9]{2}", acquirer) or not cnpj_valido(acquirer)):
        raise FiscalError("Informe um CNPJ válido da instituição de pagamento.")
    if (method == "17" and not authorization) or len(authorization) > 128:
        raise FiscalError(f"Confira o {authorization_label} no comprovante do pagamento.")
    if brand and not re.fullmatch(r"[0-9]{2}", brand):
        raise FiscalError("Informe o código de dois dígitos da bandeira do cartão.")
    fields(add(payment, "card"), tpIntegra=integration, CNPJ=acquirer or None,
           tBand=brand or None, cAut=authorization or None)


def goods_xml(cfg, credential, sale, form, series, number, timestamp):
    from erpbrasil.assinatura.assinatura import Assinatura
    from erpbrasil.assinatura.certificado import Certificado
    from lxml import etree
    from pynfsenacional.documentos import cpf_valido

    env = ENV[cfg["ambiente"]]
    issuer, conf = cfg["emitente"], cfg["nfce"]
    code = f"{secrets.randbelow(100000000):08}"
    cnpj = issuer["cnpj"]
    key = access_key(cnpj, series, number, timestamp, code)
    root = etree.Element(NFE + "NFe", nsmap={None: NFE[1:-1]})
    info = add(root, "infNFe")
    info.set("versao", "4.00")
    info.set("Id", "NFe" + key)
    fields(add(info, "ide"), cUF=31, cNF=code, natOp="Venda de mercadoria", mod=65, serie=series,
           nNF=number, dhEmi=timestamp.isoformat(timespec="seconds"), tpNF=1, idDest=1, cMunFG=MUNICIPIO,
           tpImp=4, tpEmis=1, cDV=key[-1], tpAmb=env, finNFe=1, indFinal=1, indPres=1, procEmi=0, verProc="Loja-1")
    emit = add(info, "emit")
    fields(emit, CNPJ=cnpj, xNome=required(issuer, "razao_social"))
    fields(add(emit, "enderEmit"), xLgr=required(issuer, "logradouro"), nro=required(issuer, "numero"),
           xBairro=required(issuer, "bairro"), cMun=MUNICIPIO, xMun="Montes Claros", UF="MG", CEP=required(issuer, "cep"))
    fields(emit, IE=required(issuer, "ie"), CRT=1)
    cpf = re.sub(r"[.\s-]", "", str(form.get("cpf", "")))
    if cpf:
        if not cpf_valido(cpf):
            raise FiscalError("O CPF do consumidor é inválido.")
        fields(add(info, "dest"), CPF=cpf, indIEDest=9)
    gross = discounts = total_ibs = total_cbs = 0
    issued_on = timestamp.date()
    rtc = homologation_ibs_cbs(cfg, issued_on)
    if rtc is None:
        rtc = issued_on >= date(2027, 3, 1) or conf.get("incluir_ibs_cbs") is True
    for i, line in enumerate(sale["lines"], 1):
        codes = line["fiscal_codes"]
        sku = line["sku"]
        profile_sku = line.get("fiscal_profile_sku", sku)
        profile = conf.get("produtos", {}).get(profile_sku, {})
        ncm, cfop, csosn = (required(codes, field) for field in ("ncm", "cfop", "icms_code"))
        if not cfop.startswith("5") or csosn not in ("102", "103", "300", "400", "500"):
            raise FiscalError(f"{sku}: a NFC-e de balcão exige CFOP interno e CSOSN 102, 103, 300, 400 ou 500.")
        if (cfop == "5405") != (csosn == "500"):
            raise FiscalError(f"{sku}: para revenda de balcão com ICMS-ST já recolhido, informe CFOP 5.405 e CSOSN 500 juntos.")
        profile_fields = {"origem": "Origem", "gtin": "GTIN", "unidade": "Unidade"}
        if csosn == "500":
            profile_fields["cest"] = "CEST"
        missing = [label for key, label in profile_fields.items() if profile.get(key) in (None, "")]
        if missing:
            raise FiscalError(f"{profile_sku}: preencha {', '.join(missing)} em Fiscal → Configurar emissão → NFC-e de vendas.")
        if not codes.get("sn_activity"):
            raise FiscalError(f"{sku}: preencha a atividade do Simples Nacional (cAtivSN) em Produtos → Dados fiscais.")
        det = add(info, "det")
        det.set("nItem", str(i))
        line_gross = line["quantity"] * line["price_cents"]
        discount = line["discount_cents"]
        net = line_gross - discount
        name = "NOTA FISCAL EMITIDA EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL" if env == "2" and i == 1 else line["name"]
        fields(add(det, "prod"), cProd=sku, cEAN=profile["gtin"], xProd=name, NCM=ncm, CEST=profile.get("cest"),
               CFOP=cfop, uCom=profile["unidade"], qCom=line["quantity"], vUnCom=money(line["price_cents"]), vProd=money(line_gross),
               cEANTrib=profile["gtin"], uTrib=profile["unidade"], qTrib=line["quantity"], vUnTrib=money(line["price_cents"]),
               vDesc=money(discount) if discount else None, indTot=1, cAtivSN=codes["sn_activity"])
        tax = add(det, "imposto")
        icms_group = "ICMSSN500" if csosn == "500" else "ICMSSN102"
        fields(add(add(tax, "ICMS"), icms_group), orig=profile["origem"], CSOSN=csosn)
        if rtc:
            if conf.get("regime_ibs_cbs") != "DAS":
                raise FiscalError("A NFC-e desta versão cobre o IBS/CBS recolhido no DAS (CRT 1).")
            rates = conf.get("aliquotas_por_mes", {}).get(timestamp.strftime("%Y-%m"), {})
            group = add(tax, "IBSCBS")
            fields(group, CST=required(codes, "ibs_cbs_cst"), cClassTrib=required(codes, "ibs_cbs_class"))
            sn = add(group, "gTribSN")
            for sigla in ("IBS", "CBS"):
                pct = str(required(rates, sigla))
                if not re.fullmatch(r"[0-9]{1,3}(\.[0-9]{1,4})?", pct) or Decimal(pct) > 100:
                    raise FiscalError("Confira a alíquota mensal de " + sigla)
                cents = int((Decimal(net) * Decimal(pct) / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
                fields(add(sn, f"g{sigla}SN"), **{f"p{sigla}SN": f"{Decimal(pct):.4f}", f"v{sigla}SN": money(cents)})
                if sigla == "IBS":
                    total_ibs += cents
                else:
                    total_cbs += cents
            add(det, "vItem", money(net))
        gross += line_gross
        discounts += discount
    total = add(info, "total")
    totals = dict.fromkeys("vBC vICMS vICMSDeson vFCP vBCST vST vFCPST vFCPSTRet vProd vFrete vSeg vDesc vII vIPI vIPIDevol vPIS vCOFINS vOutro vNF".split(), "0.00")
    totals.update(vProd=money(gross), vDesc=money(discounts), vNF=money(gross-discounts))
    fields(add(total, "ICMSTot"), **totals)
    if rtc:
        t = add(total, "IBSCBSTot")
        add(t, "vBCIBSCBS", "0.00")
        fields(add(t, "gTribSN"), vIBSSN=money(total_ibs), vCBSSN=money(total_cbs))
        add(total, "vNFTot", money(gross-discounts))
    fields(add(info, "transp"), modFrete=9)
    goods_payment(info, sale, form)
    qr = add(root, "infNFeSupl")
    portal = "https://portalsped.fazenda.mg.gov.br/portalnfce"
    fields(qr, qrCode=f"{portal}/sistema/qrcode.xhtml?p={key}|3|{env}",
           urlChave=portal if env == "1" else "https://hportalsped.fazenda.mg.gov.br/portalnfce")
    cert = Certificado(base64.b64encode(credential.pfx), credential.password)
    return Assinatura(cert).assina_xml2(root, "NFe" + key).encode()


def xml_root(data):
    from lxml import etree
    return etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True))


def send(cfg, credential, model, signed, consult):
    """Consulta e reenvio usam o mesmo XML assinado e a mesma identidade fiscal."""
    from lxml import etree
    from pynfsenacional.sefin import ENDPOINTS_V102
    from requests_pkcs12 import Pkcs12Adapter
    import requests

    env = ENV[cfg["ambiente"]]
    root = xml_root(signed)
    identity = root[0].get("Id")
    with requests.Session() as session:
        session.mount("https://", Pkcs12Adapter(pkcs12_data=credential.pfx, pkcs12_password=credential.password))
        session.verify = cfg.get("ca_bundle") or True
        if not isinstance(session.verify, (str, bool)) or session.verify is False:
            raise FiscalError("Confira o caminho do arquivo de autoridades certificadoras.")
        def request(method, url, **options):
            return session.request(method, url, timeout=(8, 35), allow_redirects=False, **options)

        if model == "NFSe":
            base = ENDPOINTS_V102[cfg["ambiente"]]
            if consult:
                response = request("GET", base + "/dps/" + identity[3:])
                if response.status_code == 404:
                    return "ausente", "DPS ainda não localizada no ambiente consultado.", None
                response.raise_for_status()
                key = response.json().get("chaveAcesso", "")
                if not re.fullmatch(NFSE_KEY, key):
                    raise FiscalError("A SEFIN ainda não confirmou a chave da NFS-e.")
                response = request("GET", base + "/nfse/" + key)
            else:
                response = request("POST", base + "/nfse",
                                   json={"dpsXmlGZipB64": base64.b64encode(gzip.compress(signed)).decode()})
            result = response.json()
            if response.ok and result.get("nfseXmlGZipB64"):
                xml = gzip.decompress(base64.b64decode(result["nfseXmlGZipB64"], validate=True))
                info = xml_root(xml).find(f"{NFSE}infNFSe/{NFSE}DPS/{NFSE}infDPS")
                if info is None or info.get("Id") != identity:
                    raise FiscalError("O XML retornado pertence a outra DPS.")
                # Também confronte o conteúdo se a série já foi usada por outro emissor.
                for path in ("prest/CNPJ", "toma/CPF", "toma/CNPJ", "serv/cServ/cTribNac", "serv/cServ/xDescServ",
                             "valores/vServPrest/vServ", "dCompet"):
                    query = "/".join(NFSE + part for part in path.split("/"))
                    if info.findtext(query) != root[0].findtext(query):
                        raise FiscalError("A DPS localizada tem dados diferentes. Confira a série com a contabilidade.")
                return "autorizada", "NFS-e autorizada pela SEFIN Nacional.", xml
            errors = result.get("erros") or []
            message = " · ".join(f"{e.get('Codigo', '')} {e.get('Descricao', '')} {e.get('Complemento', '')}".strip()
                                 for e in errors if isinstance(e, dict))
            if not consult and response.status_code in (400, 422) and errors and not any(
                e.get("Codigo") == "E0014" for e in errors):
                return "rejeitada", message or "DPS rejeitada pela SEFIN Nacional.", None
            return "pendente", message or f"SEFIN HTTP {response.status_code}. Consulte a DPS.", None

        host = "nfce" if env == "1" else "hnfce"
        operation = "NFeConsultaProtocolo4" if consult else "NFeAutorizacao4"
        method = "nfeConsultaNF" if consult else "nfeAutorizacaoLote"
        ns = WSDL + operation
        envelope = etree.Element(f"{{{SOAP}}}Envelope", nsmap={None: SOAP})
        body = etree.SubElement(envelope, f"{{{SOAP}}}Body")
        data = etree.SubElement(body, f"{{{ns}}}nfeDadosMsg", nsmap={None: ns})
        payload = etree.SubElement(data, NFE + ("consSitNFe" if consult else "enviNFe"),
                                   nsmap={None: NFE[1:-1]}, versao="4.00")
        if consult:
            fields(payload, tpAmb=env, xServ="CONSULTAR", chNFe=identity[3:])
        else:
            fields(payload, idLote=root[0].findtext(f"{NFE}ide/{NFE}nNF"), indSinc=1)
            payload.append(root)
        response = request("POST", f"https://{host}.fazenda.mg.gov.br/nfce/services/{operation}",
                           data=etree.tostring(envelope, encoding="UTF-8", xml_declaration=True),
                           headers={"Content-Type": f'application/soap+xml; charset=utf-8; action="{ns}/{method}"'})
        response.raise_for_status()
        reply = xml_root(response.content)
        ret = reply.find(".//" + NFE + ("retConsSitNFe" if consult else "retEnviNFe"))
        if ret is None or ret.findtext(NFE + "tpAmb") != env:
            raise FiscalError("A SEFAZ não retornou um resultado fiscal para este ambiente.")
        protocol = ret.find(NFE + "protNFe")
        detail = protocol.find(NFE + "infProt") if protocol is not None else None
        status = ret.findtext(NFE + "cStat")
        if detail is not None:
            if detail.findtext(NFE + "chNFe") != identity[3:]:
                raise FiscalError("O protocolo retornado é de outra chave de acesso.")
            if not consult or status in ("100", "150"):
                status = detail.findtext(NFE + "cStat")
        if status in ("100", "150") and detail is not None:
            if root.findtext(".//{http://www.w3.org/2000/09/xmldsig#}DigestValue") != detail.findtext(NFE+"digVal"):
                raise FiscalError("O protocolo recebido não corresponde ao XML assinado.")
            proc = etree.Element(NFE + "nfeProc", nsmap={None:NFE[1:-1]}, versao="4.00")
            proc.append(root)
            proc.append(protocol)
            return "autorizada", "NFC-e autorizada pela SEFAZ-MG.", etree.tostring(proc, encoding="UTF-8", xml_declaration=True)
        message = (detail if detail is not None and not consult else ret).findtext(NFE + "xMotivo") or "Consulte a NFC-e."
        if consult and status == "217":
            return "ausente", message, None
        # Somente uma rejeição inequívoca do documento permite reconstruir seu conteúdo.
        rejected = (not consult and detail is not None and status not in ("204", "539", "205", "110", "301", "302")
                    and message.casefold().startswith("rejei"))
        return ("rejeitada" if rejected else "pendente"), f"{status} · {message}", None
