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

import cep_ibge
from identidade import VERSAO_SISTEMA
from plataforma_loja import pasta_dados
from fiscal import FiscalError, MAX_XML_BYTES, NFE, NFE_KEY, NFSE, NFSE_KEY, PIS_COFINS_NT, PIS_COFINS_VALID, normalizar_gtin

MUNICIPIO = "3143302"
SOAP = "http://www.w3.org/2003/05/soap-envelope"
DS = "{http://www.w3.org/2000/09/xmldsig#}"
WSDL = "http://www.portalfiscal.inf.br/nfe/wsdl/"
ENV = {"homologacao": "2", "producao": "1"}
NUMBER_LIMITS = {"55": (999, 999999999), "65": (999, 999999999), "NFSe": (49999, 999999999999999)}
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


def gerar_cnf(number):
    """Gera código numérico aleatório de 8 dígitos válido para SEFAZ (evita sequência repetida e igual ao nNF)."""
    numero_str = f"{number:08d}"
    while True:
        code = f"{secrets.randbelow(100000000):08d}"
        if code != numero_str and len(set(code)) > 1:
            return code


def access_key(cnpj, series, number, timestamp, code, model="65", uf_code="31"):
    base = f"{uf_code}{timestamp:%y%m}{cnpj}{model}{series:03}{number:09}1{code}"
    total = sum((ord(char) - 48) * (2 + i % 8) for i, char in enumerate(reversed(base)))
    digit = 11 - total % 11
    return base + str(digit if digit < 10 else 0)


def issuer_location(cfg):
    issuer = cfg.get("emitente") or {}
    uf = str(issuer.get("uf") or "MG").strip().upper()
    if uf not in cep_ibge.UF_CODES:
        raise FiscalError("Confira a UF do emitente na configuração fiscal.")
    municipio = str(issuer.get("municipio") or "").strip()
    ibge = str(issuer.get("ibge") or "").strip()
    if not municipio and not ibge and uf == "MG":
        municipio = "Montes Claros"
    if ibge:
        ibge = cep_ibge.validar_codigo_ibge(ibge, uf)
        if not municipio:
            achado = cep_ibge.municipio_por_codigo(ibge)
            municipio = achado["municipio"] if achado else ""
    elif municipio:
        resolvido = cep_ibge.resolver_municipio_ibge(uf, municipio)
        if not resolvido:
            raise FiscalError(f"Não foi possível identificar o código IBGE de {municipio}/{uf}. Use a busca de CEP ou informe o código em Configurações avançadas.")
        ibge = resolvido["ibge"]
        municipio = resolvido["municipio"]
    else:
        raise FiscalError("Preencha o CEP ou o município e a UF do emitente na configuração fiscal.")
    return uf, cep_ibge.UF_CODES[uf], municipio, ibge


def find_tax_profile(cfg, profile_id):
    if not profile_id:
        return None
    target = str(profile_id).strip().lower()
    for profile in cfg.get("perfis_tributarios") or []:
        if isinstance(profile, dict) and str(profile.get("id", "")).strip().lower() == target:
            return profile
    return None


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


