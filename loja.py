import argparse
import csv
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import comissoes
from acesso_rede import COOKIE, LanAccess, local_network
from assistente_os import DraftError, gemini_config, generate_draft
from armazenamento_loja import (
    CATALOG_PRODUCTS, CatalogStorageError, attach_catalog, initialize_catalog, local_product_id, require_atomic_journals,
)
from identidade import COMPLEMENTO_LOJA, NOME_LOJA
from impressora import ErroImpressao, imprimir_etiqueta
from ordem_documento import MAX_CARD_INSTALLMENTS, quote_items, render_document, total_item
from relatorio_comissoes import download_pdf, render_report
from whatsapp_orcamento import link_orcamento, numero_whatsapp


ROOT = Path(__file__).resolve().parent
BOT_ROOT = ROOT.parent / "messenger_bot"
TZ = ZoneInfo("America/Sao_Paulo")
STAGES = (
    "Recebida", "Em avaliação", "Aguardando aprovação",
    "Em manutenção", "Pronta para retirada", "Entregue", "Cancelada",
)
PAYMENTS = ("Dinheiro", "Pix", "Cartão de débito", "Cartão de crédito", "Outro")
SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_key TEXT NOT NULL UNIQUE,
    customer TEXT NOT NULL,
    phone TEXT NOT NULL,
    equipment TEXT NOT NULL,
    received_on TEXT NOT NULL,
    condition_notes TEXT NOT NULL,
    work_needed TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT 'Recebida',
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS order_documents (
    order_id INTEGER PRIMARY KEY REFERENCES orders(id),
    content TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_stage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    stage TEXT NOT NULL,
    changed_at TEXT
);
CREATE INDEX IF NOT EXISTS order_stage_history ON order_stage_events (order_id, id DESC);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT COLLATE NOCASE NOT NULL UNIQUE,
    name TEXT NOT NULL,
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
    stock INTEGER NOT NULL CHECK (stock >= 0),
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_key TEXT NOT NULL UNIQUE,
    sold_at TEXT NOT NULL,
    payment TEXT NOT NULL,
    total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
    discount_cents INTEGER NOT NULL DEFAULT 0 CHECK (discount_cents >= 0)
);
CREATE TABLE IF NOT EXISTS sale_lines (
    sale_id INTEGER NOT NULL REFERENCES sales(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
    catalog_price_cents INTEGER CHECK (catalog_price_cents >= price_cents),
    discount_cents INTEGER NOT NULL DEFAULT 0 CHECK (discount_cents BETWEEN 0 AND quantity * price_cents),
    PRIMARY KEY (sale_id, product_id)
);
""" + comissoes.SCHEMA

ORDER_FIELDS = (
    "id, customer, phone, equipment, received_on, condition_notes, work_needed, stage, revision"
)


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def now():
    return datetime.now(TZ)


@contextmanager
def connect(path, write=False, catalog=None):
    db = sqlite3.connect(path, uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        if catalog:
            attach_catalog(db, catalog)
            if write:
                require_atomic_journals(db)
        if write:
            db.execute("BEGIN IMMEDIATE")
        with db:
            yield db
    finally:
        db.close()


def string(data, key, label, limit, required=False):
    value = data.get(key, "")
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise Problem(f"{label} deve ter até {limit} caracteres.")
    value = value.strip()
    if required and not value:
        raise Problem(f"Preencha {label}.")
    return value


def integer(data, key, label, minimum, maximum=999_999_999):
    value = data.get(key)
    if type(value) is not int or not minimum <= value <= maximum:
        raise Problem(f"{label} deve ser um número inteiro entre {minimum} e {maximum}.")
    return value


def choice(data, key, label, values):
    value = data.get(key)
    if value not in values:
        raise Problem(f"Selecione {label}.")
    return value


def rows(db, query, params=()):
    return [dict(row) for row in db.execute(query, params)]


def one(db, query, params, message):
    row = db.execute(query, params).fetchone()
    if row is None:
        raise Problem(message, 404)
    return dict(row)


def order(db, order_id):
    entry = one(db, f"SELECT {ORDER_FIELDS} FROM orders WHERE id = ?", (order_id,), "OS não encontrada.")
    detail = db.execute("SELECT content FROM order_documents WHERE order_id = ?", (order_id,)).fetchone()
    entry["document"] = json.loads(detail["content"]) if detail else {}
    if not quote_items(entry["document"]):
        entry["quote_whatsapp"] = "no_items"
    else:
        entry["quote_whatsapp"] = "available" if numero_whatsapp(entry["phone"]) else "no_phone"
    entry["stage_history"] = rows(
        db, "SELECT stage, changed_at FROM order_stage_events WHERE order_id = ? ORDER BY id DESC",
        (order_id,),
    ) or [{"stage": entry["stage"], "changed_at": None}]
    return entry


def reception(db, data):
    key = string(data, "request_key", "a chave da entrada", 80, required=True)
    existing = db.execute("SELECT id FROM orders WHERE request_key = ?", (key,)).fetchone()
    if existing:
        return order(db, existing["id"])
    received = string(data, "received_on", "a data de entrada", 10, required=True)
    try:
        if date.fromisoformat(received).isoformat() != received:
            raise ValueError()
    except ValueError:
        raise Problem("Informe uma data de entrada válida.") from None
    brand = string(data, "brand", "A marca", 100)
    model = string(data, "model", "O modelo", 100)
    inserted = db.execute(
        """INSERT INTO orders (request_key, customer, phone, equipment, received_on, condition_notes)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (key, string(data, "customer", "o nome do cliente", 100, required=True),
         string(data, "phone", "o telefone", 35),
         string(data, "equipment", "o equipamento", 150, required=True), received,
         string(data, "condition_notes", "as observações de entrada", 2000)),
    )
    order_id = inserted.lastrowid
    if brand or model:
        save_order_document(db, order_id, {"brand": brand, "model": model})
    db.execute("INSERT INTO order_stage_events (order_id, stage, changed_at) VALUES (?, ?, ?)",
               (order_id, STAGES[0], now().isoformat(timespec="seconds")))
    return order(db, order_id)


