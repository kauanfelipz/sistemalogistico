import csv
import hashlib
import io
import json
import re
from collections import defaultdict
from datetime import datetime


RATES = (5, 10)
RATE_LABELS = {5: "Padrão (5%)", 10: "Especial (10%)"}
ENTRY_TABLE = """
CREATE TABLE IF NOT EXISTS {table} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seller_id INTEGER NOT NULL REFERENCES sellers(id),
    sale_id INTEGER,
    product_id INTEGER,
    import_key TEXT,
    request_key TEXT UNIQUE,
    recorded_at TEXT NOT NULL,
    description TEXT NOT NULL,
    rate INTEGER CHECK (rate IN (5, 10)),
    sale_cents INTEGER NOT NULL CHECK (sale_cents >= 0),
    amount_cents INTEGER NOT NULL,
    is_reimbursement INTEGER NOT NULL DEFAULT 0 CHECK (is_reimbursement IN (0, 1)),
    voided_at TEXT,
    void_reason TEXT,
    CHECK ((sale_id IS NULL) = (product_id IS NULL)),
    CHECK ((is_reimbursement = 1 AND rate IS NULL AND sale_id IS NULL
            AND sale_cents = 0 AND amount_cents > 0)
        OR (is_reimbursement = 0 AND (
            (rate IS NULL AND amount_cents < 0 AND sale_cents = 0)
            OR (rate IS NOT NULL AND amount_cents >= 0)))),
    FOREIGN KEY (sale_id, product_id) REFERENCES sale_lines(sale_id, product_id),
    UNIQUE (sale_id, product_id),
    UNIQUE (seller_id, import_key)
);
"""
ENTRY_INDEX = "CREATE INDEX IF NOT EXISTS commission_seller_date ON commission_entries (seller_id, recorded_at DESC, id DESC)"
SCHEMA = """
CREATE TABLE IF NOT EXISTS sellers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE
);
""" + ENTRY_TABLE.format(table="commission_entries") + ENTRY_INDEX + """;
CREATE TABLE IF NOT EXISTS commission_periods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seller_id INTEGER NOT NULL REFERENCES sellers(id),
    first_after_id INTEGER NOT NULL,
    last_entry_id INTEGER NOT NULL REFERENCES commission_entries(id),
    payment_id INTEGER UNIQUE REFERENCES commission_entries(id),
    request_key TEXT NOT NULL UNIQUE,
    paid_cents INTEGER NOT NULL CHECK (paid_cents >= 0),
    closed_at TEXT NOT NULL,
    reopened_at TEXT,
    CHECK (last_entry_id > first_after_id)
);
CREATE INDEX IF NOT EXISTS commission_period_seller ON commission_periods (seller_id, last_entry_id DESC);
"""

INSERT_SALE = """
    INSERT INTO commission_entries
      (seller_id, sale_id, product_id, recorded_at, description, rate, sale_cents, amount_cents)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""

ACTIVE_BOUNDARY = """COALESCE((
    SELECT MAX(p.last_entry_id) FROM commission_periods p
    WHERE p.seller_id = s.id AND p.reopened_at IS NULL
), 0)"""

BALANCES = f"""
    SELECT s.id, s.name,
      COALESCE(SUM(CASE WHEN e.rate IS NOT NULL THEN e.sale_cents END), 0) AS sold_cents,
      COALESCE(SUM(CASE WHEN e.rate IS NOT NULL THEN e.amount_cents END), 0) AS earned_cents,
      COALESCE(SUM(CASE WHEN e.is_reimbursement = 1 THEN e.amount_cents END), 0) AS reimbursable_cents,
      -COALESCE(SUM(CASE WHEN e.rate IS NULL AND e.is_reimbursement = 0 THEN e.amount_cents END), 0) AS paid_cents,
      COALESCE(SUM(e.amount_cents), 0) AS balance_cents
    FROM sellers s
    LEFT JOIN commission_entries e ON e.seller_id = s.id AND e.voided_at IS NULL
        AND e.id > {ACTIVE_BOUNDARY}
    GROUP BY s.id ORDER BY s.name COLLATE NOCASE, s.id