def nfe55_destination(form, issuer_uf="MG"):
    from pynfsenacional.documentos import cnpj_valido, cpf_valido

    def read(key, label, minimum, maximum, *, default=""):
        raw = form.get(key)
        value = default if raw is None else raw
        if not isinstance(value, str):
            raise FiscalError(f"Preencha {label}.")
        value = value.strip()
        if not minimum <= len(value) <= maximum:
            raise FiscalError(f"Preencha {label}.")
        return value

    document = re.sub(r"[./\s-]", "", read("dest_doc", "o CPF/CNPJ do destinatário", 11, 20)).upper()
    cpf = bool(re.fullmatch(r"[0-9]{11}", document) and cpf_valido(document))
    if not cpf and not (re.fullmatch(r"[A-Z0-9]{12}[0-9]{2}", document) and cnpj_valido(document)):
        raise FiscalError("O CPF/CNPJ do destinatário é inválido.")
    uf = read("dest_uf", "a UF do destinatário", 2, 2).upper()
    if uf not in cep_ibge.UF_CODES:
        raise FiscalError("Informe uma sigla de UF válida para o destinatário.")
    city_name = read("dest_city", "o município do destinatário", 2, 60)
    raw_ibge = read("dest_ibge", "o código IBGE do município", 0, 7)
    if raw_ibge:
        city_code = cep_ibge.validar_codigo_ibge(raw_ibge, uf)
    else:
        resolved = cep_ibge.resolver_municipio_ibge(uf, city_name)
        if not resolved:
            raise FiscalError(
                f"Não foi possível encontrar o código IBGE para {city_name}/{uf}. "
                "Digite o CEP ou ajuste o código IBGE em Configurações avançadas (contador/suporte)."
            )
        city_code = resolved["ibge"]
        city_name = resolved["municipio"]
    cep = re.sub(r"[-\s]", "", read("dest_cep", "o CEP do destinatário", 8, 9))
    if not re.fullmatch(r"[0-9]{8}", cep):
        raise FiscalError("Informe um CEP de oito dígitos.")
    indicator = read("dest_ind_ie", "se o cliente tem Inscrição Estadual", 1, 1, default="9")
    ie = re.sub(r"[.\s-]", "", read("dest_ie", "a inscrição estadual", 0, 20))
    if indicator not in ("1", "2", "9") or (indicator == "1" and not re.fullmatch(r"[0-9]{2,14}", ie)):
        raise FiscalError("Informe uma inscrição estadual válida para destinatário contribuinte.")
    if indicator == "2" and ie:
        raise FiscalError("Deixe a inscrição estadual em branco quando o destinatário for isento.")
    if ie and not re.fullmatch(r"[0-9]{2,14}", ie):
        raise FiscalError("Confira a inscrição estadual do destinatário.")
    expected_operation = "1" if uf == issuer_uf else "2"
    raw_operation = str(form.get("operation") or "").strip()
    operation = raw_operation or expected_operation
    if operation != expected_operation:
        raise FiscalError("O tipo de operação deve corresponder à UF do destinatário.")
    freight = str(form.get("freight") or "9").strip()
    if freight not in ("0", "1", "2", "3", "4", "9"):
        raise FiscalError("Selecione a forma de entrega.")
    raw_final = str(form.get("final_consumer") or "").strip()
    final_consumer = raw_final if raw_final != "" else ("1" if cpf or indicator == "9" else "0")
    if final_consumer not in ("0", "1"):
        raise FiscalError("Informe consumidor final corretamente.")
    if indicator == "9" and final_consumer != "1":
        raise FiscalError("Destinatário não contribuinte deve ser marcado como consumidor final.")
    presence = str(form.get("presence") or "1").strip()
    if presence not in ("0", "1", "2", "3", "5", "9"):
        raise FiscalError("Informe o indicador de presença corretamente.")
    nature = read("nature", "a natureza da operação", 2, 60, default="Venda de mercadoria")
    identity = {"CPF" if cpf else "CNPJ": document, "xNome": read("dest_name", "o nome do destinatário", 2, 60)}
    address = {"xLgr": read("dest_street", "o logradouro do destinatário", 2, 60),
               "nro": read("dest_number", "o número do endereço", 1, 60),
               "xCpl": read("dest_extra", "o complemento com até 60 caracteres", 0, 60) or None,
               "xBairro": read("dest_district", "o bairro do destinatário", 2, 60),
               "cMun": city_code, "xMun": city_name,
               "UF": uf, "CEP": cep, "cPais": "1058", "xPais": "BRASIL"}
    meta = {
        "operation": operation,
        "freight": freight,
        "final_consumer": final_consumer,
        "presence": presence,
        "nature": nature,
    }
    return identity, address, {"indIEDest": indicator, "IE": ie or None}, meta