def order_for_update(db, order_id, data):
    current = order(db, order_id)
    if integer(data, "revision", "A revisão", 1) != current["revision"]:
        raise Problem("A OS foi atualizada em outra tela. Reabra a ordem antes de salvar.", 409)
    return current


def record_stage_change(db, current, stage):
    if current["stage"] == stage:
        return
    if len(current["stage_history"]) == 1 and current["stage_history"][0]["changed_at"] is None:
        db.execute("INSERT INTO order_stage_events (order_id, stage) VALUES (?, ?)",
                   (current["id"], current["stage"]))
    db.execute("INSERT INTO order_stage_events (order_id, stage, changed_at) VALUES (?, ?, ?)",
               (current["id"], stage, now().isoformat(timespec="seconds")))


def update_order_stage(db, order_id, data):
    current = order_for_update(db, order_id, data)
    stage = choice(data, "stage", "a situação da OS", STAGES)
    if stage == current["stage"]:
        return current
    db.execute("UPDATE orders SET stage = ?, revision = revision + 1 WHERE id = ?", (stage, order_id))
    record_stage_change(db, current, stage)
    return order(db, order_id)


def update_order(db, order_id, data):
    current = order_for_update(db, order_id, data)
    stage = choice(data, "stage", "a situação da OS", STAGES) if "stage" in data else current["stage"]
    detail = validate_order_document(data["document"]) if "document" in data else None
    phone = string(data, "phone", "o telefone", 35) if "phone" in data else current["phone"]
    db.execute(
        "UPDATE orders SET work_needed = ?, stage = ?, phone = ?, revision = revision + 1 WHERE id = ?",
        (string(data, "work_needed", "o serviço a realizar", 5000),
         stage, phone, order_id),
    )
    record_stage_change(db, current, stage)
    if detail is not None:
        save_order_document(db, order_id, detail)
    return order(db, order_id)


def save_order_document(db, order_id, detail):
    db.execute(
        """INSERT INTO order_documents (order_id, content) VALUES (?, ?)
           ON CONFLICT(order_id) DO UPDATE SET content = excluded.content""",
        (order_id, json.dumps(detail, ensure_ascii=False)),
    )


def validate_order_document(detail):
    if not isinstance(detail, dict):
        raise Problem("Os detalhes da OS devem ser enviados como um objeto.")
    fields = {
        "customer_doc": ("O CPF/CNPJ", 30), "address": ("O endereço", 250),
        "brand": ("A marca", 100), "model": ("O modelo", 100), "plate": ("A placa", 20),
        "diagnosis": ("O laudo técnico", 5000), "payment_terms": ("As condições de pagamento", 2500),
        "warranty": ("A garantia", 1000), "notes": ("As observações finais", 2500),
    }
    result = {key: string(detail, key, label, length) for key, (label, length) in fields.items()}
    result["kind"] = choice(detail, "kind", "o tipo de manutenção", ("equipment", "vehicle"))
    result["quote_days"] = integer(detail, "quote_days", "A validade em dias úteis", 0, 365)
    items = detail.get("items")
    if not isinstance(items, list) or len(items) > 60:
        raise Problem("A OS aceita até 60 itens de serviço ou componente.")
    result["items"] = []
    for item in items:
        if not isinstance(item, dict):
            raise Problem("Item de serviço ou componente inválido.")
        name = string(item, "name", "a descrição do item", 350, required=True)
        quantity = integer(item, "quantity_milli", "A quantidade em milésimos", 1, 9_999_999)
        unit = integer(item, "price_cents", "O valor unitário em centavos", 0)
        result["items"].append({"name": name, "quantity_milli": quantity, "price_cents": unit})
    result["service_price_cents"] = None
    if detail.get("service_price_cents") is not None:
        result["service_price_cents"] = integer(detail, "service_price_cents", "O valor do serviço em centavos", 0)
    subtotal = sum(total_item(item) for item in quote_items(result))
    result["discount_cents"] = integer(detail, "discount_cents", "O desconto em centavos", 0)
    if result["discount_cents"] > subtotal:
        raise Problem("O desconto não pode ser maior que o subtotal do orçamento.")
    result["card_installments"] = integer(
        {"value": detail.get("card_installments", 0)}, "value", "As parcelas no cartão", 0, MAX_CARD_INSTALLMENTS
    )
    result["pix_price_cents"] = None
    if detail.get("pix_price_cents") is not None:
        pix = integer(detail, "pix_price_cents", "O valor no Pix em centavos", 0)
        if pix > subtotal - result["discount_cents"]:
            raise Problem("O valor no Pix deve ser menor ou igual ao valor cheio do orçamento.")
        result["pix_price_cents"] = pix
    return result


