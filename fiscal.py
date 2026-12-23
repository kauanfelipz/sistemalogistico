import re
from xml.etree import ElementTree


MAX_XML_BYTES = 1_000_000
NFE = "{http://www.portalfiscal.inf.br/nfe}"
NFSE = "{http://www.sped.fazenda.gov.br/nfse}"
NFE_KEY = r"[0-9]{6}[0-9A-Z]{12}[0-9]{26}"
NFSE_KEY = r"[0-9]{9}[0-9A-Z]{12}[0-9]{24}[0-9A-Z]{4}[0-9]"
PRODUCT_CODES = (
    ("ncm", "NCM", r"[0-9]{8}"),
    ("cfop", "CFOP", r"[0-9]{4}"),
    ("icms_code", "CST/CSOSN do ICMS", r"[0-9]{2,3}"),
    ("sn_activity", "Atividade do Simples Nacional", r"[0-9]{2}"),
)
PRODUCT_FISCAL_FIELDS = ("tax_profile", "origem", "gtin", "unidade_comercial", "cest")
PIS_COFINS_NT = ("04", "05", "06", "07", "08", "09")
PIS_COFINS_OUTR = ("49", "99")
PIS_COFINS_VALID = PIS_COFINS_NT + PIS_COFINS_OUTR
GTIN_PATTERN = re.compile(r"^(?:SEM GTIN|[0-9]{8}|[0-9]{12,14})$")
PROFILE_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
SERVICE_CODES = (
    ("national_service", "Código de tributação nacional", r"[0-9]{6}"),
    ("municipal_service", "Código de tributação municipal", r"[0-9]{3}"),
    ("nbs", "NBS", r"[0-9]{9}"),
    ("operation", "Indicador da operação de IBS/CBS", r"[0-9]{6}"),
    ("sn_activity", "Atividade do Simples Nacional", r"[0-9]{2}"),
)
IBS_CBS_CODES = (
    ("ibs_cbs_cst", "CST do IBS/CBS", r"[0-9]{3}"),
    ("ibs_cbs_class", "Classificação tributária do IBS/CBS", r"[0-9]{6}"),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS fiscal_issues (
    id INTEGER PRIMARY KEY, model TEXT NOT NULL, environment TEXT NOT NULL,
    issuer TEXT NOT NULL, series INTEGER NOT NULL, number INTEGER NOT NULL,
    origin_id INTEGER NOT NULL, document_id INTEGER REFERENCES fiscal_documents(id), signed BLOB NOT NULL, state TEXT NOT NULL, message TEXT NOT NULL,
    UNIQUE(model, environment, origin_id), UNIQUE(model, environment, issuer, series, number)
);
CREATE TABLE IF NOT EXISTS fiscal_documents (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL,
    model TEXT NOT NULL CHECK (model IN ('55', '65', 'NFSe')),
    environment TEXT NOT NULL CHECK (environment IN ('1', '2')),
    number TEXT NOT NULL,
    sale_id INTEGER REFERENCES sales(id),
    order_id INTEGER REFERENCES orders(id),
    xml BLOB NOT NULL,
    CHECK ((sale_id IS NULL) <> (order_id IS NULL)),
    CHECK (model <> 'NFSe' OR sale_id IS NULL),
    UNIQUE (key, environment)
);
CREATE INDEX IF NOT EXISTS fiscal_document_sale ON fiscal_documents(sale_id);
CREATE INDEX IF NOT EXISTS fiscal_document_order ON fiscal_documents(order_id);
"""


class FiscalError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def migrate(db):
    with db:
        for table in ("products", "sale_lines"):
            if not any(row["name"] == "fiscal_codes" for row in db.execute(f"PRAGMA table_info({table})")):
                db.execute(f"ALTER TABLE {table} ADD COLUMN fiscal_codes TEXT NOT NULL DEFAULT '{{}}'")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(products)")}
        additions = (
            ("tax_profile", "TEXT NOT NULL DEFAULT ''"),
            ("origem", "TEXT NOT NULL DEFAULT '' CHECK (origem = '' OR origem IN ('0','1','2','3','4','5','6','7','8'))"),
            ("gtin", "TEXT NOT NULL DEFAULT ''"),
            ("unidade_comercial", "TEXT NOT NULL DEFAULT ''"),
            ("cest", "TEXT NOT NULL DEFAULT ''"),
        )
        for name, definition in additions:
            if name not in columns:
                db.execute(f"ALTER TABLE products ADD COLUMN {name} {definition}")


def normalizar_sku(value):
    return str(value or "").strip().casefold()


def normalizar_gtin(value, *, allow_empty=False):
    if value is None:
        return "" if allow_empty else "SEM GTIN"
    if not isinstance(value, str):
        raise FiscalError("Informe o código de barras (GTIN) como texto.")
    text = value.strip().upper()
    if not text:
        return "" if allow_empty else "SEM GTIN"
    if text == "SEM GTIN":
        return "SEM GTIN"
    if GTIN_PATTERN.fullmatch(text):
        return text
    raise FiscalError("Confira o código de barras (GTIN): use 8, 12, 13 ou 14 dígitos numéricos, ou SEM GTIN. Não informe o código interno do produto.")


def validate_product_fiscal(data):
    """Valida campos fiscais diretos do cadastro do produto."""
    result = {}
    if "tax_profile" in data:
        raw = data.get("tax_profile") or ""
        if not isinstance(raw, str):
            raise FiscalError("Selecione um perfil tributário válido.")
        profile_id = raw.strip().lower()
        if profile_id and not PROFILE_ID_PATTERN.fullmatch(profile_id):
            raise FiscalError("Identificador de perfil tributário inválido.")
        result["tax_profile"] = profile_id
    if "origem" in data:
        raw = "" if data.get("origem") is None else str(data.get("origem")).strip()
        if raw and not re.fullmatch(r"[0-8]", raw):
            raise FiscalError("A origem da mercadoria deve ser um dígito de 0 a 8.")
        result["origem"] = raw
    if "gtin" in data:
        result["gtin"] = normalizar_gtin(data.get("gtin"), allow_empty=True)
    if "unidade_comercial" in data:
        raw = data.get("unidade_comercial") or ""
        if not isinstance(raw, str):
            raise FiscalError("Informe a unidade comercial como texto.")
        unit = raw.strip().upper()
        if unit and not 1 <= len(unit) <= 6:
            raise FiscalError("A unidade comercial deve ter de 1 a 6 caracteres (ex.: UN, PC, CX).")
        result["unidade_comercial"] = unit
    if "cest" in data:
        raw = data.get("cest") or ""
        if not isinstance(raw, str):
            raise FiscalError("Informe o CEST como texto.")
        cest = re.sub(r"[.\s-]", "", raw.strip())
        if cest and not re.fullmatch(r"[0-9]{7}", cest):
            raise FiscalError("O CEST deve conter exatamente 7 dígitos numéricos.")
        result["cest"] = cest
    return result


def validate_codes(data, fields):
    if not isinstance(data, dict):
        raise FiscalError("Envie os dados fiscais como um objeto.")
    result = {}
    for field, label, pattern in (*fields, *IBS_CBS_CODES):
        value = data.get(field, "")
        if not isinstance(value, str):
            raise FiscalError(f"Informe {label} como texto.")
        value = value.strip()
        if value:
            if not re.fullmatch(pattern, value):
                raise FiscalError(f"Confira o campo {label}. Use somente os dígitos do código.")
            result[field] = value
    return result


class FiscalTreeBuilder(ElementTree.TreeBuilder):
    def doctype(self, name, public_id, system_id):
        raise FiscalError("Envie um XML fiscal sem declaração DOCTYPE.")


def xml_tree(xml):
    try:
        return ElementTree.fromstring(xml, parser=ElementTree.XMLParser(target=FiscalTreeBuilder()))
    except FiscalError:
        raise
    except (ElementTree.ParseError, LookupError, ValueError) as error:
        raise FiscalError("O arquivo não contém um XML fiscal válido.") from error


def parse_document(xml):
    return document_metadata(xml_tree(xml))


def document_metadata(root):
    if root.tag == NFE + "nfeProc":
        info = root.find(f"{NFE}NFe/{NFE}infNFe")
        prot = root.find(f"{NFE}protNFe/{NFE}infProt")
        if info is None or prot is None:
            raise FiscalError("Envie o XML da NF-e ou NFC-e com protocolo de autorização.")
        match = re.fullmatch("NFe(" + NFE_KEY + ")", info.get("Id", ""))
        key = match[1] if match else ""
        model = info.findtext(f"{NFE}ide/{NFE}mod")
        number = info.findtext(f"{NFE}ide/{NFE}nNF")
        env = prot.findtext(NFE + "tpAmb")
        if (model not in ("55", "65") or key[20:22] != model
                or prot.findtext(NFE + "chNFe") != key or not prot.findtext(NFE + "nProt")
                or prot.findtext(NFE + "cStat") not in ("100", "150")
                or info.findtext(f"{NFE}ide/{NFE}tpAmb") != env):
            raise FiscalError("Os dados da nota e do protocolo de autorização não conferem.")
    elif root.tag == NFSE + "NFSe":
        info = root.find(NFSE + "infNFSe")
        if info is None:
            raise FiscalError("Envie o XML da nota gerada pelo Emissor Nacional.")
        match = re.fullmatch("NFS(" + NFSE_KEY + ")", info.get("Id", ""))
        if not match:
            raise FiscalError("A chave de acesso da NFS-e Nacional é inválida.")
        key = match[1]
        number = info.findtext(NFSE + "nNFSe")
        env = info.findtext(f"{NFSE}DPS/{NFSE}infDPS/{NFSE}tpAmb")
        model = "NFSe"
    else:
        raise FiscalError("Selecione o XML da NF-e/NFC-e com protocolo ou da NFS-e Nacional.")

    if env not in ("1", "2") or not re.fullmatch(r"[0-9]{1,13}", number or ""):
        raise FiscalError("O número da nota ou o ambiente de emissão é inválido.")
    return {"key": key, "model": model, "environment": env, "number": number}


def origin_column(origin):
    return {"sales": "sale_id", "orders": "order_id"}[origin]


def documents(db, origin, identifier):
    column = origin_column(origin)
    return [dict(row) for row in db.execute(f"""
        SELECT id, key, model, environment, number,
               EXISTS(SELECT 1 FROM fiscal_issues WHERE document_id=fiscal_documents.id) AS issued
        FROM fiscal_documents
        WHERE {column} = ? ORDER BY id DESC
    """, (identifier,))]


def attach_document(db, origin, identifier, xml):
    column = origin_column(origin)
    if not db.execute(f"SELECT 1 FROM {origin} WHERE id = ?", (identifier,)).fetchone():
        raise FiscalError("Venda ou ordem de serviço não encontrada.", 404)
    note = parse_document(xml)
    if origin == "sales" and note["model"] == "NFSe":
        raise FiscalError("Vincule a nota de serviço à ordem de serviço correspondente.")
    existing = db.execute(f"SELECT {column} FROM fiscal_documents WHERE key = ? AND environment = ?",
                          (note["key"], note["environment"])).fetchone()
    if existing is None:
        db.execute(f"""
            INSERT INTO fiscal_documents (key, model, environment, number, xml, {column})
            VALUES (?, ?, ?, ?, ?, ?)
        """, (note["key"], note["model"], note["environment"], note["number"], xml, identifier))
    elif existing[column] != identifier:
        raise FiscalError("Esta nota já está vinculada a outro registro.", 409)
    return documents(db, origin, identifier)
