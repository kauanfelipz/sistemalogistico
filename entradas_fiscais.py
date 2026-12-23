import base64
import gzip
import io
import json
import logging
import re
import unicodedata
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

import emissao_fiscal as emissao
import fiscal
from fiscal import FiscalError, MAX_XML_BYTES, NFE, NFE_KEY


LOGGER = logging.getLogger(__name__)
DISTRIBUTION_URLS = {
    "1": "https://www1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx",
    "2": "https://hom1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx",
}
SCIENCE_URL = "https://www.nfe.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx"
SCIENCE_EVENT = "210210"
UF_CODES = dict(zip(
    "RO AC AM RR PA AP TO MA PI CE RN PB PE AL SE BA MG ES RJ SP PR SC RS MS MT GO DF".split(),
    "11 12 13 14 15 16 17 21 22 23 24 25 26 27 28 29 31 32 33 35 41 42 43 50 51 52 53".split(),
))
WAIT_SECONDS = 60 * 60
KEY_QUERIES_PER_HOUR = 20
NSU_PATTERN = r"[0-9]{1,15}"
DFE_REASONS = {
    "108": "Serviço paralisado momentaneamente (curto prazo)",
    "109": "Serviço paralisado sem previsão",
    "137": "Nenhum documento localizado",
    "138": "Documento(s) localizado(s)",
    "217": "NF-e inexistente para a chave de acesso informada",
    "236": "Chave de acesso com dígito verificador inválido",
    "252": "Ambiente informado diverge do ambiente de recebimento",
    "280": "Certificado transmissor inválido",
    "281": "Certificado transmissor fora do período de validade",
    "283": "Erro na cadeia de certificação do transmissor",
    "284": "Certificado transmissor revogado",
    "589": "Número do NSU informado superior ao maior NSU do Ambiente Nacional",
    "593": "CNPJ-base consultado diverge do certificado digital",
    "632": "NF-e fora da janela de 90 dias para download",
    "640": "O CNPJ consultado não consta como destinatário ou outro ator autorizado na NF-e",
    "641": "A NF-e de saída está indisponível no DF-e para o emitente. Consulte o armazenamento local",
    "653": "NF-e cancelada, arquivo indisponível para download",
    "654": "NF-e denegada, arquivo indisponível para download",
    "656": "Consumo indevido",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS supplier_notes (
    id INTEGER PRIMARY KEY, access_key TEXT NOT NULL, destination TEXT NOT NULL,
    number TEXT NOT NULL, supplier TEXT NOT NULL, supplier_doc TEXT NOT NULL, issued_on TEXT NOT NULL,
    amount_cents INTEGER, state TEXT NOT NULL, xml BLOB, items TEXT, UNIQUE(destination,access_key)
);
CREATE TABLE IF NOT EXISTS supplier_verified (note_id INTEGER PRIMARY KEY REFERENCES supplier_notes(id));
CREATE INDEX IF NOT EXISTS supplier_notes_destination ON supplier_notes(destination, issued_on, id);
CREATE TABLE IF NOT EXISTS supplier_note_blocks (
    destination TEXT NOT NULL, access_key TEXT NOT NULL, state TEXT NOT NULL,
    PRIMARY KEY (destination, access_key)
);
CREATE TABLE IF NOT EXISTS supplier_sync (
    destination TEXT PRIMARY KEY, last_nsu INTEGER NOT NULL DEFAULT 0, retry_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS supplier_query_result (
    destination TEXT PRIMARY KEY, checked_at INTEGER NOT NULL, message TEXT NOT NULL, failed INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS supplier_key_queries (
    id INTEGER PRIMARY KEY, destination TEXT NOT NULL, queried_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS supplier_key_queries_time ON supplier_key_queries(destination, queried_at);
CREATE TABLE IF NOT EXISTS stock_receipts (
    id INTEGER PRIMARY KEY, request_key TEXT NOT NULL UNIQUE, access_key TEXT UNIQUE,
    destination TEXT, supplier TEXT NOT NULL, received_on TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_receipt_items (
    receipt_id INTEGER NOT NULL REFERENCES stock_receipts(id), line INTEGER NOT NULL,
    product_id INTEGER NOT NULL REFERENCES products(id), name TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK(quantity > 0), cost_cents INTEGER CHECK(cost_cents >= 0),
    PRIMARY KEY (receipt_id, line)
);
"""


@dataclass
class Distribution:
    status: str
    cursor: int
    wait: bool = False
    documents: int = 0
    notes: list = field(default_factory=list)
    blocks: dict = field(default_factory=dict)
    unreadable: int = 0
    message: str = ""
    maximum: int | None = None
    other_xml: bytes | None = None


def key_model_55(value):
    return isinstance(value, str) and re.fullmatch(NFE_KEY, value) and value[20:22] == "55"


def normalize_query_key(value):
    if not isinstance(value, str) or len(value) > 256:
        raise FiscalError("Informe a chave de acesso da NF-e em texto.")
    key = re.sub(r"[^0-9]", "", value)
    if len(key) != 44:
        raise FiscalError("A chave de acesso deve conter exatamente 44 dígitos.")
    if key[20:22] != "55":
        if key[20:22] == "65":
            raise FiscalError("A chave é de uma NFC-e modelo 65. A consulta espera uma NF-e modelo 55.")
        raise FiscalError("A chave de acesso precisa ser de uma NF-e modelo 55.")
    total = sum(int(digit) * (2 + index % 8) for index, digit in enumerate(reversed(key[:-1])))
    check_digit = 11 - total % 11
    if (key[:2] not in UF_CODES.values() or not 1 <= int(key[4:6]) <= 12
            or key[-1] != str(check_digit if check_digit < 10 else 0)):
        raise FiscalError("A chave de acesso da NF-e é inválida. Confira os dígitos no DANFE.")
    return key


def distribution_environment(cfg):
    section = cfg.get("dfe", {})
    environment = section.get("ambiente", cfg.get("ambiente")) if isinstance(section, dict) else None
    if not isinstance(environment, str) or environment not in emissao.ENV:
        raise FiscalError("Defina o ambiente da distribuição DF-e na configuração fiscal.")
    return emissao.ENV[environment]


def author_uf(cfg):
    issuer = cfg.get("emitente", {})
    uf = issuer.get("uf", "MG") if isinstance(issuer, dict) else None
    code = UF_CODES.get(uf.strip().upper()) if isinstance(uf, str) else None
    if code is None:
        raise FiscalError("Informe uma sigla de UF válida no cadastro do emitente para consultar DF-e.")
    return code


def date_from_xml(text):
    try:
        return datetime.fromisoformat((text or "").replace("Z", "+00:00")).date().isoformat()
    except (TypeError, ValueError):
        raise FiscalError("A data da NF-e recebida é inválida.") from None


def amount(text):
    if not re.fullmatch(r"[0-9]{1,15}(\.[0-9]{1,10})?", text or ""):
        raise FiscalError("Os valores ou as quantidades da NF-e recebida são inválidos.")
    return Decimal(text)


def cents(value):
    return int((value * 100).to_integral_value(rounding=ROUND_HALF_UP))


def note_item(det):
    prod = det.find(NFE + "prod")
    if prod is None:
        raise FiscalError("A NF-e possui um item sem dados do produto.")
    def field(name):
        return prod.findtext(NFE + name, "").strip()

    line, name = det.get("nItem", ""), field("xProd")
    qty = amount(field("qCom"))
    price = amount(field("vProd")) - amount(field("vDesc") or "0")
    if not re.fullmatch(r"[1-9][0-9]{0,2}", line) or not name or qty <= 0 or price < 0:
        raise FiscalError("Confira os itens do XML da NF-e recebida.")
    cost = cents(price / qty)
    raw_gtin = field("cEAN").upper()
    if raw_gtin == "SEM GTIN" or re.fullmatch(r"(?:[0-9]{8}|[0-9]{12,14})", raw_gtin):
        gtin = raw_gtin
    else:
        gtin = ""
    raw_cest = re.sub(r"[.\s-]", "", field("CEST"))
    cest = raw_cest if re.fullmatch(r"[0-9]{7}", raw_cest) else ""
    origem = ""
    icms = det.find(f"{NFE}imposto/{NFE}ICMS")
    if icms is not None:
        for group in icms:
            found = group.findtext(NFE + "orig", "").strip()
            if re.fullmatch(r"[0-8]", found):
                origem = found
                break
    raw_ncm = re.sub(r"[.\s-]", "", field("NCM"))
    ncm = raw_ncm if re.fullmatch(r"[0-9]{8}", raw_ncm) else ""
    unidade = field("uCom").strip().upper()[:6]
    # Nao copiamos CFOP, CSOSN, CST, PIS ou COFINS da entrada para a saida.
    return {"line": int(line), "name": name[:120], "sku": field("cProd")[:60],
            "qty": format(qty, "f"), "unit": field("uCom")[:10], "unidade_comercial": unidade,
            "ncm": ncm, "gtin": gtin, "cest": cest, "origem": origem,
            "cost_cents": cost if cost <= 999_999_999 else None}


def read_note(xml, destination, *, root=None, environment="1"):
    root = fiscal.xml_tree(xml) if root is None else root
    info = root.find(f"{NFE}NFe/{NFE}infNFe")
    if root.tag != NFE + "nfeProc" or info is None:
        raise FiscalError("Envie o XML completo da NF-e de compra, com protocolo de autorização.")
    note = fiscal.document_metadata(root)
    if note["model"] != "55" or note["environment"] != environment:
        raise FiscalError("O modelo ou o ambiente do XML de compra diverge da consulta NF-e.")
    if info.findtext(f"{NFE}dest/{NFE}CNPJ") != destination:
        raise FiscalError("O destinatário da NF-e é diferente do CNPJ cadastrado na loja.")
    supplier_doc = info.findtext(f"{NFE}emit/{NFE}CNPJ") or info.findtext(f"{NFE}emit/{NFE}CPF", "")
    if (supplier_doc == destination or not supplier_doc or supplier_doc.zfill(14) != note["key"][6:20]):
        raise FiscalError("A NF-e precisa ser de um fornecedor identificado na chave de acesso.")
    items = [note_item(det) for det in info.findall(NFE + "det")]
    if not items or len({item["line"] for item in items}) != len(items):
        raise FiscalError("A NF-e precisa conter itens com numeração própria.")
    return {"access_key": note["key"], "destination": destination, "number": note["number"],
            "supplier": info.findtext(f"{NFE}emit/{NFE}xNome") or supplier_doc, "supplier_doc": supplier_doc,
            "issued_on": date_from_xml(info.findtext(f"{NFE}ide/{NFE}dhEmi") or info.findtext(f"{NFE}ide/{NFE}dEmi")),
            "amount_cents": cents(amount(info.findtext(f"{NFE}total/{NFE}ICMSTot/{NFE}vNF"))),
            "state": "disponivel", "xml": xml, "items": json.dumps(items, ensure_ascii=False)}


def read_summary(root, destination):
    key = root.findtext(NFE + "chNFe")
    status = {"1": "resumo", "2": "denegada", "3": "cancelada"}.get(root.findtext(NFE + "cSitNFe"))
    if not key_model_55(key) or key[6:20] == destination or not status:
        return None
    supplier_doc = root.findtext(NFE + "CNPJ") or root.findtext(NFE + "CPF") or key[6:20]
    return {"access_key": key, "destination": destination, "number": str(int(key[25:34])),
            "supplier": root.findtext(NFE + "xNome") or supplier_doc, "supplier_doc": supplier_doc,
            "issued_on": date_from_xml(root.findtext(NFE + "dhEmi")),
            "amount_cents": cents(amount(root.findtext(NFE + "vNF"))), "state": status, "xml": None, "items": None}


def save_note(db, note, *, from_sefaz=False):
    official_xml = bool(from_sefaz and note["xml"] is not None)
    if note["state"] in ("denegada", "cancelada"):
        block_note(db, note["destination"], note["access_key"], note["state"])
    db.execute("""
        INSERT INTO supplier_notes (access_key,destination,number,supplier,supplier_doc,issued_on,amount_cents,state,xml,items)
        VALUES (:access_key,:destination,:number,:supplier,:supplier_doc,:issued_on,:amount_cents,:state,:xml,:items)
        ON CONFLICT(destination,access_key) DO UPDATE SET number=excluded.number, supplier=excluded.supplier,
            supplier_doc=excluded.supplier_doc, issued_on=excluded.issued_on, amount_cents=excluded.amount_cents,
            state=excluded.state, xml=excluded.xml, items=excluded.items
        WHERE excluded.xml IS NOT NULL AND (supplier_notes.xml IS NULL OR (:official_xml AND NOT EXISTS (
            SELECT 1 FROM supplier_verified WHERE note_id=supplier_notes.id
        )))
    """, {**note, "official_xml": official_xml})
    identifier = db.execute("SELECT id FROM supplier_notes WHERE access_key=? AND destination=?",
                      (note["access_key"], note["destination"])).fetchone()["id"]
    if official_xml:
        db.execute("INSERT OR IGNORE INTO supplier_verified VALUES (?)", (identifier,))
    return identifier


def block_note(db, destination, key, state):
    db.execute("INSERT OR REPLACE INTO supplier_note_blocks(destination,access_key,state) VALUES (?,?,?)",
               (destination, key, state))


def note_detail(db, destination, identifier):
    row = db.execute("""SELECT n.*, n.id IN (SELECT note_id FROM supplier_verified) AS verified, COALESCE(b.state,n.state) AS fiscal_state, r.id AS receipt_id
                        FROM supplier_notes n LEFT JOIN supplier_note_blocks b USING(destination,access_key)
                        LEFT JOIN stock_receipts r ON r.access_key=n.access_key
                        WHERE n.id=? AND n.destination=?""", (identifier, destination)).fetchone()
    if row is None:
        raise FiscalError("NF-e de fornecedor não encontrada para este CNPJ.", 404)
    return dict(row)


def list_entries(db, destination, search):
    notes = db.execute("""SELECT n.id,n.access_key,n.issued_on,n.number,n.supplier,n.supplier_doc,n.amount_cents,
                            n.id IN (SELECT note_id FROM supplier_verified) AS verified, n.xml IS NOT NULL AS has_xml, COALESCE(b.state,n.state) AS fiscal_state, r.id AS receipt_id
                        FROM supplier_notes n LEFT JOIN supplier_note_blocks b USING(destination,access_key)
                        LEFT JOIN stock_receipts r ON r.access_key=n.access_key
                        WHERE n.destination=? AND (?='' OR instr(casefold(n.supplier || ' ' || n.supplier_doc || ' ' || n.access_key || ' ' || n.number),?)>0)
                        ORDER BY n.issued_on DESC,n.id DESC LIMIT 100""", (destination, search, search))
    receipts = db.execute("""SELECT r.id,r.access_key,r.supplier,r.received_on,COUNT(i.line) AS lines,
                              SUM(i.quantity) AS quantity, SUM(i.quantity*i.cost_cents) AS known_cost_cents,
                              SUM(i.cost_cents IS NULL) AS items_without_cost
                          FROM stock_receipts r JOIN stock_receipt_items i ON i.receipt_id=r.id
                          WHERE (r.destination IS NULL OR r.destination=?) AND
                                (?='' OR instr(casefold(r.supplier || ' ' || COALESCE(r.access_key,'') || ' ' || r.id),?)>0)
                          GROUP BY r.id ORDER BY r.received_on DESC,r.id DESC LIMIT 100""", (destination, search, search))
    state = db.execute("SELECT retry_at FROM supplier_sync WHERE destination=?", (destination,)).fetchone()
    last = db.execute("SELECT checked_at,message,failed FROM supplier_query_result WHERE destination=?", (destination,)).fetchone()
    return {"destination": destination, "notes": [dict(row) for row in notes],
            "receipts": [dict(row) for row in receipts], "retry_at": state["retry_at"] if state else 0,
            "last_query": dict(last) if last else None}


def soap_call(cfg, credential, url, service, method, payload, *, wrap_operation=False):
    try:
        import requests
        from lxml import etree
        from requests_pkcs12 import Pkcs12Adapter
    except ImportError:
        raise FiscalError("Instale as dependências fiscais do servidor.", 503) from None

    soap = "{" + emissao.SOAP + "}"
    namespace = emissao.WSDL + service
    ws = "{" + namespace + "}"
    # O evento usa canonicalização inclusiva. Um prefixo SOAP herdado alteraria a assinatura.
    envelope = etree.Element(soap + "Envelope", nsmap={None: emissao.SOAP})
    body = etree.SubElement(envelope, soap + "Body")
    parent = etree.SubElement(body, ws + method) if wrap_operation else body
    param = etree.SubElement(parent, ws + "nfeDadosMsg", nsmap={None: namespace})
    param.append(payload)
    headers = {"Content-Type": f'application/soap+xml; charset=utf-8; action="{namespace}/{method}"'}
    verify = cfg.get("ca_bundle", True)
    if verify is not True and (not isinstance(verify, str) or not verify):
        raise FiscalError("Confira o caminho do arquivo de autoridades certificadoras.")
    try:
        adapter = Pkcs12Adapter(pkcs12_data=credential.pfx, pkcs12_password=credential.password)
    except (OSError, ValueError):
        raise FiscalError("O certificado A1 não pôde ser carregado para a conexão TLS. Confira o arquivo, a senha e a validade.", 503) from None
    try:
        with requests.Session() as client:
            client.mount(url, adapter)
            with client.post(url, data=etree.tostring(envelope, encoding="UTF-8", xml_declaration=True),
                             headers=headers, verify=verify, timeout=(8, 35), allow_redirects=False, stream=True) as response:
                if response.status_code != 200:
                    raise FiscalError(f"O serviço fiscal retornou HTTP {response.status_code}.", 502)
                received = bytearray()
                for part in response.iter_content(64 * 1024):
                    received.extend(part)
                    if len(received) > 20 * MAX_XML_BYTES:
                        raise FiscalError("A resposta do serviço fiscal excedeu o tamanho permitido.", 502)
                return received
    except requests.exceptions.SSLError:
        raise FiscalError("Falha de TLS com a SEFAZ. Confira o certificado A1 e a cadeia de autoridades certificadoras.", 502) from None
    except (requests.RequestException, OSError):
        raise FiscalError("Falha de rede no serviço fiscal da SEFAZ. Confira a conexão do servidor.", 502) from None


def request_batch(cfg, credential, destination, nsu, *, access_key=None):
    from lxml import etree

    environment = distribution_environment(cfg)
    data = etree.Element(NFE + "distDFeInt", nsmap={None: NFE[1:-1]}, versao="1.01")
    emissao.fields(data, tpAmb=environment, cUFAutor=author_uf(cfg), CNPJ=destination)
    if access_key is not None:
        access_key = normalize_query_key(access_key)
        emissao.fields(emissao.add(data, "consChNFe"), chNFe=access_key)
    else:
        emissao.fields(emissao.add(data, "distNSU"), ultNSU=f"{nsu:015d}")
    response = soap_call(cfg, credential, DISTRIBUTION_URLS[environment], "NFeDistribuicaoDFe", "nfeDistDFeInteresse",
                         data, wrap_operation=True)
    return decode_reply(response, destination, nsu, access_key=access_key, environment=environment)


def logged_reason(code, received):
    # O xMotivo é texto externo e pode repetir dados da requisição. Só registre motivos conhecidos.
    def normalized(value):
        folded = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().casefold()
        return " ".join(folded.removeprefix("rejeicao:").split())

    known = DFE_REASONS.get(code)
    if known and received and len(received) <= 255:
        allowed = {normalized(known)}
        if code == "138":
            allowed.update(("documento localizado", "documentos localizados"))
        if normalized(received) in allowed:
            return known
    return "suprimido"


def log_document(doc, size):
    nsu, schema = doc.get("NSU", ""), doc.get("schema", "")
    if not re.fullmatch(NSU_PATTERN, nsu):
        nsu = "-"
    if not re.fullmatch(r"(?:resNFe|procNFe|resEvento|procEvento(?:NFe|CTe|MDFe)?)_v[0-9]\.[0-9]{2}\.xsd", schema):
        schema = "outro"
    LOGGER.info("DF-e docZip NSU=%s schema=%s bytes_descompactados=%s", nsu, schema, size)


def decode_reply(payload, destination, nsu, *, access_key=None, environment="1"):
    root = fiscal.xml_tree(payload)
    reply = root if root.tag == NFE + "retDistDFeInt" else root.find(f".//{NFE}retDistDFeInt")
    if reply is None:
        raise FiscalError("A SEFAZ não retornou uma resposta válida da distribuição de NF-e.", 502)
    code = reply.findtext(NFE + "cStat", "").strip()
    last = reply.findtext(NFE + "ultNSU", "")
    maximum = reply.findtext(NFE + "maxNSU", "")
    docs = reply.findall(f"{NFE}loteDistDFeInt/{NFE}docZip")
    valid_code = re.fullmatch(r"[0-9]{3}", code)
    valid_last = re.fullmatch(NSU_PATTERN, last)
    valid_maximum = re.fullmatch(NSU_PATTERN, maximum)
    log = LOGGER.warning if code == "656" else LOGGER.info
    log("DF-e retDistDFeInt cStat=%s xMotivo=%s ultNSU=%s maxNSU=%s total_docZip=%d",
        code if valid_code else "-", logged_reason(code, reply.findtext(NFE + "xMotivo")),
        last if valid_last else "-", maximum if valid_maximum else "-", len(docs))
    if reply.findtext(NFE + "tpAmb") != environment:
        raise FiscalError("O ambiente (tpAmb) da resposta DF-e diverge do ambiente configurado.", 502)
    if not valid_code:
        raise FiscalError("O retorno da SEFAZ veio sem um código de situação válido.", 502)
    result = Distribution(code, nsu, maximum=int(maximum) if valid_maximum else None, documents=len(docs))
    if code == "656":
        if not access_key and valid_last:
            result.cursor = max(nsu, int(last))
        result.wait = True
        result.message = "Consumo indevido. A SEFAZ bloqueou a distribuição DF-e. Aguarde uma hora."
        return result
    if code not in ("137", "138"):
        result.message = DFE_REASONS.get(code, "A SEFAZ recusou a consulta.") + "."
        if access_key and code in ("653", "654"):
            result.blocks[access_key] = "cancelada" if code == "653" else "denegada"
        return result
    result.wait = code == "137" or bool(valid_last and valid_maximum and int(last) == int(maximum))
    if not access_key:
        if not valid_last or not valid_maximum:
            # A trava de 137 continua válida mesmo se a SEFAZ omitir o cursor.
            if code != "137":
                raise FiscalError("A SEFAZ não informou o avanço da distribuição de NF-e.", 502)
        elif not nsu <= int(last) <= int(maximum) or (code == "138" and int(last) == nsu):
            raise FiscalError("A SEFAZ retornou uma sequência de distribuição incompatível.", 502)
        else:
            result.cursor = int(last)
    if len(docs) > 50 or (code == "138" and not docs):
        raise FiscalError("A SEFAZ retornou um conjunto de documentos incompatível.", 502)

    for doc in docs:
        try:
            xml = unpack(doc)
        except (OSError, ValueError, EOFError, zlib.error):
            log_document(doc, "-")
            result.unreadable += 1
            continue
        log_document(doc, len(xml))
        try:
            read_distributed_document(result, xml, destination, access_key, environment)
        except ValueError:
            result.unreadable += 1
    return result


def read_distributed_document(result, xml, destination, access_key, environment):
    root = fiscal.xml_tree(xml.decode("utf-8"))
    note = None
    if root.tag == NFE + "nfeProc":
        info = root.find(f"{NFE}NFe/{NFE}infNFe")
        if info is None:
            raise FiscalError("O documento do lote não contém infNFe.")
        key = info.get("Id", "")[3:]
        if not key_model_55(key) or (access_key and access_key != key):
            return
        dest = info.findtext(f"{NFE}dest/{NFE}CNPJ")
        sender = info.findtext(f"{NFE}emit/{NFE}CNPJ")
        if dest == destination and sender != destination:
            note = read_note(xml, destination, root=root, environment=environment)
        elif access_key:
            authorizations = info.findall(f"{NFE}autXML/{NFE}CNPJ") + info.findall(f"{NFE}transp/{NFE}transporta/{NFE}CNPJ")
            if any(actor.text == destination for actor in authorizations):
                metadata = fiscal.document_metadata(root)
                if metadata["environment"] != environment:
                    raise FiscalError("O ambiente do XML NF-e retornado diverge da consulta.")
                result.other_xml = xml
            else:
                result.message = DFE_REASONS["640"] + "."
    elif root.tag == NFE + "resNFe":
        note = read_summary(root, destination)
    elif root.tag in (NFE + "procEventoNFe", NFE + "resEvento"):
        info = root.find(f"{NFE}retEvento/{NFE}infEvento") if root.tag == NFE + "procEventoNFe" else root
        if info is not None:
            key = info.findtext(NFE + "chNFe")
            accepted = info is root or info.findtext(NFE + "cStat") in ("135", "155")
            if (accepted and key_model_55(key) and (not access_key or access_key == key)
                    and info.findtext(NFE + "tpEvento") in ("110111", "110112")):
                result.blocks[key] = "cancelada"
    if note and (not access_key or access_key == note["access_key"]):
        result.notes.append(note)


def signed_science_event(credential, destination, key, timestamp):
    from cryptography.exceptions import UnsupportedAlgorithm
    from erpbrasil.assinatura.assinatura import Assinatura
    from erpbrasil.assinatura.certificado import Certificado
    from erpbrasil.assinatura.excecoes import CertificadoExpirado, CertificadoSenhaInvalida, ErroDeLeituraDeArquivo
    from lxml import etree
    from signxml.exceptions import SignXMLException

    event_id = f"ID{SCIENCE_EVENT}{key}01"
    event = etree.Element(NFE + "evento", nsmap={None: NFE[1:-1]}, versao="1.00")
    info = etree.SubElement(event, NFE + "infEvento", Id=event_id)
    emissao.fields(info, cOrgao=91, tpAmb=1, CNPJ=destination, chNFe=key,
                   dhEvento=timestamp.isoformat(timespec="seconds"), tpEvento=SCIENCE_EVENT,
                   nSeqEvento=1, verEvento="1.00")
    detail = etree.SubElement(info, NFE + "detEvento", versao="1.00")
    emissao.fields(detail, descEvento="Ciencia da Operacao")
    try:
        cert = Certificado(base64.b64encode(credential.pfx), credential.password)
        signed = Assinatura(cert).assina_xml2(event, event_id)
        return emissao.xml_root(signed.encode())
    except (ValueError, TypeError, OSError, UnsupportedAlgorithm, CertificadoExpirado,
            CertificadoSenhaInvalida, ErroDeLeituraDeArquivo, SignXMLException):
        raise FiscalError("Não foi possível assinar a Ciência da Operação com o certificado A1.", 503) from None


def send_science_event(cfg, credential, event, key):
    from lxml import etree

    if distribution_environment(cfg) != "1":
        raise FiscalError("A Ciência da Operação exige a configuração de DF-e em produção.")
    batch = etree.Element(NFE + "envEvento", nsmap={None: NFE[1:-1]}, versao="1.00")
    emissao.fields(batch, idLote=1)
    batch.append(event)
    payload = soap_call(cfg, credential, SCIENCE_URL, "NFeRecepcaoEvento4", "nfeRecepcaoEvento", batch)
    root = fiscal.xml_tree(payload)
    reply = root if root.tag == NFE + "retEnvEvento" else root.find(f".//{NFE}retEnvEvento")
    if reply is None or reply.findtext(NFE + "tpAmb") != "1" or reply.findtext(NFE + "cOrgao") != "91":
        raise FiscalError("A SEFAZ não confirmou o resultado da Ciência da Operação para este ambiente.", 502)
    batch_code = reply.findtext(NFE + "cStat", "")
    if batch_code != "128":
        if not re.fullmatch(r"[0-9]{3}", batch_code):
            raise FiscalError("A SEFAZ retornou situação inválida para a Ciência da Operação.", 502)
        return batch_code
    detail = reply.find(f"{NFE}retEvento/{NFE}infEvento")
    if detail is None:
        raise FiscalError("A SEFAZ não retornou o resultado individual da Ciência da Operação.", 502)
    if (detail.findtext(NFE + "tpAmb") != "1" or detail.findtext(NFE + "cOrgao") != "91"
            or detail.findtext(NFE + "chNFe") != key or detail.findtext(NFE + "tpEvento") != SCIENCE_EVENT
            or detail.findtext(NFE + "nSeqEvento") != "1"):
        raise FiscalError("O resultado da Ciência da Operação não corresponde ao evento enviado.", 502)
    code = detail.findtext(NFE + "cStat", "")
    if not re.fullmatch(r"[0-9]{3}", code):
        raise FiscalError("A SEFAZ retornou situação inválida para a Ciência da Operação.", 502)
    return code


def unpack(doc):
    compressed = base64.b64decode("".join((doc.text or "").split()), validate=True)
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as file:
        xml = file.read(MAX_XML_BYTES + 1)
    if not 1 <= len(xml) <= MAX_XML_BYTES:
        raise FiscalError("O XML do lote excedeu o limite de 1 MB.")
    return xml