def product(db, product_id):
    return one(db, CATALOG_PRODUCTS + " AND id = ?", (product_id,), "Produto não encontrado.")


def save_product(db, data, product_id=None):
    current = product(db, product_id) if product_id is not None else None
    if current and integer(data, "revision", "A revisão", 1) != current["revision"]:
        raise Problem("O produto ou o estoque mudou. Reabra o produto antes de salvar.", 409)
    sku = string(data, "sku", "o código do produto", 40) or None
    name = string(data, "name", "o nome do produto", 100, required=True)
    price = integer(data, "price_cents", "O preço em centavos", 0) / 100
    stock = integer(data, "stock", "O estoque", 0)
    data = dict(data)
    data.setdefault("description", current["description"] if current else name)
    data.setdefault("condition", current["condition"] if current else "novo")
    description = string(data, "description", "a descrição do produto", 5000, required=True)
    condition = choice(data, "condition", "a condição do produto", ("novo", "usado"))
    values = (sku, name, description, condition, price, stock)
    if sku and db.execute(
        "SELECT 1 FROM catalog.produtos WHERE loja_sku = ? AND id IS NOT ?", (sku, product_id),
    ).fetchone():
        raise Problem("Já existe um produto com esse código.", 409)
    if current is None:
        product_id = db.execute(
            "INSERT INTO catalog.produtos (loja_sku, nome, descricao, condicao, preco, estoque) VALUES (?, ?, ?, ?, ?, ?)",
            values,
        ).lastrowid
    else:
        result = db.execute(
            """UPDATE catalog.produtos SET loja_sku = ?, nome = ?, descricao = ?, condicao = ?, preco = ?, estoque = ?
               WHERE id = ? AND (preco_minimo IS NULL OR preco_minimo <= ?)""",
            (*values, product_id, price),
        )
        if not result.rowcount:
            raise Problem("O preço está abaixo do mínimo interno cadastrado.", 409)
    return product(db, product_id)


def migrate_sale_discounts(db):
    db.execute("BEGIN IMMEDIATE")
    for table, definitions in (
        ("sales", ("discount_cents INTEGER NOT NULL DEFAULT 0 CHECK (discount_cents >= 0)",)),
        ("sale_lines", (
            "catalog_price_cents INTEGER CHECK (catalog_price_cents >= price_cents)",
            "discount_cents INTEGER NOT NULL DEFAULT 0 CHECK (discount_cents BETWEEN 0 AND quantity * price_cents)",
        )),
    ):
        columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
        for definition in definitions:
            if definition.split()[0] not in columns:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")


def sale(db, sale_id):
    result = one(
        db, f"""SELECT v.id, v.sold_at, v.payment, v.total_cents, v.discount_cents, attribution.seller,
                    COALESCE(attribution.commission_cents, 0) AS commission_cents
                FROM sales v LEFT JOIN ({comissoes.SALES_ATTRIBUTION}) attribution
                    ON attribution.sale_id = v.id WHERE v.id = ?""",
        (sale_id,), "Venda não encontrada.",
    )
    result["lines"] = rows(
        db, """SELECT l.sku, l.name, l.quantity, l.price_cents, l.catalog_price_cents,
                    l.discount_cents, e.rate,
                    e.amount_cents AS commission_cents, e.voided_at
                FROM sale_lines l LEFT JOIN commission_entries e
                    ON e.sale_id = l.sale_id AND e.product_id = l.product_id
                WHERE l.sale_id = ? ORDER BY l.name""",
        (sale_id,),
    )
    return result