def goods_xml(cfg, credential, sale, form, series, number, timestamp, *, model="65"):
    from erpbrasil.assinatura.assinatura import Assinatura
    from erpbrasil.assinatura.certificado import Certificado
    from lxml import etree
    from pynfsenacional.documentos import cpf_valido

    env = ENV[cfg["ambiente"]]
    is_nfe = model == "55"
    issuer, conf = cfg["emitente"], cfg.get("nfce", {}) if is_nfe else cfg.get("nfce", {})
    issuer_uf, c_uf, issuer_city, issuer_ibge = issuer_location(cfg)
    if is_nfe:
        dest, address, ie, meta = nfe55_destination(form, issuer_uf=issuer_uf)
        operation = meta["operation"]
        freight = meta["freight"]
        final_consumer = meta["final_consumer"]
        presence = meta["presence"]
        nature = meta["nature"]
        nfe = cfg.get("nfe", {})
        if issuer_uf != "MG":
            raise FiscalError("Confira a UF do emitente. A transmissão deste sistema utiliza a SEFAZ-MG.")
        if nfe.get("crt") != "1":
            raise FiscalError("Confirme o CRT 1 (Simples Nacional) na configuração da NF-e 55.")
        fallback_pis = str(nfe.get("pis_cst", "")).strip()
        fallback_cofins = str(nfe.get("cofins_cst", "")).strip()
    else:
        operation = "1"
        freight = str(form.get("freight") or "9").strip()
        if freight not in ("0", "1", "2", "3", "4", "9"):
            freight = "9"
        final_consumer = "1"
        presence = str(form.get("presence") or "1").strip()
        if presence not in ("1", "4"):
            presence = "1"
        nature = "Venda de mercadoria"
        fallback_pis = fallback_cofins = ""
    tp_emis = str(form.get("tp_emis") or "1").strip()
    if tp_emis not in ("1", "9"):
        raise FiscalError("Tipo de emissão inválido.")
    fin_nfe = str(form.get("fin_nfe") or "1").strip() if is_nfe else "1"
    if fin_nfe not in ("1", "2", "3", "4"):
        raise FiscalError("Finalidade da nota inválida.")
    code = gerar_cnf(number)
    cnpj = issuer["cnpj"]
    if is_nfe and not re.fullmatch(r"[0-9]{14}", cnpj):
        raise FiscalError("A emissão com DANFE Code 128C exige CNPJ numérico do emitente.")
    key = access_key(cnpj, series, number, timestamp, code, model, uf_code=c_uf)
    root = etree.Element(NFE + "NFe", nsmap={None: NFE[1:-1]})
    info = add(root, "infNFe")
    info.set("versao", "4.00")
    info.set("Id", "NFe" + key)
    fields(add(info, "ide"), cUF=c_uf, cNF=code, natOp=nature, mod=model, serie=series,
           nNF=number, dhEmi=timestamp.isoformat(timespec="seconds"), tpNF=1, idDest=operation,
           cMunFG=issuer_ibge, tpImp=1 if is_nfe else 4, tpEmis=tp_emis, cDV=key[-1], tpAmb=env, finNFe=fin_nfe,
           indFinal=final_consumer, indPres=presence,
           indIntermed=0 if is_nfe and presence in ("2", "3", "9") else None, procEmi=0, verProc=VERSAO_SISTEMA)
    emit = add(info, "emit")
    fields(emit, CNPJ=cnpj, xNome=required(issuer, "razao_social"))
    fields(add(emit, "enderEmit"), xLgr=required(issuer, "logradouro"), nro=required(issuer, "numero"),
           xBairro=required(issuer, "bairro"), cMun=issuer_ibge, xMun=issuer_city, UF=issuer_uf,
           CEP=required(issuer, "cep"), cPais="1058", xPais="BRASIL")
    fields(emit, IE=required(issuer, "ie"), CRT=1)
    cpf = re.sub(r"[.\s-]", "", str(form.get("cpf", "")))
    if is_nfe:
        if env == "2":
            dest["xNome"] = "NF-E EMITIDA EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL"
        node = add(info, "dest")
        fields(node, **dest)
        fields(add(node, "enderDest"), **address)
        fields(node, **ie)
    elif cpf:
        if not cpf_valido(cpf):
            raise FiscalError("O CPF do consumidor é inválido.")
        fields(add(info, "dest"), CPF=cpf, indIEDest=9)
    if is_nfe and not 1 <= len(sale["lines"]) <= 990:
        raise FiscalError("A NF-e precisa conter de 1 a 990 itens de venda.")
    gross = discounts = total_ibs = total_cbs = 0
    issued_on = timestamp.date()
    rtc = homologation_ibs_cbs(cfg, issued_on)
    if rtc is None:
        rtc = issued_on >= date(2027, 3, 1) or conf.get("incluir_ibs_cbs") is True
    for i, line in enumerate(sale["lines"], 1):
        codes = line.get("fiscal_codes") or {}
        sku = line["sku"]
        label_produto = f"{line['name']} ({sku})" if sku else line["name"]
        profile_sku = line.get("fiscal_profile_sku", sku)
        legacy_profile = conf.get("produtos", {}).get(profile_sku, {})
        tax_profile_id = line.get("tax_profile") or codes.get("tax_profile") or ""
        tax_profile = find_tax_profile(cfg, tax_profile_id)
        if tax_profile_id and tax_profile is None:
            raise FiscalError(f"{label_produto}: o perfil tributário '{tax_profile_id}' não foi encontrado em Fiscal → Configurar emissão.")

        ncm = str(codes.get("ncm") or "").strip()
        if not ncm:
            raise FiscalError(f"{label_produto}: preencha o NCM no cadastro em Produtos e estoque.")

        # Se o produto usa Perfil Tributário, o CFOP acompanha automaticamente o destino (interna vs interestadual).
        if tax_profile is not None:
            cfop = str(tax_profile.get("cfop_interno" if operation == "1" else "cfop_interestadual") or "").strip()
            if not cfop:
                destino_txt = "interno (mesmo estado)" if operation == "1" else "interestadual (outro estado)"
                raise FiscalError(f"{label_produto}: configure o CFOP {destino_txt} no perfil '{tax_profile['nome']}'.")
            csosn = str(tax_profile.get("icms_code") or "").strip()
            sn_activity = str(tax_profile.get("sn_activity") or codes.get("sn_activity") or "").strip()
            pis_cst = str(tax_profile.get("pis_cst") or fallback_pis or "").strip()
            cofins_cst = str(tax_profile.get("cofins_cst") or fallback_cofins or "").strip()
            ibs_cbs_cst = str(tax_profile.get("ibs_cbs_cst") or codes.get("ibs_cbs_cst") or "").strip()
            ibs_cbs_class = str(tax_profile.get("ibs_cbs_class") or codes.get("ibs_cbs_class") or "").strip()
        else:
            cfop = str(codes.get("cfop") or "").strip()
            csosn = str(codes.get("icms_code") or "").strip()
            sn_activity = str(codes.get("sn_activity") or "").strip()
            pis_cst = fallback_pis
            cofins_cst = fallback_cofins
            ibs_cbs_cst = str(codes.get("ibs_cbs_cst") or "").strip()
            ibs_cbs_class = str(codes.get("ibs_cbs_class") or "").strip()

        if not cfop:
            raise FiscalError(f"{label_produto}: escolha um Perfil Tributário em Produtos e estoque (ou informe o CFOP em Configurações avançadas).")
        if not csosn:
            raise FiscalError(f"{label_produto}: escolha um Perfil Tributário em Produtos e estoque (ou informe o CSOSN em Configurações avançadas).")

        if is_nfe:
            prefix = "5" if operation == "1" else "6"
            if not re.fullmatch(r"[0-9]{8}", ncm) or not re.fullmatch(prefix + r"[0-9]{3}", cfop):
                raise FiscalError(f"{label_produto}: confira o NCM de oito dígitos e o CFOP da operação ({'interna' if operation == '1' else 'interestadual'}).")
            if csosn not in ("102", "103", "300", "400", "500"):
                raise FiscalError(f"{label_produto}: confira o CSOSN. O fluxo cobre 102, 103, 300, 400 e 500 do Simples Nacional.")
            missing_pis_cofins = [lbl for val, lbl in ((pis_cst, "PIS"), (cofins_cst, "COFINS")) if val not in PIS_COFINS_VALID]
            if missing_pis_cofins:
                raise FiscalError(f"{label_produto}: informe o CST de {' e '.join(missing_pis_cofins)} (04–09, 49 ou 99) no perfil tributário ou em Fiscal → Configurar emissão → NF-e 55.")
        elif not cfop.startswith("5") or csosn not in ("102", "103", "300", "400", "500"):
            raise FiscalError(f"{label_produto}: a NFC-e de balcão exige CFOP interno e CSOSN 102, 103, 300, 400 ou 500.")
        if not is_nfe and (cfop == "5405") != (csosn == "500"):
            raise FiscalError(f"{label_produto}: para revenda de balcão com ICMS-ST já recolhido, informe CFOP 5.405 e CSOSN 500 juntos.")

        # Fonte única: cadastro do produto (com fallback somente para campos vazios da lista antiga).
        origem = str(line.get("origem") or codes.get("origem") or legacy_profile.get("origem") or "").strip()
        raw_gtin = line.get("gtin") or codes.get("gtin") or legacy_profile.get("gtin") or ""
        unidade = str(line.get("unidade_comercial") or codes.get("unidade_comercial") or legacy_profile.get("unidade") or "").strip()
        cest = str(line.get("cest") or codes.get("cest") or legacy_profile.get("cest") or "").strip()

        required_product_fields = {"origem": ("Origem", origem), "gtin": ("GTIN", raw_gtin), "unidade": ("Unidade comercial", unidade)}
        if csosn == "500":
            required_product_fields["cest"] = ("CEST", cest)
        missing_prod = [label for label, val in required_product_fields.values() if val == ""]
        if missing_prod:
            raise FiscalError(f"{label_produto}: preencha {', '.join(missing_prod)} em Produtos e estoque.")

        gtin = normalizar_gtin(raw_gtin)
        if not re.fullmatch(r"[0-8]", origem):
            raise FiscalError(f"{label_produto}: a origem da mercadoria deve ser um dígito de 0 a 8.")
        if not 1 <= len(unidade) <= 6:
            raise FiscalError(f"{label_produto}: a unidade comercial deve ter de 1 a 6 caracteres.")
        if cest and not re.fullmatch(r"[0-9]{7}", cest):
            raise FiscalError(f"{label_produto}: o CEST deve ter exatamente 7 dígitos numéricos.")
        if not sn_activity or (is_nfe and not re.fullmatch(r"[0-9]{1,3}", sn_activity)):
            raise FiscalError(f"{label_produto}: informe a atividade do Simples Nacional (cAtivSN) no perfil tributário ou em Produtos → Configurações avançadas.")

        det = add(info, "det")
        det.set("nItem", str(i))
        line_gross = line["quantity"] * line["price_cents"]
        discount = line["discount_cents"]
        net = line_gross - discount
        if is_nfe and (len(sku) > 60 or not 2 <= len(line["name"]) <= 120 or line_gross > 999999999999999):
            raise FiscalError(f"{label_produto}: confira o código, a descrição e o valor total do item para a NF-e.")
        name = "NOTA FISCAL EMITIDA EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL" if not is_nfe and env == "2" and i == 1 else line["name"]
        u_trib = str(line.get("u_trib") or unidade).strip()
        q_trib = line.get("q_trib") if line.get("q_trib") not in (None, "") else line["quantity"]
        v_un_trib = money(line["price_cents"]) if line.get("v_un_trib") in (None, "") else line["v_un_trib"]
        fields(add(det, "prod"), cProd=sku, cEAN=gtin, xProd=name, NCM=ncm, CEST=cest or None,
               CFOP=cfop, uCom=unidade, qCom=line["quantity"], vUnCom=money(line["price_cents"]), vProd=money(line_gross),
               cEANTrib=gtin, uTrib=u_trib, qTrib=q_trib, vUnTrib=v_un_trib,
               vDesc=money(discount) if discount else None, indTot=1, cAtivSN=sn_activity)
        tax = add(det, "imposto")
        icms_group = "ICMSSN500" if csosn == "500" else "ICMSSN102"
        fields(add(add(tax, "ICMS"), icms_group), orig=origem, CSOSN=csosn)
        if pis_cst in PIS_COFINS_VALID and cofins_cst in PIS_COFINS_VALID and (is_nfe or tax_profile is not None):
            for tax_name, cst in (("PIS", pis_cst), ("COFINS", cofins_cst)):
                group = add(add(tax, tax_name), tax_name + ("NT" if cst in PIS_COFINS_NT else "Outr"))
                fields(group, CST=cst)
                if cst not in PIS_COFINS_NT:
                    fields(group, vBC="0.00", pPIS="0.00" if tax_name == "PIS" else None,
                           pCOFINS="0.00" if tax_name == "COFINS" else None, vPIS="0.00" if tax_name == "PIS" else None,
                           vCOFINS="0.00" if tax_name == "COFINS" else None)
        if rtc:
            if conf.get("regime_ibs_cbs") != "DAS":
                raise FiscalError("A NFC-e desta versão cobre o IBS/CBS recolhido no DAS (CRT 1).")
            if not ibs_cbs_cst or not ibs_cbs_class:
                raise FiscalError(f"{label_produto}: preencha CST e classificação tributária de IBS/CBS no perfil tributário ou em Configurações avançadas.")
            rates = conf.get("aliquotas_por_mes", {}).get(timestamp.strftime("%Y-%m"), {})
            group = add(tax, "IBSCBS")
            fields(group, CST=ibs_cbs_cst, cClassTrib=ibs_cbs_class)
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
    if is_nfe and gross - discounts != sale["total_cents"]:
        raise FiscalError("A soma dos itens e descontos não corresponde ao total registrado na venda.")
    totals = dict.fromkeys("vBC vICMS vICMSDeson vFCP vBCST vST vFCPST vFCPSTRet vProd vFrete vSeg vDesc vII vIPI vIPIDevol vPIS vCOFINS vOutro vNF".split(), "0.00")
    totals.update(vProd=money(gross), vDesc=money(discounts), vNF=money(gross-discounts))
    fields(add(total, "ICMSTot"), **totals)
    if rtc:
        t = add(total, "IBSCBSTot")
        add(t, "vBCIBSCBS", "0.00")
        fields(add(t, "gTribSN"), vIBSSN=money(total_ibs), vCBSSN=money(total_cbs))
        add(total, "vNFTot", money(gross-discounts))
    fields(add(info, "transp"), modFrete=freight if is_nfe else 9)
    goods_payment(info, sale, form)
    if not is_nfe:
        qr = add(root, "infNFeSupl")
        portal = "https://portalsped.fazenda.mg.gov.br/portalnfce"
        fields(qr, qrCode=f"{portal}/sistema/qrcode.xhtml?p={key}|3|{env}",
               urlChave=portal if env == "1" else "https://hportalsped.fazenda.mg.gov.br/portalnfce")
    cert = Certificado(base64.b64encode(credential.pfx), credential.password)
    return Assinatura(cert).assina_xml2(root, "NFe" + key).encode()


