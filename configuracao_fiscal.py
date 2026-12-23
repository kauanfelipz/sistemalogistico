import hashlib
import json
import os
import re
from contextlib import suppress
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

import cep_ibge
import emissao_fiscal as emissao
from fiscal import FiscalError, PIS_COFINS_VALID, PROFILE_ID_PATTERN


ISSUER_FIELDS = {
    "cnpj": ("CNPJ", 18), "razao_social": ("Razão social", 60), "ie": ("Inscrição estadual", 20),
    "logradouro": ("Logradouro", 60), "numero": ("Número do endereço", 60),
    "bairro": ("Bairro", 60), "municipio": ("Município", 60), "uf": ("UF", 2),
    "ibge": ("Código IBGE do município", 7), "cep": ("CEP", 9),
}
TAX_PROFILE_FIELDS = (
    "id", "nome", "tipo", "cfop_interno", "cfop_interestadual",
    "icms_code", "pis_cst", "cofins_cst", "sn_activity", "ibs_cbs_cst", "ibs_cbs_class",
)
NUMBER_FIELDS = ("serie", "primeiro_numero")
REGIME_FIELDS = {"opSimpNac": ("Opção pelo Simples Nacional", 1, 3),
                 "regApTribSN": ("Apuração no Simples Nacional", 1, 3),
                 "regEspTrib": ("Regime especial de tributação", 0, 99),
                 "regApIBSCBSSN": ("Regime de apuração do IBS/CBS na NFS-e", 1, 3)}
TAX_NUMBERS = {"tribISSQN": ("Tributação do ISS", 1, 4), "tpRetISSQN": ("Retenção do ISS", 1, 3),
               "tpRetPisCofins": ("Retenção do PIS/COFINS", 0, 9)}
TAX_RATES = {"pTotTribSN": "Percentual aproximado de tributos do Simples", "pAliq": "Alíquota do ISS"}
TOTAL_RATES = {"pTotTribFed": "Tributos federais", "pTotTribEst": "Tributos estaduais", "pTotTribMun": "Tributos municipais"}
PRODUCT_FIELDS = ("origem", "gtin", "unidade", "cest")


def mapping(value):
    return value if isinstance(value, dict) else {}


def section(data, key):
    result = data.get(key)
    if not isinstance(result, dict):
        raise FiscalError("A configuração fiscal veio incompleta. Reabra o formulário e tente novamente.")
    return result


def select(data, keys):
    return {key: data[key] for key in keys if key in data}