def register_sale(db, data):
    key = string(data, "request_key", "a chave da venda", 80, required=True)
    existing = db.execute("SELECT id FROM sales WHERE request_key = ?", (key,)).fetchone()
    if existing:
        return sale(db, existing["id"])
    payment = choice(data, "payment", "a forma de pagamento", PAYMENTS)
    seller_id = data.get("seller_id")
    if seller_id is not None:
        seller_id = integer(data, "seller_id", "O código do vendedor", 1)
        seller(db, seller_id)
    lines = data.get("lines")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
        raise Problem("Adicione entre 1 e 100 produtos à venda.")
    seen = set()
    items = []
    for line in lines:
        if not isinstance(line, dict):
            raise Problem("Item de venda inválido.")
        product_id = integer(line, "product_id", "O código interno", 1)
        if product_id in seen:
            raise Problem("Cada produto deve aparecer uma vez por venda.")
        seen.add(product_id)
        item = product(db, product_id)
        quantity = integer(line, "quantity", "A quantidade", 1, 9_999)
        if quantity > item["stock"]:
            raise Problem(f"Estoque insuficiente para {item['name']}. Disponível: {item['stock']}.", 409)
        catalog_price = integer(line, "price_cents", "O preço de catálogo em centavos", 0)
        if catalog_price != item["price_cents"]:
            raise Problem(f"O preço de {item['name']} mudou. Confira o total e tente novamente.", 409)
        unit_price = catalog_price
        if "unit_price_cents" in line:
            unit_price = integer(line, "unit_price_cents", "O preço negociado em centavos", 0, catalog_price)
        rate = None
        if seller_id:
            rate = integer(line, "commission_rate", "O percentual de comissão", 5, 10)
            if rate not in comissoes.RATES:
                raise Problem("Selecione uma comissão de 5% ou 10%.")
        items.append((item, quantity, rate, unit_price))
    subtotal = sum(unit_price * quantity for _, quantity, _, unit_price in items)
    discount = data.get("discount_cents", 0)
    if type(discount) is not int or not 0 <= discount <= subtotal:
        raise Problem("O desconto da venda deve estar entre zero e o subtotal dos itens.")
    sold_at = now().isoformat(timespec="seconds")
    sale_id = db.execute(
        "INSERT INTO sales (request_key, sold_at, payment, total_cents, discount_cents) VALUES (?, ?, ?, ?, ?)",
        (key, sold_at, payment, subtotal - discount, discount),
    ).lastrowid
    cumulative = allocated = 0
    for item, quantity, rate, unit_price in items:
        gross = quantity * unit_price
        cumulative += gross
        # O rateio acumulado mantém a soma dos descontos exata em centavos.
        next_allocated = discount * cumulative // subtotal if subtotal else 0
        line_discount = next_allocated - allocated
        allocated = next_allocated
        ledger_id = local_product_id(db, item)
        db.execute(
            """INSERT INTO sale_lines (sale_id, product_id, sku, name, quantity, price_cents,
                                       catalog_price_cents, discount_cents)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (sale_id, ledger_id, item["sku"] or f'#{item["id"]}', item["name"], quantity,
             unit_price, item["price_cents"], line_discount),
        )
        db.execute(
            "UPDATE catalog.produtos SET estoque = estoque - ? WHERE id = ?",
            (quantity, item["id"]),
        )
        if seller_id:
            net = gross - line_discount
            db.execute(
                comissoes.INSERT_SALE,
                (seller_id, sale_id, ledger_id, sold_at, item["name"], rate,
                 net, comissoes.amount_on_sale(net, rate)),
            )
    return sale(db, sale_id)


def seller(db, seller_id):
    return one(db, "SELECT id, name FROM sellers WHERE id = ?", (seller_id,), "Vendedor não encontrado.")


def save_seller(db, data, allow_existing=False):
    name = " ".join(string(data, "name", "o nome do vendedor", 100, required=True).split())
    key = name.casefold()
    result = db.execute(
        "INSERT INTO sellers (name, name_key) VALUES (?, ?) ON CONFLICT(name_key) DO NOTHING",
        (name, key),
    )
    if result.rowcount == 0 and not allow_existing:
        raise Problem("Já existe um vendedor com esse nome.", 409)
    return dict(db.execute("SELECT id, name FROM sellers WHERE name_key = ?", (key,)).fetchone())


def open_commission_period(db, seller_id):
    boundary = db.execute(f"SELECT {comissoes.ACTIVE_BOUNDARY} FROM sellers s WHERE s.id = ?", (seller_id,)).fetchone()[0]
    result = db.execute(
        """SELECT COALESCE(MAX(id), ?), COALESCE(SUM(CASE WHEN voided_at IS NULL THEN amount_cents END), 0)
           FROM commission_entries WHERE seller_id = ? AND id > ?""",
        (boundary, seller_id, boundary),
    ).fetchone()
    return boundary, result[0], result[1]


def commission_statement(db, seller_id, period_id=None):
    account = seller(db, seller_id)
    account["period"] = None
    if period_id:
        period = one(
            db, """SELECT id, first_after_id, last_entry_id, closed_at FROM commission_periods
                   WHERE id = ? AND seller_id = ? AND reopened_at IS NULL""",
            (period_id, seller_id), "Período quitado não encontrado.",
        )
        account["period"] = period
        first, last = period["first_after_id"], period["last_entry_id"]
    else:
        first, last, _ = open_commission_period(db, seller_id)
        account["closed_periods"] = rows(
            db, """SELECT id, closed_at, payment_id, paid_cents FROM commission_periods WHERE seller_id = ?
                   AND reopened_at IS NULL ORDER BY id DESC""", (seller_id,),
        )
    account["entries"] = rows(
        db, """SELECT e.id, e.recorded_at, e.description, e.sale_id, e.rate, e.sale_cents, e.amount_cents,
                    e.is_reimbursement, e.voided_at, e.void_reason, l.quantity
                FROM commission_entries e LEFT JOIN sale_lines l
                    ON l.sale_id = e.sale_id AND l.product_id = e.product_id
                WHERE e.seller_id = ? AND e.id > ? AND e.id <= ?
                ORDER BY e.recorded_at DESC, e.id DESC""", (seller_id, first, last),
    )
    return account


def register_commission_payment(db, data, *, close=False):
    seller_id = integer(data, "seller_id", "O código do vendedor", 1)
    seller(db, seller_id)
    key = string(data, "request_key", "a chave do pagamento", 80, required=True)
    amount = integer(data, "amount_cents", "O valor do pagamento em centavos", 0 if close else 1, 999_999_999_999_999)
    period = db.execute(
        "SELECT id, seller_id, payment_id, paid_cents FROM commission_periods WHERE request_key = ?", (key,)
    ).fetchone()
    if period:
        if period["seller_id"] != seller_id or period["paid_cents"] != amount:
            raise Problem("Essa quitação já foi registrada com outro valor ou vendedor.", 409)
        return {"id": period["payment_id"], "period_id": period["id"]}
    record = db.execute("SELECT id, seller_id, amount_cents FROM commission_entries WHERE request_key = ?", (key,)).fetchone()
    if record:
        if close or record["seller_id"] != seller_id or record["amount_cents"] != -amount:
            raise Problem("Esse pagamento já foi registrado com outro valor ou vendedor.", 409)
        return {"id": record["id"]}
    first, last, balance = open_commission_period(db, seller_id)
    if close and (last == first or amount != balance):
        raise Problem("O saldo mudou ou não há período para fechar. Confira o extrato.", 409)
    closing = close or amount == balance
    timestamp = now().isoformat(timespec="seconds")
    payment_id = None
    if amount:
        payment_id = db.execute(
            """INSERT INTO commission_entries
                    (seller_id, request_key, recorded_at, description, sale_cents, amount_cents)
               VALUES (?, ?, ?, ?, 0, ?)""",
            (seller_id, key, timestamp, "Quitação de comissão" if closing else "Pagamento de comissão", -amount),
        ).lastrowid
    result = {"id": payment_id}
    if closing:
        result["period_id"] = db.execute(
            """INSERT INTO commission_periods
                (seller_id, first_after_id, last_entry_id, payment_id, request_key, paid_cents, closed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (seller_id, first, payment_id or last, payment_id, key, amount, timestamp),
        ).lastrowid
    return result


def close_commission_period(db, data):
    return register_commission_payment(db, data, close=True)


def register_commission_reimbursement(db, data):
    seller_id = integer(data, "seller_id", "O código do vendedor", 1)
    seller(db, seller_id)
    key = string(data, "request_key", "a chave do lançamento", 80, required=True)
    description = string(data, "description", "a descrição do recebimento", 200, required=True)
    amount = integer(data, "amount_cents", "O valor em centavos", 1, 999_999_999_999_999)
    record = db.execute(
        """SELECT id, seller_id, amount_cents, description, is_reimbursement
           FROM commission_entries WHERE request_key = ?""", (key,),
    ).fetchone()
    if record:
        if (record["seller_id"], record["amount_cents"], record["description"], record["is_reimbursement"]) != (
            seller_id, amount, description, 1,
        ):
            raise Problem("Já existe outro lançamento com essa chave.", 409)
        return {"id": record["id"]}
    if db.execute("SELECT 1 FROM commission_periods WHERE request_key = ?", (key,)).fetchone():
        raise Problem("Já existe uma quitação com essa chave.", 409)
    entry_id = db.execute(
        """INSERT INTO commission_entries
           (seller_id, request_key, recorded_at, description, sale_cents, amount_cents, is_reimbursement)
           VALUES (?, ?, ?, ?, 0, ?, 1)""",
        (seller_id, key, now().isoformat(timespec="seconds"), description, amount),
    ).lastrowid
    return {"id": entry_id}


def void_commission(db, entry_id, data):
    reason = string(data, "reason", "o motivo do estorno", 200, required=True)
    entry = one(db, "SELECT seller_id, voided_at FROM commission_entries WHERE id = ?", (entry_id,),
                "Lançamento de comissão não encontrado.")
    if entry["voided_at"]:
        raise Problem("Esse lançamento já foi estornado.", 409)
    period = db.execute(
        """SELECT id, last_entry_id, payment_id FROM commission_periods WHERE seller_id = ?
           AND reopened_at IS NULL ORDER BY id DESC LIMIT 1""", (entry["seller_id"],),
    ).fetchone()
    timestamp = now().isoformat(timespec="seconds")
    if period and entry_id <= period["last_entry_id"]:
        if period["payment_id"] != entry_id:
            raise Problem("Esse lançamento pertence a um período fechado.", 409)
        db.execute("UPDATE commission_periods SET reopened_at = ? WHERE id = ?", (timestamp, period["id"]))
    db.execute("UPDATE commission_entries SET voided_at = ?, void_reason = ? WHERE id = ?", (timestamp, reason, entry_id))
    return {"seller_id": entry["seller_id"]}


def import_commissions(db, data):
    content = string(data, "content", "O conteúdo do arquivo CSV", 180_000, required=True)
    try:
        entries = comissoes.parse_legacy_csv(content, TZ)
    except (ValueError, csv.Error) as error:
        raise Problem(str(error)) from None
    account = save_seller(db, data, allow_existing=True)
    before = db.total_changes
    db.executemany(
        """INSERT INTO commission_entries
            (seller_id, import_key, recorded_at, description, rate, sale_cents, amount_cents)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(seller_id, import_key) DO NOTHING""",
        ((account["id"], *entry) for entry in entries),
    )
    imported = db.total_changes - before
    return {"seller_id": account["id"], "imported": imported, "already_imported": len(entries) - imported}


def dispatch(db, method, path, query, data):
    if method == "GET":
        if path == "/api/config":
            return {"today": now().date().isoformat(), "stages": STAGES, "payments": PAYMENTS,
                    "store": {"name": NOME_LOJA, "suffix": COMPLEMENTO_LOJA},
                    "quote_card_limit": MAX_CARD_INSTALLMENTS,
                    "commission_rates": [{"rate": rate, "label": label} for rate, label in comissoes.RATE_LABELS.items()]}
        if path == "/api/orders":
            search = query.get("q", [""])[0].strip()[:150]
            stage = query.get("stage", [""])[0]
            search_id = search.removeprefix("#").lstrip("0") or "0"
            term = f"%{search.casefold()}%"
            return rows(
                db, f"""SELECT {ORDER_FIELDS} FROM orders
                    WHERE (? = '' OR stage = ?) AND
                    (? = '' OR casefold(customer || ' ' || phone || ' ' || equipment) LIKE ?
                     OR CAST(id AS TEXT) = ?)
                    ORDER BY id DESC""", (stage, stage, search, term, search_id),
            )
        if path == "/api/order-stages":
            counts = dict(db.execute("SELECT stage, COUNT(*) FROM orders GROUP BY stage"))
            return [{"stage": stage, "count": counts.get(stage, 0)} for stage in STAGES]
        if path == "/api/products":
            return rows(db, CATALOG_PRODUCTS + " ORDER BY nome COLLATE NOCASE, id")
        if path == "/api/sales":
            return rows(
                db, f"""SELECT v.id, v.sold_at, v.payment, v.total_cents, attribution.seller
                        FROM sales v LEFT JOIN ({comissoes.SALES_ATTRIBUTION}) attribution
                            ON attribution.sale_id = v.id ORDER BY v.id DESC""",
            )
        if path == "/api/sellers":
            return rows(db, comissoes.BALANCES)
    if method == "POST":
        actions = {
            "/api/orders": reception, "/api/products": save_product, "/api/sales": register_sale,
            "/api/sellers": save_seller, "/api/commission-payments": register_commission_payment,
            "/api/commission-import": import_commissions,
            "/api/commission-settlements": close_commission_period,
            "/api/commission-reimbursements": register_commission_reimbursement,
        }
        if path in actions:
            return actions[path](db, data)
    stage_match = re.fullmatch(r"/api/orders/([1-9][0-9]{0,14})/stage", path)
    if method == "PUT" and stage_match:
        return update_order_stage(db, int(stage_match[1]), data)
    match = re.fullmatch(r"/api/(orders|sales|products|sellers|commission-entries)/([1-9][0-9]{0,14})", path)
    if match:
        kind, identifier = match.groups()
        identifier = int(identifier)
        if method == "GET" and kind != "commission-entries":
            return {"orders": order, "sales": sale, "products": product, "sellers": commission_statement}[kind](db, identifier)
        if method == "PUT" and kind == "orders":
            return update_order(db, identifier, data)
        if method == "PUT" and kind == "products":
            return save_product(db, data, identifier)
        if method == "PUT" and kind == "commission-entries":
            return void_commission(db, identifier, data)
    raise Problem("Página não encontrada.", 404)


def print_order(database, order_id, data):
    width = integer(data, "width", "A largura em milímetros", 25, 58)
    height = integer(data, "height", "A altura em milímetros", 20, 250)
    number = choice(data, "number", "o campo de número", ("os", "phone"))
    with connect(database) as db:
        entry = order(db, order_id)
    imprimir_etiqueta(entry, width, height, number)
    return {"sent": True}


def draft_order(database, order_id, data, gemini):
    with connect(database) as db:
        entry = order(db, order_id)
    document = entry["document"]
    context = {
        "equipamento": entry["equipment"],
        "marca": string(data, "brand", "A marca", 100) if "brand" in data else document.get("brand", ""),
        "modelo": string(data, "model", "O modelo", 100) if "model" in data else document.get("model", ""),
        "serviço solicitado": string(data, "brief", "a descrição breve do serviço", 5000, required=True),
        "sintomas relatados ou constatações fornecidas": string(data, "findings", "O diagnóstico", 5000),
    }
    model, api_key = gemini
    return generate_draft(model, api_key, context)


class Handler(BaseHTTPRequestHandler):
    def log_request(self, code="-", size="-"):
        self.log_message('"%s %s %s" %s %s', self.command, self.path.partition("?")[0], self.request_version, code, size)

    def respond(self, status, payload, content_type, attachment=None, cookie=None, location=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        if location:
            self.send_header("Location", location)
        if attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(payload)

    def handle_request(self):
        path = urlsplit(self.path)
        assets = {
            "/": ("index.html", "text/html"),
            "/style.css": ("style.css", "text/css"),
            "/app.js": ("app.js", "text/javascript"),
            "/login": ("login.html", "text/html"),
            "/ordem.css": ("ordem.css", "text/css"),
            "/ordem.js": ("ordem.js", "text/javascript"),
        }
        try:
            if self.headers.get("Host") not in self.server.allowed_hosts:
                raise Problem("Endereço local inválido.", 403)
            lan = self.server.lan
            local = self.client_address[0] == "127.0.0.1"
            if not local:
                if not lan or not lan.allows(self.client_address[0]):
                    raise Problem("Acesso disponível na rede configurada da loja.", 403)
                public = (self.command == "GET" and path.path in ("/login", "/style.css")
                          or self.command == "POST" and path.path == "/login")
                if not public and not lan.authenticated(self.headers.get("Cookie", "")):
                    if self.command == "GET" and not path.path.startswith("/api/"):
                        return self.respond(303, b"", "text/plain", location="/login")
                    raise Problem("Entre com o código de acesso da loja.", 401)
            if self.command == "POST" and path.path == "/login" and lan:
                if self.headers.get("Origin") not in (None, f"http://{self.headers['Host']}"):
                    raise Problem("A origem da solicitação não é permitida.", 403)
                if self.headers.get_content_type() != "application/x-www-form-urlencoded":
                    raise Problem("Envie o código pelo formulário de acesso.", 415)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 1 <= length <= 2048:
                        raise ValueError()
                    password = parse_qs(self.rfile.read(length).decode()).get("password", [""])[0].strip()
                except ValueError:
                    raise Problem("Código de acesso inválido.") from None
                if len(password) <= 128 and lan.checks_password(password):
                    return self.respond(303, b"", "text/plain", cookie=lan.session_cookie(), location="/")
                error_html = (ROOT / "public" / "login.html").read_text(encoding="utf-8").replace(
                    '<p class="notice error" role="alert" hidden></p>',
                    '<p class="notice error" role="alert">Código de acesso incorreto.</p>',
                )
                return self.respond(401, error_html.encode(), "text/html; charset=utf-8")
            if self.command == "GET" and path.path in assets:
                filename, mime = assets[path.path]
                return self.respond(200, (ROOT / "public" / filename).read_bytes(), f"{mime}; charset=utf-8")
            document_match = re.fullmatch(r"/os/([1-9][0-9]{0,14})(/whatsapp)?", path.path)
            if self.command == "GET" and document_match:
                with connect(self.server.database) as db:
                    entry = order(db, int(document_match[1]))
                emission = now().strftime("%d/%m/%Y")
                if document_match[2]:
                    url = link_orcamento(entry, emission)
                    if not url:
                        raise Problem("Salve o orçamento e informe um telefone válido com DDD na OS.", 400)
                    return self.respond(303, b"", "text/plain", location=url)
                html = render_document(entry, emission)
                return self.respond(200, html.encode(), "text/html; charset=utf-8")
            report_match = re.fullmatch(r"/comissoes/([1-9][0-9]{0,14})(?:/([1-9][0-9]{0,14}))?/(pdf|relatorio)", path.path)
            if self.command == "GET" and report_match:
                seller_id, period_id, format_name = report_match.groups()
                with connect(self.server.database) as db:
                    db.execute("BEGIN")
                    statement = commission_statement(db, int(seller_id), int(period_id) if period_id else None)
                emission = now().strftime("%d/%m/%Y")
                if format_name == "pdf":
                    pdf = download_pdf(render_report(statement, emission, for_pdf=True))
                    if pdf is not None:
                        period_tag = period_id or "atual"
                        return self.respond(200, pdf, "application/pdf", f"comissoes-{seller_id}-{period_tag}.pdf")
                html = render_report(statement, emission)
                return self.respond(200, html.encode(), "text/html; charset=utf-8")
            data = {}
            write = self.command != "GET"
            if write:
                if self.headers.get("Origin") not in (None, f"http://{self.headers['Host']}"):
                    raise Problem("A origem da solicitação não é permitida.", 403)
                if self.headers.get_content_type() != "application/json":
                    raise Problem("Envie os dados em JSON.", 415)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 1 <= length <= 256_000:
                        raise Problem("Tamanho da solicitação inválido.", 413)
                    data = json.loads(self.rfile.read(length))
                except (ValueError, RecursionError):
                    raise Problem("JSON inválido.") from None
                if not isinstance(data, dict):
                    raise Problem("Formato de dados inválido.")
            if self.command == "POST" and path.path == "/api/logout" and lan:
                return self.respond(200, b'{"ok":true}', "application/json",
                                    cookie=f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict")
            print_match = re.fullmatch(r"/api/orders/([1-9][0-9]{0,14})/print", path.path)
            draft_match = re.fullmatch(r"/api/orders/([1-9][0-9]{0,14})/draft", path.path)
            if self.command == "POST" and print_match:
                result = print_order(self.server.database, int(print_match[1]), data)
                status = 200
            elif self.command == "POST" and draft_match:
                result = draft_order(self.server.database, int(draft_match[1]), data, self.server.gemini)
                status = 200
            else:
                uses_catalog = (
                    path.path == "/api/products"
                    or path.path.startswith("/api/products/")
                    or (path.path == "/api/sales" and self.command == "POST")
                )
                catalog = self.server.catalog_database if uses_catalog else None
                with connect(self.server.database, write=write, catalog=catalog) as db:
                    db.create_function("casefold", 1, str.casefold)
                    result = dispatch(db, self.command, path.path, parse_qs(path.query), data)
                status = 201 if self.command == "POST" else 200
                if self.command == "GET" and path.path == "/api/config" and lan:
                    result["network"] = {"url": lan.url, "code": lan.password} if local else {"remote": True}
        except (Problem, ErroImpressao, DraftError) as error:
            status, result = error.status, {"error": str(error)}
        except CatalogStorageError as error:
            status, result = 503, {"error": str(error)}
        except sqlite3.OperationalError as error:
            self.log_error("Erro de armazenamento: %s", error)
            status, result = 503, {"error": "Banco temporariamente indisponível. Tente novamente."}
        self.respond(status, json.dumps(result, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    do_GET = do_POST = do_PUT = handle_request


def main():
    parser = argparse.ArgumentParser(description="Sistema local de atendimento e vendas.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--lan", help="IPv4 do computador da loja com a máscara da rede, por exemplo 192.168.1.8/24")
    parser.add_argument("--ai-model", help="Modelo do Gemini para rascunhos de laudo")
    parser.add_argument("--gemini-env", type=Path, default=BOT_ROOT / ".env",
                        help="Arquivo de configuração do Gemini")
    parser.add_argument("--database", type=Path, default=ROOT / "dados" / "loja.sqlite3",
                        help="Banco de ordens de serviço, vendas e comissões da loja")
    parser.add_argument("--catalog-database", type=Path,
                        default=BOT_ROOT / os.getenv("BOT_DB_PATH", "database/produtos.db"),
                        help="Banco do Messenger Bot que compartilha produtos e estoque")
    args = parser.parse_args()
    try:
        interface = local_network(args.lan) if args.lan else None
    except ValueError as error:
        parser.error(str(error))
    with ThreadingHTTPServer(("0.0.0.0" if interface else "127.0.0.1", args.port), Handler) as server:
        try:
            if args.catalog_database.resolve() == args.database.resolve():
                raise ValueError("Informe bancos diferentes para o catálogo do bot e a origem da loja.")
            args.database.parent.mkdir(parents=True, exist_ok=True)
            with connect(args.database) as db:
                db.executescript(SCHEMA)
                comissoes.migrate_entries(db)
                migrate_sale_discounts(db)
            with connect(args.database, catalog=args.catalog_database) as db:
                initialize_catalog(db)
            port = server.server_address[1]
            access_file = args.database.with_suffix(args.database.suffix + ".acesso-rede")
            server.lan = LanAccess(interface, port, access_file) if interface else None
        except (ValueError, OSError, sqlite3.Error) as error:
            parser.exit(1, f"Não foi possível conectar a loja ao catálogo {args.catalog_database}: {error}\n")
        port = server.server_address[1]
        server.allowed_hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        if interface:
            server.allowed_hosts.add(f"{interface.ip}:{port}")
        server.database = args.database
        server.catalog_database = args.catalog_database
        server.gemini = gemini_config(args.gemini_env, args.ai_model)
        print(f"Sistema da loja em http://127.0.0.1:{port}", flush=True)
        if server.lan:
            print(f"Acesso na rede em {server.lan.url}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