def xml_root(data):
    from lxml import etree
    try:
        root = etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True))
    except etree.XMLSyntaxError:
        raise FiscalError("O arquivo não contém um XML fiscal válido.") from None
    if root.getroottree().docinfo.doctype:
        raise FiscalError("O XML fiscal não pode conter declaração DOCTYPE.")
    return root


def signed_nfe55(signed, issuer, environment, *, sale_total=None):
    if not 0 < len(signed) <= MAX_XML_BYTES:
        raise FiscalError("Envie o XML assinado da NF-e de até 1 MB.")
    root = xml_root(signed)
    info = root.find(NFE + "infNFe")
    if root.tag != NFE + "NFe" or info is None or info.get("versao") != "4.00":
        raise FiscalError("Forneça o XML NFe 4.00 assinado, antes da autorização.")
    if root.prefix or root.nsmap.get(None) != NFE[1:-1]:
        raise FiscalError("Exporte e assine a NF-e com o namespace fiscal padrão, sem prefixo no elemento NFe.")
    key = info.get("Id", "").removeprefix("NFe")
    ide = info.find(NFE + "ide")
    if (not re.fullmatch(NFE_KEY, key) or info.get("Id") != "NFe" + key
            or key[20:22] != "55" or ide is None or ide.findtext(NFE + "mod") != "55"):
        raise FiscalError("O XML assinado precisa ser uma NF-e modelo 55 com chave válida.")
    if (key[:2] != "31" or ide.findtext(NFE + "cUF") != "31"
            or ide.findtext(NFE + "tpEmis") != "1"
            or info.findtext(f"{NFE}emit/{NFE}CNPJ") != issuer or key[6:20] != issuer):
        raise FiscalError("Use uma NF-e de emissão normal do CNPJ configurado em Minas Gerais.")
    if ide.findtext(NFE + "tpAmb") != environment or ide.findtext(NFE + "tpImp") != "1":
        raise FiscalError("Confira o ambiente escolhido e o leiaute DANFE A4 retrato (tpImp=1) no XML assinado.")
    series, number = (ide.findtext(NFE + field, "") for field in ("serie", "nNF"))
    if (not re.fullmatch(r"[0-9]{1,3}", series) or not re.fullmatch(r"[0-9]{1,9}", number)
            or not int(number) or key[22:34] != series.zfill(3) + number.zfill(9)):
        raise FiscalError("A série ou o número da NF-e diverge da chave.")
    reference = root.find(f"{DS}Signature/{DS}SignedInfo/{DS}Reference")
    if (reference is None or reference.get("URI") != "#NFe" + key
            or not reference.findtext(DS + "DigestValue")
            or not root.findtext(f"{DS}Signature/{DS}SignatureValue")):
        raise FiscalError("O XML precisa conter a assinatura da NF-e referenciada pela chave.")
    if sale_total is not None:
        if ide.findtext(NFE + "tpNF") != "1" or ide.findtext(NFE + "finNFe") != "1":
            raise FiscalError("Para esta venda, informe uma NF-e de saída com finalidade normal.")
        total = info.findtext(f"{NFE}total/{NFE}vNFTot") or info.findtext(f"{NFE}total/{NFE}ICMSTot/{NFE}vNF")
        if not re.fullmatch(r"[0-9]{1,13}\.[0-9]{2}", total or ""):
            raise FiscalError("O valor total da NF-e assinada é inválido.")
        if int(Decimal(total) * 100) != sale_total:
            raise FiscalError("O total do XML da NF-e diverge do total desta venda. Confira o arquivo selecionado.", 409)
    return key, int(series), int(number)


