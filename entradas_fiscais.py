import base64
import gzip
import io
import json
import re
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

import emissao_fiscal as emissao
import fiscal
from fiscal import FiscalError, MAX_XML_BYTES, NFE, NFE_KEY


URL = "https://www1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx"
SERVICE = emissao.WSDL + "NFeDistribuicaoDFe"
METHOD = "nfeDistDFeInteresse"
WAIT_SECONDS = 60 * 60
KEY_QUERIES_PER_HOUR = 20
NSU_PATTERN = r"[0-9]{1,15}"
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


def key_model_55(value):
    return isinstance(value, str) and re.fullmatch(NFE_KEY, value) and value[20:22] == "55"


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
    return {"line": int(line), "name": name[:120], "sku": field("cProd")[:60],
            "qty": format(qty, "f"), "unit": field("uCom")[:10], "ncm": field("NCM"),
            "cost_cents": cost if cost <= 999_999_999 else None}


def read_note(xml, destination, *, root=None):
    root = fiscal.xml_tree(xml) if root is None else root
    info = root.find(f"{NFE}NFe/{NFE}infNFe")
    if root.tag != NFE + "nfeProc" or info is None:
        raise FiscalError("Envie o XML completo da NF-e de compra, com protocolo de autorização.")
    note = fiscal.document_metadata(root)
    if note["model"] != "55" or note["environment"] != "1":
        raise FiscalError("Importe uma NF-e de compra modelo 55 do ambiente de produção.")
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
        WHERE excluded.xml IS NOT NULL AND (supplier_notes.xml IS NULL OR :official_xml)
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


def request_batch(cfg, credential, destination, nsu, *, access_key=None):
    import requests
    from lxml import etree
    from requests_pkcs12 import Pkcs12Adapter

    soap, ws = "{" + emissao.SOAP + "}", "{" + SERVICE + "}"
    envelope = etree.Element(soap + "Envelope", nsmap={"soap": emissao.SOAP})
    body = etree.SubElement(envelope, soap + "Body")
    operation = etree.SubElement(body, ws + METHOD, nsmap={None: SERVICE})
    param = etree.SubElement(operation, ws + "nfeDadosMsg")
    data = etree.SubElement(param, NFE + "distDFeInt", nsmap={None: NFE[1:-1]}, versao="1.01")
    emissao.fields(data, tpAmb=1, cUFAutor=31, CNPJ=destination)
    if access_key:
        emissao.fields(emissao.add(data, "consChNFe"), chNFe=access_key)
    else:
        emissao.fields(emissao.add(data, "distNSU"), ultNSU=f"{nsu:015d}")
    headers = {"Content-Type": f'application/soap+xml; charset=utf-8; action="{SERVICE}/{METHOD}"'}
    try:
        with requests.Session() as client:
            client.mount(URL, Pkcs12Adapter(pkcs12_data=credential.pfx, pkcs12_password=credential.password))
            verify = cfg.get("ca_bundle") or True
            if not isinstance(verify, (str, bool)):
                raise FiscalError("Confira o caminho do arquivo de autoridades certificadoras.")
            with client.post(URL, data=etree.tostring(envelope, encoding="UTF-8", xml_declaration=True), headers=headers,
                             verify=verify, timeout=(8, 35), allow_redirects=False, stream=True) as response:
                response.raise_for_status()
                payload = bytearray()
                for part in response.iter_content(64 * 1024):
                    payload.extend(part)
                    if len(payload) > 20 * MAX_XML_BYTES:
                        raise FiscalError("A resposta da distribuição NF-e excedeu o tamanho permitido.", 502)
    except (requests.RequestException, OSError, ValueError) as error:
        if isinstance(error, FiscalError):
            raise
        raise FiscalError("A distribuição NF-e está indisponível. Confira a conexão e o certificado A1.", 502) from None
    return decode_reply(payload, destination, nsu, access_key=access_key)


def decode_reply(payload, destination, nsu, *, access_key=None):
    reply = fiscal.xml_tree(payload).find(f".//{NFE}retDistDFeInt")
    if reply is None or reply.findtext(NFE + "tpAmb") != "1":
        raise FiscalError("A SEFAZ não retornou uma resposta válida da distribuição de NF-e.", 502)
    code = reply.findtext(NFE + "cStat", "").strip()
    if not re.fullmatch(r"[0-9]{3}", code):
        raise FiscalError("O retorno da SEFAZ veio sem um código de situação válido.", 502)
    result = Distribution(code, nsu)
    last = reply.findtext(NFE + "ultNSU", "")
    maximum = reply.findtext(NFE + "maxNSU", "")
    if code == "656":
        if not access_key and re.fullmatch(NSU_PATTERN, last):
            result.cursor = max(nsu, int(last))
        result.wait = True
        result.message = "A SEFAZ bloqueou temporariamente a consulta. Aguarde uma hora para tentar novamente."
        return result
    if code not in ("137", "138"):
        result.message = reply.findtext(NFE + "xMotivo", "A consulta não foi atendida.")[:255]
        if access_key and code in ("653", "654"):
            result.blocks[access_key] = "cancelada" if code == "653" else "denegada"
        return result
    if not access_key:
        if not re.fullmatch(NSU_PATTERN, last) or not re.fullmatch(NSU_PATTERN, maximum):
            raise FiscalError("A SEFAZ não informou o avanço da distribuição de NF-e.", 502)
        result.cursor = int(last)
        if not nsu <= result.cursor <= int(maximum) or (code == "138" and result.cursor == nsu):
            raise FiscalError("A SEFAZ retornou uma sequência de distribuição incompatível.", 502)
        result.wait = code == "137" or result.cursor == int(maximum)
    docs = reply.findall(f"{NFE}loteDistDFeInt/{NFE}docZip")
    if len(docs) > 50 or (code == "138" and not docs):
        raise FiscalError("A SEFAZ retornou um conjunto de documentos incompatível.", 502)
    result.documents = len(docs)
    for doc in docs:
        try:
            xml = unpack(doc)
            root = fiscal.xml_tree(xml)
            note = None
            if root.tag == NFE + "nfeProc":
                dest = root.findtext(f"{NFE}NFe/{NFE}infNFe/{NFE}dest/{NFE}CNPJ")
                sender = root.findtext(f"{NFE}NFe/{NFE}infNFe/{NFE}emit/{NFE}CNPJ")
                if dest == destination and sender != destination:
                    note = read_note(xml, destination, root=root)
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
        except (OSError, ValueError, EOFError, zlib.error):
            result.unreadable += 1
    return result


def unpack(doc):
    compressed = base64.b64decode("".join((doc.text or "").split()), validate=True)
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as file:
        xml = file.read(MAX_XML_BYTES + 1)
    if not 1 <= len(xml) <= MAX_XML_BYTES:
        raise FiscalError("O XML do lote excedeu o limite de 1 MB.")
    return xml