def revision(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def editor(path):
    try:
        from pynfsenacional.config import LEIAUTES, normalizar_leiaute
    except ImportError:
        raise FiscalError("Instale as dependências fiscais de requirements.txt no servidor.", 503) from None

    config = emissao.read_settings(path, allow_missing=True)
    nfce, nfse, nfe = (mapping(config.get(key)) for key in ("nfce", "nfse", "nfe"))
    taxes = mapping(nfse.get("tributos"))
    raw_profiles = config.get("perfis_tributarios")
    profiles = [select(mapping(entry), TAX_PROFILE_FIELDS) for entry in raw_profiles if isinstance(entry, dict)] if isinstance(raw_profiles, list) else []
    issuer_data = select(mapping(config.get("emitente")), ISSUER_FIELDS)
    return {
        "revision": revision(config), "layouts": LEIAUTES,
        "settings": {
            "ambiente": config.get("ambiente") or "homologacao",
            emissao.HOMOLOGATION_START: config.get(emissao.HOMOLOGATION_START, ""),
            "emitente": issuer_data,
            "perfis_tributarios": profiles,
            "nfe": select(nfe, (*NUMBER_FIELDS, "crt", "pis_cst", "cofins_cst")),
            "nfce": {
                **select(nfce, (*NUMBER_FIELDS, "regime_ibs_cbs", "incluir_ibs_cbs")),
                "produtos": [{"sku": key, **select(mapping(value), PRODUCT_FIELDS)}
                             for key, value in mapping(nfce.get("produtos")).items()],
                "aliquotas_por_mes": [{"mes": key, **select(mapping(value), ("IBS", "CBS"))}
                                      for key, value in mapping(nfce.get("aliquotas_por_mes")).items()],
            },
            "nfse": {
                **select(nfse, (*NUMBER_FIELDS, "inscricao_municipal")),
                "leiaute": normalizar_leiaute(str(nfse.get("leiaute") or "")) or "20261208",
                "regime": select(mapping(nfse.get("regime")), REGIME_FIELDS),
                "tributos": {**select(taxes, (*TAX_NUMBERS, *TAX_RATES, "piscofins_cst")),
                             "pTotTrib": select(mapping(taxes.get("pTotTrib")), TOTAL_RATES)},
            },
        },
    }


def value(data, key, label, maximum, *, pattern=None, required=False):
    raw = data.get(key, "")
    if not isinstance(raw, str):
        raise FiscalError(f"Confira o campo {label}.")
    text = raw.strip()
    if required and not text:
        raise FiscalError(f"Preencha {label}.")
    if len(text) > maximum or (text and pattern and not re.fullmatch(pattern, text)):
        raise FiscalError(f"Confira o campo {label}.")
    return text


def number(data, key, label, minimum, maximum):
    text = value(data, key, label, 18, pattern=r"[0-9]+")
    if not text:
        return None
    result = int(text)
    if not minimum <= result <= maximum:
        raise FiscalError(f"Informe {label} entre {minimum} e {maximum}.")
    return result


def percent(data, key, label, *, required=False):
    text = value(data, key, label, 8, pattern=r"[0-9]{1,3}([.,][0-9]{1,4})?", required=required).replace(",", ".")
    if text and Decimal(text) > 100:
        raise FiscalError(f"Informe {label} entre 0 e 100%.")
    return text


def merge(current, updates):
    result = mapping(current).copy()
    for key, field in updates.items():
        if field is None or field == "":
            result.pop(key, None)
        else:
            result[key] = field
    return result


def numbering(data, model, label):
    max_series, max_number = emissao.NUMBER_LIMITS[model]
    series = number(data, "serie", f"a série da {label}", 1, max_series)
    first = number(data, "primeiro_numero", f"o primeiro número da {label}", 1, max_number)
    if (series is None) != (first is None):
        raise FiscalError(f"Preencha a série e o primeiro número da {label} juntos.")
    return dict(zip(NUMBER_FIELDS, (series, first)))


def table(data, group, key, label, pattern, validator, existing):
    entries = data.get(group)
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise FiscalError(f"Confira os dados de {label}.")
    table = {}
    for entry in entries:
        name = value(entry, key, label, 40, pattern=pattern, required=True)
        if name in table:
            raise FiscalError(f"Há duas linhas com {label} igual a {name}.")
        table[name] = merge(mapping(existing).get(name), validator(entry))
    return table


def product_fields(entry):
    return {
        "origem": value(entry, "origem", "Origem do produto", 1, pattern=r"[0-8]", required=True),
        "gtin": value(entry, "gtin", "GTIN", 14, pattern=r"SEM GTIN|[0-9]{8}|[0-9]{12,14}", required=True),
        "unidade": value(entry, "unidade", "Unidade comercial", 6, required=True),
        "cest": value(entry, "cest", "CEST", 7, pattern=r"[0-9]{7}"),
    }


def _slug_profile(nome):
    base = cep_ibge.normalizar_texto(nome)
    slug = re.sub(r"[^a-z0-9]+", "-", base).strip("-")[:40]
    return slug or "perfil"


def tax_profiles_settings(data):
    entries = data.get("perfis_tributarios")
    if entries is None:
        return None
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise FiscalError("Confira os perfis tributários informados.")
    seen = set()
    profiles = []
    for entry in entries:
        nome = value(entry, "nome", "Nome do perfil tributário", 60, required=True)
        raw_id = value(entry, "id", "Identificador do perfil tributário", 40).lower()
        profile_id = raw_id or _slug_profile(nome)
        if not PROFILE_ID_PATTERN.fullmatch(profile_id):
            raise FiscalError(f"Confira o identificador do perfil tributário '{nome}'.")
        if profile_id in seen:
            raise FiscalError(f"Há dois perfis tributários com o mesmo identificador: {profile_id}.")
        seen.add(profile_id)
        tipo = value(entry, "tipo", "Tipo do perfil tributário", 20) or "mercadoria"
        if tipo not in ("mercadoria", "servico"):
            raise FiscalError(f"O tipo do perfil '{nome}' deve ser mercadoria ou servico.")
        cfop_in = re.sub(r"[.\s]", "", value(entry, "cfop_interno", f"CFOP interno de {nome}", 5))
        cfop_out = re.sub(r"[.\s]", "", value(entry, "cfop_interestadual", f"CFOP interestadual de {nome}", 5))
        icms_code = value(entry, "icms_code", f"CSOSN/CST ICMS de {nome}", 3, pattern=r"[0-9]{2,3}")
        pis_cst = value(entry, "pis_cst", f"CST de PIS de {nome}", 2)
        cofins_cst = value(entry, "cofins_cst", f"CST de COFINS de {nome}", 2)
        sn_activity = value(entry, "sn_activity", f"Atividade SN de {nome}", 3, pattern=r"[0-9]{1,3}")
        ibs_cbs_cst = value(entry, "ibs_cbs_cst", f"CST IBS/CBS de {nome}", 3, pattern=r"[0-9]{3}")
        ibs_cbs_class = value(entry, "ibs_cbs_class", f"cClassTrib de {nome}", 6, pattern=r"[0-9]{6}")
        if tipo == "mercadoria":
            if cfop_in and not re.fullmatch(r"5[0-9]{3}", cfop_in):
                raise FiscalError(f"{nome}: o CFOP interno deve ter 4 dígitos começando com 5 (ex.: 5102 ou 5405).")
            if cfop_out and not re.fullmatch(r"6[0-9]{3}", cfop_out):
                raise FiscalError(f"{nome}: o CFOP interestadual deve ter 4 dígitos começando com 6 (ex.: 6102).")
        if pis_cst and pis_cst not in PIS_COFINS_VALID:
            raise FiscalError(f"{nome}: CST de PIS inválido. Use 04 a 09, 49 ou 99.")
        if cofins_cst and cofins_cst not in PIS_COFINS_VALID:
            raise FiscalError(f"{nome}: CST de COFINS inválido. Use 04 a 09, 49 ou 99.")
        profile = {"id": profile_id, "nome": nome, "tipo": tipo}
        for key, val in (
            ("cfop_interno", cfop_in),
            ("cfop_interestadual", cfop_out),
            ("icms_code", icms_code),
            ("pis_cst", pis_cst),
            ("cofins_cst", cofins_cst),
            ("sn_activity", sn_activity),
            ("ibs_cbs_cst", ibs_cbs_cst),
            ("ibs_cbs_class", ibs_cbs_class),
        ):
            if val:
                profile[key] = val
        profiles.append(profile)
    return profiles


def nfce_settings(current, data, issuer):
    numbers = numbering(data, "65", "NFC-e")
    if numbers["serie"] is not None:
        for key in ("ie", "logradouro", "numero", "bairro", "cep"):
            if not issuer.get(key):
                raise FiscalError(f"Preencha {ISSUER_FIELDS[key][0]} no cadastro do emitente para configurar a NFC-e.")
    regime = value(data, "regime_ibs_cbs", "Regime do IBS/CBS da NFC-e", 20)
    if regime not in ("", "DAS", "REGULAR"):
        raise FiscalError("Confira o regime do IBS/CBS da NFC-e.")
    include = data.get("incluir_ibs_cbs", False)
    if type(include) is not bool:
        raise FiscalError("Confira a opção de inclusão do IBS/CBS da NFC-e.")
    if include and regime != "DAS":
        raise FiscalError("A inclusão do IBS/CBS na NFC-e deste programa exige o regime DAS.")
    if "produtos" in data:
        products = table(data, "produtos", "sku", "Código do produto", None,
                         product_fields, current.get("produtos"))
    else:
        products = mapping(current.get("produtos")).copy()
    rates = table(data, "aliquotas_por_mes", "mes", "Mês da alíquota", r"[0-9]{4}-(0[1-9]|1[0-2])",
                  lambda item: {key: percent(item, key, f"Alíquota de {key}", required=True) for key in ("IBS", "CBS")},
                  current.get("aliquotas_por_mes"))
    return merge(current, {**numbers, "regime_ibs_cbs": regime, "incluir_ibs_cbs": include,
                           "produtos": products, "aliquotas_por_mes": rates})


def nfse_settings(current, data, layouts):
    regime = section(data, "regime")
    taxes = section(data, "tributos")
    totals = section(taxes, "pTotTrib")
    numbers = numbering(data, "NFSe", "NFS-e")
    regime = {key: number(regime, key, *spec) for key, spec in REGIME_FIELDS.items()}
    fields = {key: number(taxes, key, *spec) for key, spec in TAX_NUMBERS.items()}
    fields.update({key: percent(taxes, key, label) for key, label in TAX_RATES.items()})
    fields["piscofins_cst"] = value(taxes, "piscofins_cst", "CST de PIS/COFINS", 2, pattern=r"[0-9]{2}")
    rates = {key: percent(totals, key, label) for key, label in TOTAL_RATES.items()}
    if any(rates.values()) and (regime["opSimpNac"] != 1 or not all(rates.values())):
        raise FiscalError("Preencha os três percentuais aproximados de tributos juntos para NFS-e de não optante.")
    fields["pTotTrib"] = rates if any(rates.values()) else None
    if numbers["serie"] is not None:
        if regime["opSimpNac"] is None:
            raise FiscalError("Selecione a opção pelo Simples Nacional para configurar a NFS-e.")
        if regime["opSimpNac"] == 3 and not fields["pTotTribSN"]:
            raise FiscalError("Preencha o percentual aproximado de tributos do Simples para a NFS-e.")
    layout = value(data, "leiaute", "Leiaute da NFS-e", 30) or "20261208"
    if layout not in layouts:
        raise FiscalError("Selecione um leiaute da NFS-e disponível no programa.")
    im = value(data, "inscricao_municipal", "Inscrição municipal", 30)
    return merge(current, {**numbers, "leiaute": layout, "inscricao_municipal": im,
                           "regime": merge(current.get("regime"), regime),
                           "tributos": merge(current.get("tributos"), fields)})


def save(path, submitted):
    current = emissao.read_settings(path, allow_missing=True)
    if submitted.get("revision") != revision(current):
        raise FiscalError("A configuração fiscal mudou. Feche o formulário e abra novamente para atualizar os dados.", 409)
    data = section(submitted, "settings")
    environment = value(data, "ambiente", "Ambiente de emissão", 20, required=True)
    if environment not in emissao.ENV:
        raise FiscalError("Selecione homologação ou produção.")
    if environment == "producao" and environment != current.get("ambiente") and submitted.get("confirm_production") is not True:
        raise FiscalError("Confirme a mudança do ambiente para produção.")
    test_start = value(data, emissao.HOMOLOGATION_START, "Início dos testes com IBS/CBS", 10)
    if test_start:
        emissao.parse_homologation_start(test_start)
    issuer = section(data, "emitente")
    issuer = {key: value(issuer, key, *spec) for key, spec in ISSUER_FIELDS.items()}
    issuer["cnpj"] = re.sub(r"[./\s-]", "", issuer["cnpj"]).upper()
    issuer["ie"] = re.sub(r"[.\s-]", "", issuer["ie"])
    issuer["cep"] = re.sub(r"[.\s-]", "", issuer["cep"])
    issuer["uf"] = issuer["uf"].upper()
    value(issuer, "razao_social", "Razão social", 60, required=True)
    value(issuer, "ie", "Inscrição estadual", 14, pattern=r"[0-9]+")
    value(issuer, "cep", "CEP", 8, pattern=r"[0-9]{8}")
    if issuer["uf"] and issuer["uf"] not in cep_ibge.UF_CODES:
        raise FiscalError("Informe uma sigla de UF válida para o emitente.")
    if issuer["ibge"]:
        issuer["ibge"] = cep_ibge.validar_codigo_ibge(issuer["ibge"], issuer["uf"])
    elif issuer["uf"] and issuer["municipio"]:
        resolvido = cep_ibge.resolver_municipio_ibge(issuer["uf"], issuer["municipio"])
        if resolvido:
            issuer["ibge"] = resolvido["ibge"]
            issuer["municipio"] = resolvido["municipio"]
    cnpj = emissao.issuer_cnpj({"emitente": issuer})
    from pynfsenacional.config import LEIAUTES

    profiles = tax_profiles_settings(data)
    if profiles is None:
        profiles = current.get("perfis_tributarios")
    nfe = current.get("nfe")
    if "nfe" in data:
        section55 = section(data, "nfe")
        pis_required = not profiles
        nfe = merge(mapping(nfe), {
            **numbering(section55, "55", "NF-e 55"),
            "crt": value(section55, "crt", "regime da NF-e 55", 1, pattern="1"),
            "pis_cst": value(section55, "pis_cst", "CST de PIS da NF-e 55", 2, pattern=r"0[4-9]|49|99", required=pis_required),
            "cofins_cst": value(section55, "cofins_cst", "CST de COFINS da NF-e 55", 2, pattern=r"0[4-9]|49|99", required=pis_required),
        })
    cfg = merge(current, {
        "ambiente": environment, emissao.HOMOLOGATION_START: test_start, "emitente": merge(current.get("emitente"), issuer),
        "perfis_tributarios": profiles if profiles is not None else [],
        "nfce": nfce_settings(mapping(current.get("nfce")), section(data, "nfce"), issuer),
        "nfe": nfe,
        "nfse": nfse_settings(mapping(current.get("nfse")), section(data, "nfse"), LEIAUTES),
    })
    old_cnpj = mapping(current.get("emitente")).get("cnpj")
    if old_cnpj and old_cnpj != cnpj:
        cfg.pop("certificado", None)
    write(path, cfg)


def write(path, config):
    staged = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".fiscal-", delete=False) as file:
            staged = Path(file.name)
            json.dump(config, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(staged, path)
        staged = None
    except (OSError, UnicodeError):
        raise FiscalError("Não foi possível salvar a configuração fiscal no computador da loja.", 503) from None
    finally:
        if staged is not None:
            with suppress(OSError):
                staged.unlink()