def send(cfg, credential, model, signed, consult):
    """Consulta e reenvio usam o mesmo XML assinado e a mesma identidade fiscal."""
    from lxml import etree
    from pynfsenacional.sefin import ENDPOINTS_V102
    from requests_pkcs12 import Pkcs12Adapter
    import requests

    env = ENV[cfg["ambiente"]]
    if model == "55":
        signed_nfe55(signed, issuer_cnpj(cfg), env)
    root = xml_root(signed)
    identity = (root.find(NFE + "infNFe") if model == "55" else root[0]).get("Id")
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

        host = ("nfe" if model == "55" else "nfce") if env == "1" else ("hnfe" if model == "55" else "hnfce")
        base_path = "nfe2" if model == "55" else "nfce"
        label = "NF-e" if model == "55" else "NFC-e"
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
            info = root.find(NFE + "infNFe") if model == "55" else root[0]
            fields(payload, idLote=info.findtext(f"{NFE}ide/{NFE}nNF"), indSinc=1)
            payload.append(root)
        response = request("POST", f"https://{host}.fazenda.mg.gov.br/{base_path}/services/{operation}",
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
        if (status in ("100", "150") and detail is not None
                and (model != "55" or consult or ret.findtext(NFE + "cStat") == "104")):
            digest = (root.findtext(f"{DS}Signature/{DS}SignedInfo/{DS}Reference/{DS}DigestValue")
                      if model == "55" else root.findtext(".//" + DS + "DigestValue"))
            if digest != detail.findtext(NFE + "digVal"):
                raise FiscalError("O protocolo recebido não corresponde ao XML assinado.")
            if model == "55" and (protocol.get("versao") != "4.00"
                    or detail.findtext(NFE + "tpAmb") != env or not detail.findtext(NFE + "nProt")
                    or not detail.findtext(NFE + "dhRecbto")
                    or detail.findtext(NFE + "cStat") not in ("100", "150")):
                raise FiscalError("A SEFAZ retornou um protocolo de NF-e incompleto ou de outro ambiente.")
            proc = etree.Element(NFE + "nfeProc", nsmap={None:NFE[1:-1]}, versao="4.00")
            proc.append(root)
            proc.append(protocol)
            return "autorizada", f"{label} autorizada pela SEFAZ-MG.", etree.tostring(proc, encoding="UTF-8", xml_declaration=True)
        message = (detail if detail is not None and not consult else ret).findtext(NFE + "xMotivo") or f"Consulte a {label}."
        if model == "55":
            code = status if re.fullmatch(r"[0-9]{3}", status or "") else "indisponível"
            if consult and status == "217":
                return "ausente", "SEFAZ 217. O protocolo da NF-e ainda não foi localizado.", None
            if not consult and detail is None and code in ("215", "225"):
                return "rejeitada", f"SEFAZ {code}. XML do lote rejeitado pelo esquema da NF-e.", None
            if (not consult and detail is not None and ret.findtext(NFE + "cStat") == "104"
                    and detail.findtext(NFE + "tpAmb") == env and code != "indisponível"
                    and code not in ("110", "204", "205", "218", "301", "302", "539", "999")
                    and message.casefold().startswith("rejeição")):
                return "rejeitada", f"SEFAZ {code}. NF-e rejeitada. Confira o código no emissor fiscal.", None
            return "pendente", f"SEFAZ {code}. Autorização da NF-e sem confirmação. Consulte o protocolo.", None
        if consult and status == "217":
            return "ausente", message, None
        # Somente uma rejeição inequívoca do documento permite reconstruir seu conteúdo.
        rejected = (not consult and detail is not None and status not in ("204", "539", "205", "110", "301", "302")
                    and message.casefold().startswith("rejei"))
        return ("rejeitada" if rejected else "pendente"), f"{status} · {message}", None