"""

SALES_ATTRIBUTION = """
    SELECT e.sale_id, MIN(s.name) AS seller,
      SUM(CASE WHEN e.voided_at IS NULL THEN e.amount_cents ELSE 0 END) AS commission_cents
    FROM commission_entries e
    JOIN sellers s ON s.id = e.seller_id
    WHERE e.sale_id IS NOT NULL
    GROUP BY e.sale_id
"""


def migrate_entries(db):
    """Preserva os IDs e vínculos dos extratos ao ampliar os tipos de lançamento."""
    db.execute("PRAGMA foreign_keys = OFF")
    try:
        db.execute("BEGIN IMMEDIATE")
        with db:
            columns = [row[1] for row in db.execute("PRAGMA table_info(commission_entries)")]
            if "is_reimbursement" in columns:
                return
            sequence = db.execute(
                "SELECT seq FROM sqlite_sequence WHERE name = 'commission_entries'"
            ).fetchone()
            db.execute(ENTRY_TABLE.format(table="new_commission_entries"))
            fields = ", ".join(columns)
            db.execute(f"INSERT INTO new_commission_entries ({fields}) SELECT {fields} FROM commission_entries")
            db.execute("DROP TABLE commission_entries")
            db.execute("ALTER TABLE new_commission_entries RENAME TO commission_entries")
            if sequence:
                db.execute("DELETE FROM sqlite_sequence WHERE name = 'commission_entries'")
                db.execute("INSERT INTO sqlite_sequence VALUES ('commission_entries', ?)", (sequence[0],))
            db.execute(ENTRY_INDEX)
            for table in ("commission_entries", "commission_periods"):
                if db.execute(f"PRAGMA foreign_key_check({table})").fetchone():
                    raise ValueError("A migração de comissões encontrou um vínculo inválido.")
    finally:
        db.execute("PRAGMA foreign_keys = ON")


def amount_on_sale(sale_cents, rate):
    return (sale_cents * rate + 50) // 100


def read_brl(text):
    value = text.strip()
    if not re.fullmatch(r"-?(?:[0-9]{1,12}|[0-9]{1,3}(?:\.[0-9]{3}){1,3}),[0-9]{2}", value):
        raise ValueError("valor monetário inválido")
    return int(value.replace(".", "").replace(",", ""))


def parse_legacy_csv(content, timezone):
    reader = csv.reader(io.StringIO(content.lstrip("\ufeff"), newline=""), delimiter=";", strict=True)
    header = next(reader, None)
    if header == ["Data", "Produto", "Tipo Comissão", "Valor Venda", "Comissão Gerada"]:
        has_product = True
    elif header == ["Data", "Tipo Comissão", "Valor Venda", "Comissão Gerada"]:
        has_product = False
    else:
        raise ValueError("O arquivo precisa usar o cabeçalho do sistema antigo de comissões.")
    entries = []
    occurrences = defaultdict(int)
    for fields in reader:
        if not fields:
            continue
        try:
            if len(fields) != len(header):
                raise ValueError("número de colunas inválido")
            timestamp = datetime.strptime(fields[0].strip(), "%d/%m/%Y %H:%M")
            timestamp = timestamp.replace(tzinfo=timezone).isoformat(timespec="seconds")
            commission_type = fields[-3].strip()
            amount = read_brl(fields[-1])
            sale_cents = read_brl(fields[-2])
            if commission_type == "Pagamento":
                if sale_cents != 0 or amount >= 0:
                    raise ValueError("pagamento inválido")
                rate = None
                description = "Pagamento de comissão"
            else:
                rate = next((rate for rate, label in RATE_LABELS.items() if label == commission_type), None)
                if rate is None or amount < 0 or sale_cents < 0:
                    raise ValueError("comissão inválida")
                description = fields[1].strip() if has_product else ""
                description = description or "Venda do histórico antigo"
            values = (timestamp, description, rate, sale_cents, amount)
            occurrences[values] += 1
            identity = json.dumps((*values, occurrences[values]), ensure_ascii=False).encode()
            entries.append((hashlib.sha256(identity).hexdigest(), *values))
        except ValueError as error:
            raise ValueError(f"Linha {reader.line_num}: {error}.") from None
    if not entries:
        raise ValueError("O arquivo não contém lançamentos.")
    return entries
