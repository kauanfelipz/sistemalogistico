import argparse
import csv
import json
import logging
import os
import re
import sqlite3
import ssl
import secrets
import sys
from contextlib import contextmanager, nullcontext
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import acesso_rede as access
import cep_ibge
import certificado_fiscal
import comissoes
import configuracao_fiscal
import danfe_nfe
import entradas_fiscais as entradas
import faturamento
import fiscal
import historico_fiscal
import emissao_fiscal as emissao
from plataforma_loja import pasta_dados
from acesso_rede import COOKIE, LanAccess, local_network
from assistente_os import DraftError, gemini_config, generate_draft, sanitize_context
from armazenamento_loja import (
    CATALOG_PRODUCTS, CatalogStorageError, attach_catalog, initialize_catalog, local_product_id, require_atomic_journals,
)
from identidade import COMPLEMENTO_LOJA, NOME_LOJA
from impressora import ErroImpressao, imprimir_etiqueta
from ordem_documento import MAX_CARD_INSTALLMENTS, quote_items, render_document, render_sales_quote, total_item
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
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '',
    customer_doc TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '',
    request_key TEXT UNIQUE, revision INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS customer_lookup ON customers(name COLLATE NOCASE, phone);
CREATE TABLE IF NOT EXISTS customer_orders (
    order_id INTEGER PRIMARY KEY REFERENCES orders(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id)
);
CREATE INDEX IF NOT EXISTS customer_history ON customer_orders(customer_id, order_id);
CREATE TABLE IF NOT EXISTS sales_quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_key TEXT NOT NULL UNIQUE,
    issued_on TEXT NOT NULL,
    customer TEXT NOT NULL,
    phone TEXT NOT NULL,
    content TEXT NOT NULL,
    total_cents INTEGER NOT NULL,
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
    discount_cents INTEGER NOT NULL DEFAULT 0 CHECK (discount_cents >= 0),
    customer_name TEXT
);
CREATE TABLE IF NOT EXISTS sale_cancellations (
    sale_id INTEGER PRIMARY KEY REFERENCES sales(id),
    cancelled_at TEXT NOT NULL, cancelled_by TEXT NOT NULL, reason TEXT NOT NULL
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
""" + comissoes.SCHEMA + faturamento.SCHEMA + fiscal.SCHEMA + entradas.SCHEMA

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
    entry["fiscal_documents"] = fiscal.documents(db, "orders", order_id)
    entry["emission"] = fiscal_status(db, "NFSe", order_id)
    if not quote_items(entry["document"]):
        entry["quote_whatsapp"] = "no_items"
    else:
        entry["quote_whatsapp"] = "available" if numero_whatsapp(entry["phone"]) else "no_phone"
    entry["stage_history"] = rows(
        db, "SELECT stage, changed_at FROM order_stage_events WHERE order_id = ? ORDER BY id DESC",
        (order_id,),
    ) or [{"stage": entry["stage"], "changed_at": None}]
    return entry


def migrate_customers_address(db):
    columns = {row["name"] for row in db.execute("PRAGMA table_info(customers)")}
    for name in ("cep", "street", "number", "extra", "district", "city", "uf", "ibge"):
        if name not in columns:
            db.execute(f"ALTER TABLE customers ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")


def _compose_address(street, number, extra, district, city, uf, cep):
    parts = []
    if street:
        parts.append(", ".join(filter(None, [street, number, extra])))
    if district:
        parts.append(district)
    if city or uf:
        parts.append("/".join(filter(None, [city, uf])))
    if cep and len(cep) == 8:
        parts.append(f"CEP {cep[:5]}-{cep[5:]}")
    return " · ".join(parts)[:250]


def customer_record(db, customer_id):
    return one(db, """SELECT id,name,phone,customer_doc,address,
                             cep,street,number,extra,district,city,uf,ibge,revision
                      FROM customers WHERE id=?""",
               (customer_id,), "Cliente não encontrado.")


def save_customer(db, data, customer_id=None):
    name = string(data, "name", "o nome do cliente", 100, required=True)
    phone = string(data, "phone", "o telefone", 35)
    doc = string(data, "customer_doc", "o CPF/CNPJ", 30)
    cep = re.sub(r"[.\s-]", "", string(data, "cep", "o CEP", 9))
    if cep and not re.fullmatch(r"[0-9]{8}", cep):
        raise Problem("Informe um CEP válido com 8 dígitos numéricos.")
    street = string(data, "street", "o logradouro", 60)
    number = string(data, "number", "o número do endereço", 60)
    extra = string(data, "extra", "o complemento", 60)
    district = string(data, "district", "o bairro", 60)
    city = string(data, "city", "o município", 60)
    uf = string(data, "uf", "a UF", 2).upper()
    if uf and uf not in cep_ibge.UF_CODES:
        raise Problem("Informe uma sigla de UF válida.")
    ibge = re.sub(r"\s", "", string(data, "ibge", "o código IBGE do município", 7))
    if ibge:
        ibge = cep_ibge.validar_codigo_ibge(ibge, uf)
    elif uf and city:
        resolved = cep_ibge.resolver_municipio_ibge(uf, city)
        if resolved:
            ibge = resolved["ibge"]
            city = resolved["municipio"]
    address = string(data, "address", "o endereço", 250)
    if not address and any((street, district, city, uf, cep)):
        address = _compose_address(street, number, extra, district, city, uf, cep)
    fields = (name, phone, doc, address, cep, street, number, extra, district, city, uf, ibge)
    if customer_id is None:
        key = string(data, "request_key", "a chave do cadastro", 80, required=True)
        db.execute("""INSERT INTO customers(name,phone,customer_doc,address,cep,street,number,extra,district,city,uf,ibge,request_key)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(request_key) DO NOTHING""", (*fields, key))
        customer_id = db.execute("SELECT id FROM customers WHERE request_key=?", (key,)).fetchone()[0]
    else:
        revision = integer(data, "revision", "A revisão", 1)
        if not db.execute("""UPDATE customers
                             SET name=?,phone=?,customer_doc=?,address=?,cep=?,street=?,number=?,extra=?,
                                 district=?,city=?,uf=?,ibge=?,revision=revision+1
                             WHERE id=? AND revision=?""", (*fields, customer_id, revision)).rowcount:
            raise Problem("Cadastro alterado em outra tela. Reabra o cliente antes de salvar.", 409)
    return customer_record(db, customer_id)


def customer_from_history(db, name, phone, doc, address):
    if phone or doc:
        matches = db.execute("""SELECT id FROM customers WHERE name=? COLLATE NOCASE AND phone=?
                                AND customer_doc=? LIMIT 2""", (name, phone, doc)).fetchall()
        if len(matches) == 1:
            return matches[0][0]
    return db.execute("INSERT INTO customers(name,phone,customer_doc,address) VALUES(?,?,?,?)",
                      (name, phone, doc, address)).lastrowid


def link_previous_customers(db):
    for row in db.execute("""SELECT o.id,o.customer,o.phone,d.content FROM orders o
                             LEFT JOIN customer_orders c ON c.order_id=o.id
                             LEFT JOIN order_documents d ON d.order_id=o.id
                             WHERE c.order_id IS NULL ORDER BY o.id DESC""").fetchall():
        detail = json.loads(row["content"] or "{}")
        customer_id = customer_from_history(db, row["customer"], row["phone"],
                                          detail.get("customer_doc", ""), detail.get("address", ""))
        db.execute("INSERT INTO customer_orders VALUES(?,?)", (row["id"], customer_id))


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
    if data.get("customer_id") is not None:
        customer_id = integer(data, "customer_id", "o cliente", 1)
    else:
        name = string(data, "customer", "o nome do cliente", 100, required=True)
        phone = string(data, "phone", "o telefone", 35)
        customer_id = db.execute("INSERT INTO customers(name,phone) VALUES(?,?)", (name, phone)).lastrowid
    customer = customer_record(db, customer_id)
    inserted = db.execute(
        """INSERT INTO orders (request_key, customer, phone, equipment, received_on, condition_notes)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (key, customer["name"], customer["phone"],
         string(data, "equipment", "o equipamento", 150, required=True), received,
         string(data, "condition_notes", "as observações de entrada", 2000)),
    )
    order_id = inserted.lastrowid
    db.execute("INSERT INTO customer_orders VALUES(?,?)", (order_id, customer_id))
    if brand or model or customer["customer_doc"] or customer["address"]:
        save_order_document(db, order_id, {"brand": brand, "model": model,
                            "customer_doc": customer["customer_doc"], "address": customer["address"]})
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
        if "fiscal_codes" not in detail and "fiscal_codes" in current["document"]:
            detail["fiscal_codes"] = current["document"]["fiscal_codes"]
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
    if "fiscal_codes" in detail:
        result["fiscal_codes"] = fiscal.validate_codes(detail["fiscal_codes"], fiscal.SERVICE_CODES)
    return validate_quote(detail, result)


def validate_quote(detail, result, *, products_only=False):
    result["quote_days"] = integer(detail, "quote_days", "A validade em dias úteis", 0, 365)
    items = detail.get("items")
    if not isinstance(items, list) or len(items) > 60:
        raise Problem("O orçamento aceita até 60 itens.")
    if products_only and not items:
        raise Problem("Adicione pelo menos um produto.")
    result["items"] = []
    for item in items:
        if not isinstance(item, dict):
            raise Problem("Item de serviço ou componente inválido.")
        name = string(item, "name", "a descrição do item", 350, required=True)
        quantity = integer(item, "quantity_milli", "A quantidade em milésimos", 1, 9_999_999)
        unit = integer(item, "price_cents", "O valor unitário em centavos", 0)
        line = {"name": name, "quantity_milli": quantity, "price_cents": unit}
        if products_only or item.get("product_id") is not None:
            line["product_id"] = integer(item, "product_id", "O identificador do produto", 1, 2**53 - 1)
            if quantity % 1000:
                raise Problem("Informe uma quantidade inteira para produtos do catálogo.")
        if not products_only and item.get("fiscal_kind"):
            line["fiscal_kind"] = choice(item, "fiscal_kind", "o tipo de item", ("part", "service"))
            if "product_id" in line and line["fiscal_kind"] != "part":
                raise Problem("Produtos do catálogo devem ser classificados como peças ou produtos.")
        result["items"].append(line)
    result["service_price_cents"] = None
    if not products_only and detail.get("service_price_cents") is not None:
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


def sales_quote(db, quote_id):
    entry = one(db, "SELECT * FROM sales_quotes WHERE id = ?", (quote_id,), "Orçamento não encontrado.")
    entry["document"] = json.loads(entry.pop("content"))
    entry.pop("request_key")
    entry["quote_whatsapp"] = "available" if numero_whatsapp(entry["phone"]) else "no_phone"
    return entry


def save_sales_quote(db, data, quote_id=None):
    if quote_id is None:
        key = string(data, "request_key", "a chave do orçamento", 80, required=True)
        existing = db.execute("SELECT id FROM sales_quotes WHERE request_key = ?", (key,)).fetchone()
        if existing:
            return sales_quote(db, existing["id"])
    else:
        current = sales_quote(db, quote_id)
        if integer(data, "revision", "A revisão", 1) != current["revision"]:
            raise Problem("O orçamento mudou em outra tela. Reabra antes de salvar.", 409)
    customer = string(data, "customer", "o nome do cliente", 100, required=True)
    phone = string(data, "phone", "o telefone", 35)
    document = validate_quote(data, {
        "customer_doc": string(data, "customer_doc", "O CPF/CNPJ", 30),
        "payment_terms": string(data, "payment_terms", "As condições de pagamento", 2500),
    }, products_only=True)
    total = sum(total_item(item) for item in document["items"]) - document["discount_cents"]
    fields = (customer, phone, json.dumps(document, ensure_ascii=False), total)
    if quote_id is None:
        quote_id = db.execute(
            """INSERT INTO sales_quotes (customer, phone, content, total_cents, issued_on, request_key)
               VALUES (?, ?, ?, ?, ?, ?)""", (*fields, now().date().isoformat(), key),
        ).lastrowid
    else:
        db.execute("""UPDATE sales_quotes SET customer = ?, phone = ?, content = ?, total_cents = ?,
                      revision = revision + 1 WHERE id = ?""", (*fields, quote_id))
    return sales_quote(db, quote_id)


def product(db, product_id):
    item = one(db, CATALOG_PRODUCTS + " AND p.id = ?", (product_id,), "Produto não encontrado.")
    item["fiscal_codes"] = json.loads(item["fiscal_codes"])
    return item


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
    codes = fiscal.validate_codes(data["fiscal_codes"], fiscal.PRODUCT_CODES) if "fiscal_codes" in data else None
    product_fiscal = fiscal.validate_product_fiscal(data)
    if product_fiscal.get("tax_profile"):
        cfg = emissao.read_settings(emissao.settings_path(), allow_missing=True)
        if not emissao.find_tax_profile(cfg, product_fiscal["tax_profile"]):
            raise Problem("O perfil tributário selecionado não existe na configuração fiscal.")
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
    item = product(db, product_id)
    local_id = local_product_id(db, item)
    if "cost_cents" in data:
        cost = data["cost_cents"]
        if cost is not None:
            cost = integer(data, "cost_cents", "O custo em centavos", 0)
        if cost != item["cost_cents"]:
            db.execute("UPDATE products SET cost_cents = ? WHERE id = ?", (cost, local_id))
            item["cost_cents"] = cost
    if "stock_minimum" in data:
        minimum = data["stock_minimum"]
        if minimum is not None:
            minimum = integer(data, "stock_minimum", "O limite de estoque baixo", 0)
        if minimum != item["stock_minimum"]:
            db.execute("UPDATE products SET stock_minimum = ? WHERE id = ?", (minimum, local_id))
            item["stock_minimum"] = minimum
    if codes is not None and codes != item["fiscal_codes"]:
        db.execute("UPDATE products SET fiscal_codes = ? WHERE id = ?", (json.dumps(codes), local_id))
        item["fiscal_codes"] = codes
    if product_fiscal:
        updates = {col: val for col, val in product_fiscal.items() if val != item.get(col, "")}
        if updates:
            assignments = ", ".join(f"{col} = ?" for col in updates)
            db.execute(f"UPDATE products SET {assignments} WHERE id = ?", (*updates.values(), local_id))
            item.update(updates)
    return item


def migrate_sale_customer(db):
    columns = {row["name"] for row in db.execute("PRAGMA table_info(sales)")}
    if "customer_name" not in columns:
        db.execute("ALTER TABLE sales ADD COLUMN customer_name TEXT")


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
        db, f"""SELECT v.id, v.sold_at, v.payment, v.total_cents, v.discount_cents, v.customer_name,
                    attribution.seller,
                    COALESCE(attribution.commission_cents, 0) AS commission_cents,
                    c.cancelled_at, c.cancelled_by, c.reason AS cancel_reason
                FROM sales v LEFT JOIN ({comissoes.SALES_ATTRIBUTION}) attribution
                    ON attribution.sale_id = v.id
                LEFT JOIN sale_cancellations c ON c.sale_id = v.id WHERE v.id = ?""",
        (sale_id,), "Venda não encontrada.",
    )
    customer_name = (result.pop("customer_name") or "").strip() or "Não identificado"
    result["customer_name"] = result["cliente_nome"] = customer_name
    result["fiscal_documents"] = fiscal.documents(db, "sales", sale_id)
    result["emission"] = ({"state": "cancelada", "message": "Venda cancelada. A emissão está desabilitada."}
                          if result["cancelled_at"] else fiscal_status(db, "65", sale_id))
    emission = result["emission"]
    environment = emission.get("environment")
    linked = any(doc["environment"] == environment for doc in result["fiscal_documents"])
    result["nfe55"] = sale_nfe55_status(db, result)
    if linked and emission["state"] != "autorizada":
        emission.update(state="vinculada", message="Já existe um XML vinculado à venda neste ambiente.")
    elif result["nfe55"]["state"] in ("pendente", "ausente"):
        emission.update(state="nfe55_pendente", message="Consulte o envio da NF-e 55 antes de emitir uma NFC-e.")
    result["uses_current_fiscal_codes"] = emission["state"] in ("nova", "rejeitada", "configurar")
    result["lines"] = rows(
        db, """SELECT l.product_id, l.sku, l.name, l.quantity, l.price_cents, l.catalog_price_cents,
                    l.discount_cents, l.cost_cents,
                    CASE WHEN ? THEN COALESCE(p.fiscal_codes, l.fiscal_codes) ELSE l.fiscal_codes END AS fiscal_codes,
                    CASE WHEN ? THEN COALESCE(p.tax_profile, '') ELSE '' END AS prod_tax_profile,
                    CASE WHEN ? THEN COALESCE(p.origem, '') ELSE '' END AS prod_origem,
                    CASE WHEN ? THEN COALESCE(p.gtin, '') ELSE '' END AS prod_gtin,
                    CASE WHEN ? THEN COALESCE(p.unidade_comercial, '') ELSE '' END AS prod_unidade,
                    CASE WHEN ? THEN COALESCE(p.cest, '') ELSE '' END AS prod_cest,
                    e.rate, e.amount_cents AS commission_cents, e.voided_at
                FROM sale_lines l LEFT JOIN products p ON p.id=l.product_id
                LEFT JOIN commission_entries e
                    ON e.sale_id = l.sale_id AND e.product_id = l.product_id
                WHERE l.sale_id = ? ORDER BY l.name""",
        ((result["uses_current_fiscal_codes"],) * 6) + (sale_id,),
    )
    for line in result["lines"]:
        codes = json.loads(line["fiscal_codes"])
        line["fiscal_codes"] = codes
        use_live = result["uses_current_fiscal_codes"]
        line["tax_profile"] = (line.pop("prod_tax_profile") if use_live else "") or codes.get("tax_profile", "")
        line["origem"] = (line.pop("prod_origem") if use_live else "") or codes.get("origem", "")
        line["gtin"] = (line.pop("prod_gtin") if use_live else "") or codes.get("gtin", "")
        line["unidade_comercial"] = (line.pop("prod_unidade") if use_live else "") or codes.get("unidade_comercial", "")
        line["cest"] = (line.pop("prod_cest") if use_live else "") or codes.get("cest", "")
    return result


def cancel_sale(db, sale_id, data, username):
    record = sale(db, sale_id)
    if record["cancelled_at"]:
        return record
    reason = string(data, "reason", "o motivo do cancelamento", 200, required=True)
    fiscal_blocked = db.execute("""
        SELECT 1 FROM fiscal_documents WHERE sale_id=? AND environment='1'
        UNION ALL
        SELECT 1 FROM fiscal_issues WHERE origin_id=? AND model IN ('55','65') AND environment='1'
            AND state IN ('pendente', 'autorizada')
    """, (sale_id, sale_id)).fetchone()
    if fiscal_blocked:
        raise Problem("Esta venda tem nota de produção vinculada ou envio em andamento. Confira a situação no Fiscal.", 409)
    if db.execute("""
        SELECT 1 FROM commission_entries e JOIN commission_periods p ON p.seller_id=e.seller_id
        WHERE e.sale_id=? AND e.voided_at IS NULL AND p.reopened_at IS NULL
            AND e.id > p.first_after_id AND e.id <= p.last_entry_id
    """, (sale_id,)).fetchone():
        raise Problem("A comissão desta venda pertence a um período fechado. Confira o período no extrato antes de cancelar.", 409)

    stock_lines = db.execute("""
        SELECT l.name, l.quantity, p.bot_product_id FROM sale_lines l
        JOIN products p ON p.id=l.product_id WHERE l.sale_id=?
    """, (sale_id,))
    for line in stock_lines:
        updated = db.execute("""
            UPDATE catalog.produtos SET estoque=estoque+? WHERE id=? AND estoque+?<=999999999
        """, (line["quantity"], line["bot_product_id"], line["quantity"]))
        if not updated.rowcount:
            raise Problem(f"Não foi possível devolver {line['name']} ao estoque. Confira o cadastro e o saldo do produto.", 409)

    timestamp = now().isoformat(timespec="seconds")
    db.execute("INSERT INTO sale_cancellations VALUES (?,?,?,?)", (sale_id, timestamp, username, reason))
    db.execute("""
        UPDATE commission_entries SET voided_at=?, void_reason=? WHERE sale_id=? AND voided_at IS NULL
    """, (timestamp, f"Cancelamento da venda {sale_id}", sale_id))
    db.execute("INSERT INTO security_audit(actor,action,target,result) VALUES (?,?,?,?)",
               (username, "Cancelar venda", str(sale_id), "concluída"))
    return sale(db, sale_id)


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
    customer_name = data.get("cliente_nome")
    if customer_name is None:
        customer_name = data.get("customer_name", "")
    if not isinstance(customer_name, str) or len(customer_name.strip()) > 100:
        raise Problem("O nome do cliente deve ter até 100 caracteres.")
    customer_name = customer_name.strip() or None
    sold_at = now().isoformat(timespec="seconds")
    sale_id = db.execute(
        """INSERT INTO sales (request_key, sold_at, payment, total_cents, discount_cents, customer_name)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (key, sold_at, payment, subtotal - discount, discount, customer_name),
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
        line_snapshot = dict(item["fiscal_codes"])
        for col in fiscal.PRODUCT_FISCAL_FIELDS:
            if item.get(col):
                line_snapshot[col] = item[col]
        db.execute(
            """INSERT INTO sale_lines (sale_id, product_id, sku, name, quantity, price_cents,
                                       catalog_price_cents, discount_cents, cost_cents, fiscal_codes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (sale_id, ledger_id, item["sku"] or f'#{item["id"]}', item["name"], quantity,
             unit_price, item["price_cents"], line_discount, item["cost_cents"], json.dumps(line_snapshot)),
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


def finance_date(value, label, *, month=False):
    try:
        normalized = value + "-01" if month else value
        if date.fromisoformat(normalized).isoformat() != normalized:
            raise ValueError()
    except (TypeError, ValueError):
        raise Problem(f"Informe {label} válido.") from None
    return value


def finance_payment_date(data):
    paid_on = data.get("paid_on")
    if paid_on is not None:
        finance_date(paid_on, "um dia de pagamento")
        if paid_on > now().date().isoformat():
            raise Problem("A data de pagamento não pode estar no futuro.")
    return paid_on


def check_finance_revision(data, current):
    if integer(data, "revision", "A revisão", 0) != current:
        raise Problem("O lançamento mudou em outra tela. Atualize o faturamento antes de editar.", 409)


def save_order_charge(db, order_id, data):
    current = one(db, """
        SELECT o.stage, COALESCE(c.revision, 0) AS revision
        FROM orders o LEFT JOIN order_charges c ON c.order_id = o.id WHERE o.id = ?
    """, (order_id,), "OS não encontrada.")
    check_finance_revision(data, current["revision"])
    if not current["revision"] and current["stage"] == "Cancelada":
        raise Problem("A OS está cancelada.", 409)
    amount = integer(data, "amount_cents", "O valor em centavos", 1, faturamento.MAX_AMOUNT)
    due_on = data.get("due_on")
    if due_on is not None:
        finance_date(due_on, "um vencimento")
    paid_on = finance_payment_date(data)
    payment = choice(data, "payment", "a forma de pagamento", PAYMENTS) if paid_on else None
    db.execute("""
        INSERT INTO order_charges (order_id, amount_cents, due_on, paid_on, payment)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(order_id) DO UPDATE SET amount_cents = excluded.amount_cents,
            due_on = excluded.due_on, paid_on = excluded.paid_on, payment = excluded.payment,
            revision = order_charges.revision + 1
    """, (order_id, amount, due_on, paid_on, payment))
    return {"order_id": order_id, "revision": current["revision"] + 1}


def save_employee(db, data):
    name = " ".join(string(data, "name", "o nome do funcionário", 100, required=True).split())
    db.execute("INSERT INTO employees (name, name_key) VALUES (?, ?) ON CONFLICT(name_key) DO NOTHING",
               (name, name.casefold()))
    return dict(db.execute("SELECT id, name FROM employees WHERE name_key = ?", (name.casefold(),)).fetchone())


def save_payable(db, data, payable_id=None):
    current = None
    if payable_id is None:
        key = string(data, "request_key", "a chave do lançamento", 80, required=True)
        existing = db.execute("SELECT id FROM payables WHERE request_key = ?", (key,)).fetchone()
        if existing:
            return dict(existing)
    else:
        current = one(db, "SELECT * FROM payables WHERE id = ?", (payable_id,), "Despesa não encontrada.")
        check_finance_revision(data, current["revision"])
    fixed_cost_id = current["fixed_cost_id"] if current else None
    modality = choice({"modality": data.get("modality", "one_off")}, "modality", "a modalidade", ("one_off", "fixed"))
    category = choice(data, "category", "a categoria", ("bill", "salary"))
    employee_id = competence = None
    if category == "salary":
        employee_id = integer(data, "employee_id", "O código do funcionário", 1)
        one(db, "SELECT id FROM employees WHERE id = ?", (employee_id,), "Funcionário não encontrado.")
        competence = finance_date(data.get("competence"), "o mês de referência", month=True)
        if db.execute("""
            SELECT 1 FROM payables WHERE category = 'salary' AND employee_id = ?
                AND competence = ? AND id IS NOT ?
        """, (employee_id, competence, payable_id)).fetchone():
            raise Problem("Já existe um salário para esse funcionário nesse mês.", 409)
    description = string(data, "description", "a descrição da despesa", 150, required=category == "bill")
    amount = integer(data, "amount_cents", "O valor em centavos", 1, faturamento.MAX_AMOUNT)
    due_on = finance_date(data.get("due_on"), "um vencimento")
    paid_on = finance_payment_date(data)
    if fixed_cost_id and (category, employee_id, competence) != (
        current["category"], current["employee_id"], current["competence"]
    ):
        raise Problem("A categoria, o funcionário e o mês de referência fazem parte do custo fixo.", 409)
    if modality == "fixed" and not fixed_cost_id:
        if employee_id and db.execute("""
            SELECT 1 FROM fixed_costs WHERE employee_id = ? AND category = 'salary' AND ended = 0
        """, (employee_id,)).fetchone():
            raise Problem("Já existe um salário fixo ativo para esse funcionário.", 409)
        due_month = faturamento.month_number(due_on)
        offset = faturamento.month_number(competence) - due_month if competence else 0
        fixed_cost_id = db.execute("""
            INSERT INTO fixed_costs (category, description, employee_id, amount_cents, due_day, next_month, competence_offset)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (category, description, employee_id, amount, int(due_on[-2:]), due_month + 1, offset)).lastrowid
    values = (category, description, employee_id, competence, amount, due_on, paid_on)
    if payable_id is None:
        payable_id = db.execute("""
            INSERT INTO payables (category, description, employee_id, competence, amount_cents, due_on,
                                  paid_on, fixed_cost_id, request_key)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (*values, fixed_cost_id, key)).lastrowid
    else:
        db.execute("""
            UPDATE payables SET category = ?, description = ?, employee_id = ?, competence = ?,
                amount_cents = ?, due_on = ?, paid_on = ?, fixed_cost_id = ?, revision = revision + 1 WHERE id = ?
        """, (*values, fixed_cost_id, payable_id))
    return {"id": payable_id}


def update_fixed_cost(db, cost_id, data):
    plan = one(db, "SELECT * FROM fixed_costs WHERE id = ?", (cost_id,), "Custo fixo não encontrado.")
    check_finance_revision(data, plan["revision"])
    if plan["ended"]:
        raise Problem("Este custo fixo já foi encerrado.", 409)
    status = choice(data, "status", "a situação do custo fixo", ("active", "ended"))
    description = string(data, "description", "a descrição da despesa", 150, required=plan["category"] == "bill")
    amount = integer(data, "amount_cents", "O valor em centavos", 1, faturamento.MAX_AMOUNT)
    day = integer(data, "due_day", "O dia do vencimento", 1, 31)
    faturamento.generate_fixed_costs(db, now().date().isoformat())
    db.execute("""
        UPDATE fixed_costs SET description = ?, amount_cents = ?, due_day = ?,
            ended = ?, revision = revision + 1 WHERE id = ?
    """, (description, amount, day, status == "ended", cost_id))
    return {"id": cost_id}


def add_account(db, username, password, admin=False):
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,48}", username):
        raise Problem("Use até 48 letras sem acento, números, ponto, hífen ou sublinhado no usuário.")
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        raise Problem("Use uma senha de 8 a 128 caracteres.")
    try:
        access.create_account(db, username, password, admin)
    except sqlite3.IntegrityError:
        raise Problem("Este usuário já existe.", 409) from None


def manage_accounts(db, method, data):
    if method == "POST":
        add_account(db, data.get("username"), data.get("password"))
    elif method == "PUT" and "action" in data:
        identifier = integer(data, "id", "O usuário", 1)
        one(db, "SELECT id FROM accounts WHERE id=? AND admin=0", (identifier,), "Usuário básico não encontrado.")
        action = data["action"]
        if action == "disable":
            db.execute("INSERT OR IGNORE INTO disabled_accounts VALUES (?)", (identifier,))
        elif action == "enable":
            db.execute("DELETE FROM disabled_accounts WHERE account_id=?", (identifier,))
        elif action == "password":
            password = data.get("password")
            if not isinstance(password, str) or not 8 <= len(password) <= 128:
                raise Problem("Informe uma senha entre 8 e 128 caracteres.")
            salt = secrets.token_bytes(16)
            db.execute("UPDATE accounts SET salt=?,digest=? WHERE id=?",
                       (salt, access.password_digest(password, salt), identifier))
        elif action != "logout":
            raise Problem("Ação de conta inválida.")
        db.execute("DELETE FROM account_sessions WHERE account_id=?", (identifier,))
    elif method == "PUT":
        permissions = data.get("permissions")
        if not isinstance(permissions, list) or any(p not in access.SECTORS for p in permissions):
            raise Problem("Permissões inválidas.")
        identifier = integer(data, "id", "O usuário", 1)
        if not db.execute("UPDATE accounts SET permissions=? WHERE id=? AND admin=0",
                          (" ".join(permissions), identifier)).rowcount:
            raise Problem("Usuário básico não encontrado.", 404)
    elif method != "GET":
        raise Problem("Método inválido.", 405)
    return rows(db, "SELECT id,username,permissions,id IN (SELECT account_id FROM disabled_accounts) AS disabled FROM accounts WHERE admin=0 ORDER BY username")


def dispatch(db, method, path, query, data):
    if method == "GET":
        if path == "/api/config":
            cfg_safe = emissao.read_settings(emissao.settings_path(), allow_missing=True)
            raw_profiles = cfg_safe.get("perfis_tributarios")
            profiles = [
                {"id": p["id"], "nome": p["nome"], "tipo": p.get("tipo", "mercadoria"),
                 "icms_code": p.get("icms_code", "")}
                for p in (raw_profiles if isinstance(raw_profiles, list) else [])
                if isinstance(p, dict) and p.get("id") and p.get("nome")
            ]
            issuer_uf = str((cfg_safe.get("emitente") or {}).get("uf") or "MG").strip().upper()
            return {"today": now().date().isoformat(), "stages": STAGES, "payments": PAYMENTS,
                    "store": {"name": NOME_LOJA, "suffix": COMPLEMENTO_LOJA},
                    "quote_card_limit": MAX_CARD_INSTALLMENTS,
                    "tax_profiles": profiles,
                    "issuer_uf": issuer_uf if issuer_uf in cep_ibge.UF_CODES else "MG",
                    "commission_rates": [{"rate": rate, "label": label} for rate, label in comissoes.RATE_LABELS.items()]}
        if path == "/api/ibge/resolver":
            uf = query.get("uf", [""])[0]
            municipio = query.get("municipio", [""])[0]
            if len(uf) > cep_ibge.MAX_UF_LEN or len(municipio) > cep_ibge.MAX_MUNICIPIO_LEN:
                raise Problem("Informe uma UF (2 letras) e um município válidos.")
            achado = cep_ibge.resolver_municipio_ibge(uf, municipio)
            if not achado:
                raise Problem("Município não localizado no catálogo local do IBGE.", 404)
            return achado
        if path == "/api/fiscal/produtos-pendentes":
            cfg_local = emissao.read_settings(emissao.settings_path(), allow_missing=True)
            return produtos_fiscais_pendentes(db, cfg_local)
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
        if path == "/api/customers":
            return rows(db, """SELECT id,name,phone,customer_doc,address,
                                      cep,street,number,extra,district,city,uf,ibge,revision
                               FROM customers ORDER BY name COLLATE NOCASE,id""")
        if path == "/api/products":
            items = rows(db, CATALOG_PRODUCTS + " ORDER BY nome COLLATE NOCASE, p.id")
            for item in items:
                item["fiscal_codes"] = json.loads(item["fiscal_codes"])
            return items
        if path == "/api/sales":
            sales = rows(
                db, f"""SELECT v.id, v.sold_at, v.payment, v.total_cents, attribution.seller,
                               c.cancelled_at,
                               COALESCE(NULLIF(TRIM(v.customer_name), ''), 'Não identificado') AS customer_name
                        FROM sales v LEFT JOIN ({comissoes.SALES_ATTRIBUTION}) attribution
                            ON attribution.sale_id = v.id
                        LEFT JOIN sale_cancellations c ON c.sale_id=v.id ORDER BY v.id DESC""",
            )
            lines = rows(db, "SELECT sale_id, name, quantity FROM sale_lines ORDER BY sale_id DESC, name")
            items_by_sale = {}
            for line in lines:
                items_by_sale.setdefault(line["sale_id"], []).append(
                    {"name": line["name"], "quantity": line["quantity"]},
                )
            for sale_row in sales:
                sale_row["items"] = items_by_sale.get(sale_row["id"], [])
                sale_row["cliente_nome"] = sale_row["customer_name"]
            return sales
        if path == "/api/fiscal/transacoes":
            month = query.get("month", [""])[0]
            if month:
                finance_date(month, "o mês do histórico fiscal", month=True)
            model = choice({"model": query.get("model", [""])[0]}, "model", "o tipo de nota", ("", "65", "NFSe"))
            search = query.get("q", [""])[0].strip()[:150]
            page = query.get("page", ["1"])[0]
            if not re.fullmatch(r"[1-9][0-9]{0,5}", page):
                raise Problem("Informe uma página válida para o histórico fiscal.")
            return historico_fiscal.transactions(db, month, model, search, int(page))
        if path == "/api/entradas":
            search = query.get("q", [""])[0].strip()[:150].casefold()
            return entradas.list_entries(db, supplier_destination(), search)
        if path == "/api/entradas/recebimentos/pendente":
            request_key = string({"request_key": query.get("request_key", [""])[0]},
                                 "request_key", "a chave da entrada", 80, required=True)
            receipt = db.execute("SELECT id FROM stock_receipts WHERE request_key=?", (request_key,)).fetchone()
            return {"id": receipt["id"] if receipt else None}
        note = re.fullmatch(r"/api/entradas/notas/([1-9][0-9]{0,14})", path)
        if note:
            result = entradas.note_detail(db, supplier_destination(required=True), int(note[1]))
            result["has_xml"] = result.pop("xml") is not None
            result["items"] = json.loads(result["items"]) if result["items"] else []
            return result
        receipt = re.fullmatch(r"/api/entradas/recebimentos/([1-9][0-9]{0,14})", path)
        if receipt:
            identifier = int(receipt[1])
            result = one(db, """SELECT id,access_key,supplier,received_on FROM stock_receipts
                                  WHERE id=? AND (destination IS NULL OR destination=?)""",
                         (identifier, supplier_destination()), "Entrada de estoque não encontrada.")
            result["items"] = rows(db, """SELECT name,quantity,cost_cents FROM stock_receipt_items
                                            WHERE receipt_id=? ORDER BY line""", (identifier,))
            return result
        if path == "/api/sales-quotes":
            return rows(db, "SELECT id, issued_on, customer, total_cents FROM sales_quotes ORDER BY id DESC")
        if path == "/api/sellers":
            return rows(db, comissoes.BALANCES)
        if path == "/api/billing":
            today = now().date().isoformat()
            month = query.get("month", [today[:7]])[0]
            finance_date(month, "o mês do faturamento", month=True)
            db.execute("BEGIN")
            if faturamento.fixed_costs_due(db, today):
                db.rollback()
                db.execute("BEGIN IMMEDIATE")
                faturamento.generate_fixed_costs(db, today)
            return faturamento.report(db, month)
    if method == "POST":
        actions = {
            "/api/customers": save_customer, "/api/orders": reception, "/api/products": save_product, "/api/sales": register_sale,
            "/api/sellers": save_seller, "/api/commission-payments": register_commission_payment,
            "/api/commission-import": import_commissions,
            "/api/commission-settlements": close_commission_period,
            "/api/commission-reimbursements": register_commission_reimbursement,
            "/api/employees": save_employee, "/api/payables": save_payable,
            "/api/sales-quotes": save_sales_quote,
        }
        if path in actions:
            return actions[path](db, data)
    customer_match = re.fullmatch(r"/api/customers/([1-9][0-9]{0,14})", path)
    if customer_match:
        customer_id = int(customer_match[1])
        if method == "PUT":
            return save_customer(db, data, customer_id)
        if method == "GET":
            customer = customer_record(db, customer_id)
            customer["orders"] = rows(db, """SELECT o.id,o.equipment,o.received_on,o.stage FROM orders o
                JOIN customer_orders c ON c.order_id=o.id WHERE c.customer_id=? ORDER BY o.id DESC""", (customer_id,))
            return customer
    quote_match = re.fullmatch(r"/api/sales-quotes/([1-9][0-9]{0,14})", path)
    if quote_match:
        quote_id = int(quote_match[1])
        if method == "GET":
            return sales_quote(db, quote_id)
        if method == "PUT":
            return save_sales_quote(db, data, quote_id)
    stage_match = re.fullmatch(r"/api/orders/([1-9][0-9]{0,14})/stage", path)
    if method == "PUT" and stage_match:
        return update_order_stage(db, int(stage_match[1]), data)
    charge_match = re.fullmatch(r"/api/orders/([1-9][0-9]{0,14})/charge", path)
    if method == "PUT" and charge_match:
        return save_order_charge(db, int(charge_match[1]), data)
    payable_match = re.fullmatch(r"/api/payables/([1-9][0-9]{0,14})", path)
    if method == "PUT" and payable_match:
        return save_payable(db, data, int(payable_match[1]))
    fixed_cost_match = re.fullmatch(r"/api/fixed-costs/([1-9][0-9]{0,14})", path)
    if method == "PUT" and fixed_cost_match:
        return update_fixed_cost(db, int(fixed_cost_match[1]), data)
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


def fiscal_configuration(database, local, upload=None, *, can_edit=False):
    result = {"environment": None, "issuer": {}, "local": local, "can_upload": False, "can_edit": can_edit}
    try:
        cfg = emissao.settings()
        result["environment"] = cfg["ambiente"]
        issuer = cfg.get("emitente")
        if isinstance(issuer, dict):
            result["issuer"] = {field: issuer[field] for field in ("cnpj", "razao_social")
                                if isinstance(issuer.get(field), str)}
        cnpj = emissao.issuer_cnpj(cfg)
    except fiscal.FiscalError as error:
        if upload is not None:
            raise
        return {**result, "certificate": {"state": "indisponivel", "message": str(error)}}

    result["can_upload"] = local
    if upload is not None:
        credential = certificado_fiscal.uploaded_credential(upload)
        info = certificado_fiscal.inspect(credential, cnpj)
        certificado_fiscal.ensure_valid(info)
        certificado_fiscal.save(database, credential)
    else:
        try:
            credential = certificado_fiscal.load(database, cfg)
            info = certificado_fiscal.inspect(credential, cnpj)
        except fiscal.FiscalError as error:
            info = {"state": "indisponivel", "message": str(error)}
    return {**result, "certificate": info}


@contextmanager
def fiscal_lock(database):
    # O lock vale entre processos que compartilham o banco e é liberado também após uma queda.
    with open(str(database) + ".fiscal.lock", "a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            raise Problem("Há outra operação fiscal em andamento. Tente novamente.", 409) from None
        yield


def issue_note(database, origin, identifier, action, data, *, catalog=None):
    model = "65" if origin == "sales" else "NFSe"
    with fiscal_lock(database):
        cfg = emissao.settings()
        env = emissao.ENV[cfg["ambiente"]]
        if data.get("environment") != env:
            raise Problem("O ambiente fiscal mudou. Recarregue a página antes de emitir.", 409)
        with connect(database, write=True) as db:
            record = (sale if origin == "sales" else order)(db, identifier)
            if record.get("cancelled_at"):
                raise Problem("A venda está cancelada. A emissão está desabilitada.", 409)
            existing = db.execute("""SELECT * FROM fiscal_issues WHERE model=? AND environment=? AND origin_id=?""",
                                  (model, env, identifier)).fetchone()
            if existing and existing["state"] == "autorizada":
                return {"state": "autorizada", "message": existing["message"], "documents": record["fiscal_documents"]}
            if model == "65" and db.execute("""SELECT 1 FROM fiscal_issues WHERE model='55' AND origin_id=?
                                               AND environment=? AND state IN ('pendente','autorizada')""",
                                            (identifier, env)).fetchone():
                raise Problem("Esta venda tem uma NF-e modelo 55 registrada. Confira esse envio antes de emitir NFC-e.", 409)
            if any(d["environment"] == env and (d["model"] == model or (model == "65" and d["model"] == "55"))
                   for d in record["fiscal_documents"]):
                raise Problem("Já existe uma nota deste tipo vinculada ao registro neste ambiente.", 409)
            if action == "consultar" and not existing:
                raise Problem("Ainda não há envio registrado para este ambiente.")
            if existing and action == "emitir" and existing["state"] == "pendente":
                action = "consultar"
            try:
                issuer = emissao.issuer_cnpj(cfg)
                if existing and issuer != existing["issuer"]:
                    raise Problem("O CNPJ configurado é diferente do CNPJ do envio original.")
                credential = certificado_fiscal.load(database, cfg)
                certificado_fiscal.ensure_valid(certificado_fiscal.inspect(credential, issuer))
                if not existing or (action == "emitir" and existing["state"] == "rejeitada"):
                    section = cfg.get("nfce" if model == "65" else "nfse", {})
                    series = existing["series"] if existing else int(emissao.required(section, "serie"))
                    first = int(emissao.required(section, "primeiro_numero"))
                    max_series, max_number = emissao.NUMBER_LIMITS[model]
                    if not 1 <= series <= max_series or not 1 <= first <= max_number:
                        raise Problem("Confira a série e o primeiro número na configuração fiscal.")
                    last = db.execute("SELECT MAX(number) FROM fiscal_issues WHERE model=? AND environment=? AND issuer=? AND series=?",
                                      (model, env, issuer, series)).fetchone()[0] or 0
                    number = existing["number"] if existing else max(first, last + 1)
                    if number > max_number:
                        raise Problem("A numeração desta série foi esgotada.")
                    if origin == "sales" and catalog is not None:
                        attach_catalog(db, catalog)
                        profile_skus = dict(db.execute("""
                            SELECT l.product_id, COALESCE(NULLIF(c.loja_sku, ''), '#' || c.id)
                            FROM sale_lines l JOIN products p ON p.id=l.product_id
                            JOIN catalog.produtos c ON c.id=p.bot_product_id WHERE l.sale_id=?
                        """, (identifier,)))
                        for line in record["lines"]:
                            line["fiscal_profile_sku"] = profile_skus.get(line["product_id"], line["sku"])
                    builder = emissao.goods_xml if model == "65" else emissao.service_xml
                    signed = builder(cfg, credential, record, data, series, number, now())
                    db.execute("""INSERT INTO fiscal_issues(model,environment,issuer,series,number,origin_id,signed,state,message)
                                  VALUES(?,?,?,?,?,?,?,'pendente','Envio iniciado. Consulte o resultado.')
                                  ON CONFLICT(model,environment,origin_id) DO UPDATE SET signed=excluded.signed,
                                  state=excluded.state,message=excluded.message""", (model,env,issuer,series,number,identifier,signed))
                else:
                    signed = existing["signed"]
                    if action == "emitir":
                        # Reenvio após consulta negativa: mesmos bytes, chave, série e número.
                        db.execute("UPDATE fiscal_issues SET state='pendente' WHERE id=?", (existing["id"],))
            except ImportError:
                raise Problem("Instale as dependências de requirements.txt no Python que executa a loja.", 503) from None
            except (ValueError, KeyError, OSError, TypeError) as error:
                if isinstance(error, fiscal.FiscalError):
                    raise
                if isinstance(error, KeyError):
                    raise Problem(f"Preencha o campo fiscal {error.args[0]}.") from None
                raise Problem("Confira o certificado A1, a senha e os valores da configuração fiscal.") from None
            except Exception as error:
                if error.__class__.__module__.startswith(("erpbrasil.", "cryptography.", "signxml.")):
                    raise Problem("Não foi possível assinar. Confira o certificado A1 e a senha no servidor.") from None
                raise
        # A identidade e os bytes assinados já estão gravados. Nenhum lock de escrita do SQLite durante a rede.
        try:
            state, message, xml = emissao.send(cfg, credential, model, signed, action == "consultar")
            if xml is not None:
                parsed = fiscal.parse_document(xml)
                if parsed["model"] != model or parsed["environment"] != env:
                    raise fiscal.FiscalError("O ambiente ou o modelo do XML recebido diverge da solicitação.")
        except Exception as error:
            state, xml = "pendente", None
            message = str(error) if isinstance(error, fiscal.FiscalError) else "Sem confirmação da autoridade fiscal. Confira a conexão e o certificado e consulte o envio."
        with connect(database, write=True) as db:
            docs = (fiscal.attach_document(db, origin, identifier, xml) if xml is not None
                    else fiscal.documents(db, origin, identifier))
            document_id = next((doc["id"] for doc in docs if xml is not None and doc["key"] == parsed["key"]
                                and doc["environment"] == env), None)
            db.execute("UPDATE fiscal_issues SET state=?, message=?, document_id=? WHERE model=? AND environment=? AND origin_id=?",
                       (state, message[:2000], document_id, model, env, identifier))
            if document_id:
                docs = fiscal.documents(db, origin, identifier)
            return {"state": state, "message": message[:2000], "documents": docs}


def native_nfe55(db, cfg, issuer, credential, sale_id, environment, form, catalog):
    config = cfg.get("nfe")
    if not isinstance(config, dict):
        raise Problem("Configure a série e o primeiro número da NF-e 55 em Fiscal → Configurar emissão.")
    series, first = config.get("serie"), config.get("primeiro_numero")
    if type(series) is not int or type(first) is not int or not 1 <= series <= 999 or not 1 <= first <= 999999999:
        raise Problem("Confira a série e o primeiro número da NF-e 55 em Fiscal → Configurar emissão.")
    last_issue = db.execute("""SELECT MAX(number) FROM fiscal_issues
                              WHERE model='55' AND environment=? AND issuer=? AND series=?""",
                            (environment, issuer, series)).fetchone()[0] or 0
    last_document = db.execute("""SELECT MAX(CAST(substr(key,26,9) AS INTEGER)) FROM fiscal_documents
                                  WHERE model='55' AND environment=? AND substr(key,7,14)=?
                                  AND substr(key,23,3)=?""", (environment, issuer, f"{series:03}")).fetchone()[0] or 0
    number = max(first, last_issue + 1, last_document + 1)
    if number > 999999999:
        raise Problem("A numeração desta série da NF-e 55 foi esgotada.")
    record = sale(db, sale_id)
    if catalog is not None:
        attach_catalog(db, catalog)
        skus = dict(db.execute("""SELECT l.product_id,COALESCE(NULLIF(c.loja_sku,''),'#' || c.id)
                                 FROM sale_lines l JOIN products p ON p.id=l.product_id
                                 JOIN catalog.produtos c ON c.id=p.bot_product_id WHERE l.sale_id=?""", (sale_id,)))
        for line in record["lines"]:
            line["fiscal_profile_sku"] = skus.get(line["product_id"], line["sku"])
    try:
        return emissao.goods_xml(cfg, credential, record, form, series, number, now(), model="55")
    except ValueError as error:
        if isinstance(error, fiscal.FiscalError):
            raise
        raise Problem("Não foi possível montar ou assinar a NF-e. Confira os dados fiscais e o certificado A1.") from None


def issue_nfe55(database, sale_id, environment, *, signed=None, form=None, catalog=None, actor="CLI local"):
    """Envia um XML 55 preparado pelo emissor ou consulta o snapshot de um envio anterior."""
    action = "Emitir NF-e 55"
    target = f"venda:{sale_id}/ambiente:{environment}"
    with fiscal_lock(database):
        cfg = emissao.settings()
        if environment != emissao.ENV[cfg["ambiente"]]:
            raise Problem("O ambiente informado difere da configuração de emissão.", 409)
        issuer = emissao.issuer_cnpj(cfg)
        consult = signed is None and form is None
        with connect(database, write=True) as db:
            record = one(db, """SELECT s.id,s.total_cents,c.cancelled_at FROM sales s LEFT JOIN sale_cancellations c
                                ON c.sale_id=s.id WHERE s.id=?""", (sale_id,), "Venda não encontrada.")
            existing = db.execute("""SELECT i.*, d.xml AS authorized_xml FROM fiscal_issues i
                                     LEFT JOIN fiscal_documents d ON d.id=i.document_id
                                     WHERE i.model='55' AND i.environment=? AND i.origin_id=?""",
                                  (environment, sale_id)).fetchone()
            if existing and issuer != existing["issuer"]:
                raise Problem("O CNPJ configurado difere do CNPJ do envio original.", 409)
            if existing and existing["state"] == "autorizada":
                authorized = existing["authorized_xml"]
                document_id = existing["document_id"]
                if authorized is None:
                    raise Problem("O registro autorizado está sem XML vinculado. Confira o histórico fiscal.", 409)
                message = existing["message"]
            else:
                authorized = None
                if consult and not existing:
                    raise Problem("Ainda não há envio de NF-e 55 para esta venda neste ambiente.", 404)
                if not consult and existing and existing["state"] == "rejeitada":
                    raise Problem("O XML assinado rejeitado está preservado. Corrija a nota no emissor fiscal e vincule o XML após a autorização.", 409)
                if not consult and (existing or record["cancelled_at"]):
                    raise Problem("A venda está cancelada ou já tem envio de NF-e 55. Consulte o protocolo do envio existente.", 409)
                if consult:
                    signed = existing["signed"]
                if form is not None and db.execute("""
                    SELECT 1 FROM fiscal_documents WHERE environment=? AND sale_id=?
                    UNION ALL
                    SELECT 1 FROM fiscal_issues WHERE model='65' AND environment=? AND origin_id=?
                        AND state IN ('pendente','autorizada')
                    """, (environment, sale_id, environment, sale_id)).fetchone():
                    raise Problem("Esta venda já tem nota vinculada ou envio de NFC-e neste ambiente.", 409)
                credential = certificado_fiscal.load(database, cfg)
                certificado_fiscal.ensure_valid(certificado_fiscal.inspect(credential, issuer))
                if form is not None:
                    signed = native_nfe55(db, cfg, issuer, credential, sale_id, environment, form, catalog)
                key, series, number = emissao.signed_nfe55(
                    signed, issuer, environment, sale_total=None if consult else record["total_cents"])
                if not consult and db.execute("""
                    SELECT 1 FROM fiscal_documents WHERE environment=? AND (sale_id=? OR key=?)
                    UNION ALL
                    SELECT 1 FROM fiscal_issues WHERE environment=? AND model IN ('55','65') AND
                        ((origin_id=? AND state IN ('pendente','autorizada'))
                         OR (model='55' AND issuer=? AND series=? AND number=?))
                    """, (environment, sale_id, key, environment, sale_id, issuer, series, number)).fetchone():
                    raise Problem("Já existe nota, envio ou numeração fiscal vinculada neste ambiente.", 409)
                if not consult:
                    db.execute("""INSERT INTO fiscal_issues(model,environment,issuer,series,number,origin_id,signed,state,message)
                                  VALUES ('55',?,?,?,?,?,?,'pendente','Envio iniciado. Consulte o protocolo.')""",
                               (environment, issuer, series, number, sale_id, signed))
                    db.execute("INSERT INTO security_audit(actor,action,target,result) VALUES (?,?,?,?)",
                               (actor, action, target, "iniciada"))

        if authorized is None:
            import requests

            try:
                state, message, authorized = emissao.send(cfg, credential, "55", signed, consult)
                if authorized is not None:
                    note = fiscal.parse_document(authorized)
                    if (note["model"], note["environment"], note["key"]) != ("55", environment, key):
                        raise fiscal.FiscalError("A NF-e autorizada diverge do XML enviado.")
            except (fiscal.FiscalError, OSError, ValueError, requests.RequestException):
                state, authorized = "pendente", None
                message = "Sem confirmação da NF-e pela SEFAZ. Confira a conexão e o certificado A1 e consulte o protocolo."
            with connect(database, write=True) as db:
                document_id = None
                if authorized is not None:
                    docs = fiscal.attach_document(db, "sales", sale_id, authorized)
                    document_id = next(doc["id"] for doc in docs if doc["key"] == key and doc["environment"] == environment)
                if state in ("autorizada", "rejeitada"):
                    db.execute("""UPDATE security_audit SET result=?
                                  WHERE action=? AND target=? AND result='iniciada'""",
                               (state, action, target))
                if existing and existing["state"] == "rejeitada" and state not in ("autorizada", "rejeitada"):
                    state, message = "rejeitada", existing["message"]
                recorded_state = "pendente" if state == "ausente" else state
                db.execute("""UPDATE fiscal_issues SET state=?, message=?, document_id=?
                              WHERE model='55' AND origin_id=? AND environment=?""",
                           (recorded_state, message, document_id, sale_id, environment))
            if authorized is None:
                return {"state": state, "message": message}
    # A transação já preservou a autorização e o XML antes de escrever os arquivos.
    try:
        files = danfe_nfe.export_authorized(authorized, Path(database).parent / "nfe")
    except fiscal.FiscalError as error:
        files = {"xml_path": None, "pdf_path": None, "pdf_error": str(error)}
    return {"state": "autorizada", "message": message, "document_id": document_id, **files}


def fiscal_status(db, model, identifier):
    try:
        cfg = emissao.settings()
        env = emissao.ENV[cfg["ambiente"]]
    except fiscal.FiscalError as error:
        return {"message": str(error), "state": "configurar"}
    row = db.execute("SELECT state,message FROM fiscal_issues WHERE model=? AND origin_id=? AND environment=?",
                     (model, identifier, env)).fetchone()
    if row is None and model != "55" and not emissao.model_configured(cfg, model):
        return {"environment": env, "state": "configurar",
                "message": "Cadastre a série e o primeiro número deste tipo de nota em Fiscal → Configurar emissão."}
    return {"environment": env, **(dict(row) if row else {"state": "nova", "message": ""})}


def sale_nfe55_status(db, sale):
    status = fiscal_status(db, "55", sale["id"])
    if sale["cancelled_at"] and status["state"] == "nova":
        return {**status, "state": "cancelada", "message": "Venda cancelada."}
    environment = status.get("environment")
    if status["state"] in ("nova", "rejeitada"):
        for doc in sale["fiscal_documents"]:
            if doc["environment"] == environment:
                model = "NF-e" if doc["model"] == "55" else "NFC-e"
                return {**status, "state": "vinculada", "message": f"Esta venda já tem uma {model} neste ambiente."}
        existing = db.execute("""SELECT 1 FROM fiscal_issues WHERE origin_id=? AND model='65'
                                 AND environment=? AND state IN ('pendente','autorizada')""",
                              (sale["id"], environment)).fetchone()
        if existing:
            return {**status, "state": "bloqueada", "message": "Confira o envio da NFC-e antes de emitir uma NF-e."}
    return status


def supplier_destination(*, required=False):
    try:
        return emissao.issuer_cnpj(emissao.settings())
    except fiscal.FiscalError:
        if required:
            raise
        return None


def sync_supplier_notes(database, access_key=None):
    if access_key is not None:
        access_key = entradas.normalize_query_key(access_key)
    with fiscal_lock(database):
        cfg = emissao.settings()
        destination = emissao.issuer_cnpj(cfg)
        environment = entradas.distribution_environment(cfg)
        with connect(database) as db:
            if access_key and access_key[6:20] == destination:
                return local_issued_nfe(db, access_key, environment)
        if environment != "1":
            raise Problem("Configure a distribuição DF-e em produção para consultar NF-e reais de compra.", 409)
        entradas.author_uf(cfg)
        checked_at = int(now().timestamp())
        try:
            with connect(database) as db:
                supplier_cursor(db, destination, checked_at)
            credential = certificado_fiscal.load(database, cfg)
            certificado_fiscal.ensure_valid(certificado_fiscal.inspect(credential, destination))
        except fiscal.FiscalError as error:
            with connect(database, write=True) as db:
                save_supplier_query_result(db, destination, str(error), failed=True)
            raise
        with connect(database, write=True) as db:
            checked_at = int(now().timestamp())
            cursor = supplier_cursor(db, destination, checked_at)
            if access_key:
                reserve_supplier_key_query(db, destination, checked_at)
            # Preserve o bloqueio se o processo cair após enviar a consulta.
            db.execute("""INSERT INTO supplier_sync(destination,last_nsu,retry_at) VALUES (?,?,?)
                          ON CONFLICT(destination) DO UPDATE SET retry_at=excluded.retry_at""",
                       (destination, cursor, checked_at + entradas.WAIT_SECONDS + 1))
        try:
            result = entradas.request_batch(cfg, credential, destination, cursor, access_key=access_key)
        except fiscal.FiscalError as error:
            with connect(database, write=True) as db:
                retry_at = int(now().timestamp()) + entradas.WAIT_SECONDS + 1
                db.execute("UPDATE supplier_sync SET retry_at=max(retry_at,?) WHERE destination=?", (retry_at, destination))
                save_supplier_query_result(db, destination, str(error), failed=True)
            raise

        message = supplier_query_message(result, access_key)
        if result.status == "656" and result.cursor > cursor:
            message += (" O cursor foi sincronizado com o último NSU da SEFAZ. Para recuperar documentos de lotes "
                        "anteriores que não apareceram na loja, consulte pela chave ou importe o XML do fornecedor.")
        if not result.unreadable:
            cursor = result.cursor
        retry_at = int(now().timestamp()) + entradas.WAIT_SECONDS + 1 if result.wait or result.unreadable else 0
        failed = bool(result.unreadable or result.status not in ("137", "138") or
                      (access_key and not (result.notes or result.other_xml)))
        found_note = None
        with connect(database, write=True) as db:
            for note in result.notes:
                identifier = entradas.save_note(db, note, from_sefaz=True)
                if access_key:
                    found_note = identifier
            for key, state in result.blocks.items():
                entradas.block_note(db, destination, key, state)
            db.execute("UPDATE supplier_sync SET last_nsu=?,retry_at=? WHERE destination=?", (cursor, retry_at, destination))
            save_supplier_query_result(db, destination, message, failed=failed)
        response = {"message": message, "failed": failed, "note_id": found_note,
                    "cstat": result.status, "ult_nsu": cursor, "max_nsu": result.maximum}
        if result.other_xml:
            response["download_xml"] = result.other_xml.decode("utf-8")
            response["access_key"] = access_key
        return response


def supplier_cursor(db, destination, checked_at):
    state = db.execute("SELECT last_nsu,retry_at FROM supplier_sync WHERE destination=?", (destination,)).fetchone()
    if state and state["retry_at"] > checked_at:
        resume = datetime.fromtimestamp(state["retry_at"], TZ).strftime("%d/%m às %H:%M")
        raise Problem(f"A próxima consulta à SEFAZ estará disponível em {resume}.", 429)
    return state["last_nsu"] if state else 0


def local_issued_nfe(db, access_key, environment):
    document = db.execute("""SELECT id,sale_id,order_id FROM fiscal_documents
                             WHERE key=? AND environment=? AND model='55'""",
                          (access_key, environment)).fetchone()
    if document is None:
        other = db.execute("SELECT 1 FROM fiscal_documents WHERE key=? AND model='55'", (access_key,)).fetchone()
        if other:
            raise Problem("A NF-e de saída está salva em outro ambiente fiscal.", 409)
        raise Problem("A NF-e de saída ainda não está no histórico fiscal local. Vincule o XML ao registro.", 404)
    origin, identifier = ("sales", document["sale_id"]) if document["sale_id"] else ("orders", document["order_id"])
    return {"message": "NF-e de saída encontrada no histórico fiscal local.", "failed": False, "note_id": None,
            "download_url": f"/api/{origin}/{identifier}/fiscal/{document['id']}"}


SCIENCE_PATH = "/api/entradas/ciencia"


def acknowledge_supplier_note(database, identifier, username):
    action = "POST " + SCIENCE_PATH
    with fiscal_lock(database):
        cfg = emissao.settings()
        if entradas.distribution_environment(cfg) != "1":
            raise Problem("Configure o DF-e em produção para registrar Ciência da Operação.", 409)
        destination = emissao.issuer_cnpj(cfg)
        with connect(database) as db:
            note = entradas.note_detail(db, destination, identifier)
            if note["fiscal_state"] != "resumo" or note["xml"] is not None:
                raise Problem("A Ciência da Operação está disponível apenas para uma NF-e recebida como resumo.", 409)
            previous = db.execute("""SELECT result FROM security_audit WHERE action=? AND target=?
                                     AND (result='iniciada' OR result LIKE 'registrada %') ORDER BY id DESC LIMIT 1""",
                                  (action, str(identifier))).fetchone()
        if previous:
            if previous["result"] == "iniciada":
                raise Problem("Há um envio de Ciência da Operação sem confirmação local. Confira no Portal da NF-e antes de qualquer reenvio.", 409)
            return {"message": "A Ciência da Operação já foi registrada. Consulte o XML quando o horário permitir.", "failed": False}
        key = entradas.normalize_query_key(note["access_key"])
        credential = certificado_fiscal.load(database, cfg)
        certificado_fiscal.ensure_valid(certificado_fiscal.inspect(credential, destination))
        event = entradas.signed_science_event(credential, destination, key, now())
        with connect(database, write=True) as db:
            audit_id = db.execute("INSERT INTO security_audit(actor,action,target,result) VALUES (?,?,?,'iniciada')",
                                  (username, action, str(identifier))).lastrowid
        try:
            code = entradas.send_science_event(cfg, credential, event, key)
        except fiscal.FiscalError as error:
            raise Problem(f"{error} O resultado permanece pendente. Confira o evento no Portal da NF-e.", error.status) from None
        if code in ("108", "109", "999"):
            raise Problem(f"SEFAZ {code}. O resultado permanece pendente. Confira o evento no Portal da NF-e.", 502)
        accepted = code in ("135", "136", "573")
        with connect(database, write=True) as db:
            outcome = "registrada" if accepted else "rejeitada"
            db.execute("UPDATE security_audit SET result=? WHERE id=?", (f"{outcome} {code}", audit_id))
            if accepted:
                retry_at = int(now().timestamp()) + entradas.WAIT_SECONDS + 1
                db.execute("""INSERT INTO supplier_sync(destination,retry_at) VALUES (?,?)
                              ON CONFLICT(destination) DO UPDATE SET retry_at=max(supplier_sync.retry_at,excluded.retry_at)""",
                           (destination, retry_at))
        messages = {
            "135": "Ciência da Operação registrada. Aguarde uma hora para consultar o XML novamente.",
            "136": "Ciência registrada sem vínculo com a NF-e. Aguarde uma hora e consulte o XML ou confira o evento no Portal da NF-e.",
            "573": "A SEFAZ já registrou este evento. Aguarde uma hora para consultar o XML.",
            "596": "Ciência da Operação apresentada após o prazo.",
            "650": "A NF-e está cancelada ou denegada.",
            "655": "Já existe manifestação final do destinatário para esta NF-e.",
        }
        return {"message": f"SEFAZ {code}. " + messages.get(code, "Ciência da Operação rejeitada."), "failed": not accepted}


def reserve_supplier_key_query(db, destination, checked_at):
    db.execute("DELETE FROM supplier_key_queries WHERE destination=? AND queried_at<=?",
               (destination, checked_at - entradas.WAIT_SECONDS))
    count, first = db.execute("SELECT COUNT(*),MIN(queried_at) FROM supplier_key_queries WHERE destination=?",
                              (destination,)).fetchone()
    if count >= entradas.KEY_QUERIES_PER_HOUR:
        resume = datetime.fromtimestamp(first + entradas.WAIT_SECONDS, TZ).strftime("%d/%m às %H:%M")
        raise Problem(f"Limite de consultas por chave atingido. Tente novamente em {resume}.", 429)
    db.execute("INSERT INTO supplier_key_queries(destination,queried_at) VALUES (?,?)", (destination, checked_at))


def save_supplier_query_result(db, destination, message, *, failed):
    db.execute("""INSERT INTO supplier_query_result(destination,checked_at,message,failed) VALUES (?,?,?,?)
                  ON CONFLICT(destination) DO UPDATE SET checked_at=excluded.checked_at,
                      message=excluded.message,failed=excluded.failed""",
               (destination, int(now().timestamp()), message, failed))


def supplier_query_message(result, access_key):
    prefix = f"SEFAZ {result.status}. "
    if result.status not in ("137", "138"):
        return prefix + result.message
    wait = " Aguarde uma hora antes da próxima consulta." if result.wait else ""
    if result.status == "137":
        message = "Nenhum documento localizado."
        if access_key:
            message += " Confira a chave, o ambiente, a autorização para o CNPJ e a janela de 90 dias."
        return prefix + message + wait
    if result.unreadable:
        return (prefix + f"{result.unreadable} documento(s) não puderam ser lidos. "
                "O cursor foi preservado. Aguarde uma hora antes da próxima consulta.")
    if result.other_xml:
        return prefix + "XML disponível para o CNPJ autorizado." + wait
    full = sum(note["xml"] is not None for note in result.notes)
    if access_key:
        if not result.notes:
            return prefix + (result.message or "Nenhum XML ou resumo para a chave solicitada.") + wait
        if not full:
            return prefix + ("A NF-e apareceu como resumo. Importe o XML completo ou registre explicitamente "
                             "a Ciência da Operação antes de consultar o XML novamente.") + wait
    summaries = len(result.notes) - full
    others = result.documents - len(result.notes)
    message = prefix + f"NF-e completas: {full}. Resumos: {summaries}."
    if others:
        message += f" Eventos ou documentos fora das compras: {others}."
    if not access_key and result.maximum is not None:
        message += f" ultNSU {result.cursor} de maxNSU {result.maximum}."
    if not result.wait and not access_key:
        message += " Ainda há lotes disponíveis para a próxima consulta."
    return message + wait


def register_stock_receipt(db, data, username):
    request_key = string(data, "request_key", "a chave da entrada", 80, required=True)
    existing = db.execute("SELECT id FROM stock_receipts WHERE request_key=?", (request_key,)).fetchone()
    if existing:
        return {"id": existing["id"], "already_received": True}
    note_id = data.get("note_id")
    destination = supplier_destination(required=note_id is not None)
    note = None
    if note_id is not None:
        note = entradas.note_detail(db, destination, integer(data, "note_id", "A NF-e", 1, 2**53 - 1))
        if note["fiscal_state"] != "disponivel" or note["xml"] is None:
            raise Problem("A entrada exige uma NF-e autorizada com XML completo.", 409)
        if not note["verified"]:
            raise Problem("Consulte a chave para confirmar o XML completo na SEFAZ antes da entrada.", 409)
        key, supplier = note["access_key"], note["supplier"]
    else:
        key = string(data, "access_key", "A chave da NF-e", 44).upper() or None
        if key and not entradas.key_model_55(key):
            raise Problem("Informe a chave de acesso de uma NF-e modelo 55.")
        supplier = string(data, "supplier", "o fornecedor", 120, required=True)
    if key:
        if db.execute("SELECT 1 FROM stock_receipts WHERE access_key=?", (key,)).fetchone():
            raise Problem("Esta NF-e já foi lançada no estoque.", 409)
        if db.execute("SELECT 1 FROM supplier_note_blocks WHERE destination=? AND access_key=?", (destination, key)).fetchone():
            raise Problem("Esta NF-e consta como cancelada ou denegada.", 409)
    received_on = finance_date(data.get("received_on"), "a data da entrada")
    if received_on > now().date().isoformat():
        raise Problem("A data da entrada não pode estar no futuro.")
    lines = data.get("lines")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 990 or not all(isinstance(line, dict) for line in lines):
        raise Problem("Selecione pelo menos um produto para a entrada.")
    source = {item["line"]: item for item in json.loads(note["items"])} if note else {}
    receipt_id = db.execute("""INSERT INTO stock_receipts(request_key,access_key,destination,supplier,received_on,created_at)
                              VALUES (?,?,?,?,?,?)""", (request_key, key, destination, supplier, received_on,
                                                        now().isoformat(timespec="seconds"))).lastrowid
    seen = set()
    for index, data_line in enumerate(lines, 1):
        quantity = integer(data_line, "quantity", "A quantidade de unidades", 1, 999_999)
        cost = data_line.get("cost_cents")
        if cost is not None:
            cost = integer(data_line, "cost_cents", "O custo por unidade em centavos", 0)
        number = integer(data_line, "line", "O número do item da NF-e", 1, 990) if note else index
        if note and (number not in source or number in seen):
            raise Problem("Os itens da entrada precisam pertencer à NF-e, sem repetir a mesma linha.")
        seen.add(number)
        src = source.get(number)
        if data_line.get("product_id") is None:
            item = create_receipt_product(db, data_line, src, quantity, cost)
        else:
            item = product(db, integer(data_line, "product_id", "O código interno do produto", 1, 2**53 - 1))
            if item["stock"] + quantity > 999_999_999:
                raise Problem("A quantidade desta entrada excede o limite de estoque do produto.")
            db.execute("UPDATE catalog.produtos SET estoque=estoque+? WHERE id=?", (quantity, item["id"]))
            if data_line.get("update_cost") is True and cost is not None:
                db.execute("UPDATE products SET cost_cents=? WHERE id=?", (cost, local_product_id(db, item)))
            if src:
                aplicar_dados_fiscais_xml(db, item, src, overwrite=bool(data_line.get("update_fiscal") is True))
        db.execute("""INSERT INTO stock_receipt_items(receipt_id,line,product_id,name,quantity,cost_cents)
                      VALUES (?,?,?,?,?,?)""", (receipt_id, number, local_product_id(db, item), item["name"], quantity, cost))
    db.execute("INSERT INTO security_audit(actor,action,target,result) VALUES (?,?,?,?)",
               (username, "POST /api/entradas/receber", str(receipt_id), "concluída"))
    return {"id": receipt_id}


def aplicar_dados_fiscais_xml(db, item, source, *, overwrite=False):
    """Preenche origem, gtin, unidade_comercial, ncm e cest do produto a partir da NF-e de compra.
    Nunca copia CFOP, CSOSN, CST, PIS ou COFINS da entrada para a saída."""
    local_id = local_product_id(db, item)
    codes = dict(item.get("fiscal_codes") or {})
    updates = {}
    xml_ncm = str(source.get("ncm") or "").strip()
    if re.fullmatch(r"[0-9]{8}", xml_ncm) and (overwrite or not codes.get("ncm")):
        codes["ncm"] = xml_ncm
        db.execute("UPDATE products SET fiscal_codes=? WHERE id=?", (json.dumps(codes), local_id))
        item["fiscal_codes"] = codes
    xml_origem = str(source.get("origem") or "").strip()
    if re.fullmatch(r"[0-8]", xml_origem) and (overwrite or not item.get("origem")):
        updates["origem"] = xml_origem
    xml_gtin = str(source.get("gtin") or "").strip().upper()
    if (xml_gtin == "SEM GTIN" or re.fullmatch(r"(?:[0-9]{8}|[0-9]{12,14})", xml_gtin)) and (overwrite or not item.get("gtin")):
        updates["gtin"] = xml_gtin
    xml_unit = str(source.get("unidade_comercial") or source.get("unit") or "").strip().upper()[:6]
    if xml_unit and (overwrite or not item.get("unidade_comercial")):
        updates["unidade_comercial"] = xml_unit
    xml_cest = str(source.get("cest") or "").strip()
    if re.fullmatch(r"[0-9]{7}", xml_cest) and (overwrite or not item.get("cest")):
        updates["cest"] = xml_cest
    if updates:
        assignments = ", ".join(f"{col}=?" for col in updates)
        db.execute(f"UPDATE products SET {assignments} WHERE id=?", (*updates.values(), local_id))
        item.update(updates)
    return updates


def create_receipt_product(db, data, source, quantity, cost):
    name = string(data, "name", "o nome do produto", 100, required=True)
    sku = string(data, "sku", "o código interno do produto", 40)
    price = integer(data, "price_cents", "O preço de venda em centavos", 1)
    payload = {"sku": sku, "name": name, "price_cents": price, "stock": quantity, "cost_cents": cost}
    if source:
        ncm = str(source.get("ncm") or "").strip()
        payload["fiscal_codes"] = {"ncm": ncm} if re.fullmatch(r"[0-9]{8}", ncm) else {}
        origem = str(source.get("origem") or "").strip()
        if re.fullmatch(r"[0-8]", origem):
            payload["origem"] = origem
        gtin = str(source.get("gtin") or "").strip().upper()
        if gtin == "SEM GTIN" or re.fullmatch(r"(?:[0-9]{8}|[0-9]{12,14})", gtin):
            payload["gtin"] = gtin
        unit = str(source.get("unidade_comercial") or source.get("unit") or "").strip().upper()[:6]
        if unit:
            payload["unidade_comercial"] = unit
        cest = str(source.get("cest") or "").strip()
        if re.fullmatch(r"[0-9]{7}", cest):
            payload["cest"] = cest
    return save_product(db, payload)


def migrar_produtos_nfce(db, cfg_path=None):
    """Copia de forma segura e idempotente os dados de nfce.produtos (fiscal.json) para a tabela products."""
    path = Path(cfg_path) if cfg_path is not None else emissao.settings_path()
    cfg = emissao.read_settings(path, allow_missing=True)
    legacy = (cfg.get("nfce") or {}).get("produtos")
    if not isinstance(legacy, dict) or not legacy:
        return {"migrados": [], "ja_preenchidos": [], "nao_encontrados": []}
    catalog_rows = rows(db, CATALOG_PRODUCTS)
    by_code = {}
    for row in catalog_rows:
        if row["sku"]:
            by_code[fiscal.normalizar_sku(row["sku"])] = row
        by_code[f"#{row['id']}"] = row
    migrados, ja_preenchidos, nao_encontrados = [], [], []
    for raw_sku, entry in legacy.items():
        if not isinstance(entry, dict):
            continue
        key = fiscal.normalizar_sku(raw_sku)
        item = by_code.get(key)
        if not item:
            nao_encontrados.append(str(raw_sku))
            continue
        updates = {}
        raw_origem = str(entry.get("origem") or "").strip()
        if not item["origem"] and re.fullmatch(r"[0-8]", raw_origem):
            updates["origem"] = raw_origem
        raw_gtin = str(entry.get("gtin") or "").strip().upper()
        if not item["gtin"] and (raw_gtin == "SEM GTIN" or re.fullmatch(r"(?:[0-9]{8}|[0-9]{12,14})", raw_gtin)):
            updates["gtin"] = raw_gtin
        raw_unit = str(entry.get("unidade") or "").strip().upper()[:6]
        if not item["unidade_comercial"] and raw_unit:
            updates["unidade_comercial"] = raw_unit
        raw_cest = re.sub(r"[.\s-]", "", str(entry.get("cest") or "").strip())
        if not item["cest"] and re.fullmatch(r"[0-9]{7}", raw_cest):
            updates["cest"] = raw_cest
        if updates:
            local_id = local_product_id(db, item)
            assignments = ", ".join(f"{col}=?" for col in updates)
            db.execute(f"UPDATE products SET {assignments} WHERE id=?", (*updates.values(), local_id))
            migrados.append({"sku": raw_sku, "product_id": item["id"], "campos": sorted(updates.keys())})
        else:
            ja_preenchidos.append(str(raw_sku))
    return {"migrados": migrados, "ja_preenchidos": ja_preenchidos, "nao_encontrados": nao_encontrados}


def produtos_fiscais_pendentes(db, cfg):
    """Lista produtos ativos que ainda precisam de dados fiscais obrigatórios para emissão."""
    items = rows(db, CATALOG_PRODUCTS + " ORDER BY nome COLLATE NOCASE, p.id")
    legacy = (cfg.get("nfce") or {}).get("produtos") or {}
    pending = []
    for item in items:
        codes = json.loads(item["fiscal_codes"])
        profile = emissao.find_tax_profile(cfg, item["tax_profile"])
        sku_key = item["sku"] or f"#{item['id']}"
        old = legacy.get(sku_key) or {}
        missing = []
        if not codes.get("ncm"):
            missing.append("NCM")
        if not profile and not (codes.get("cfop") and codes.get("icms_code")):
            missing.append("Perfil Tributário")
        origem = item["origem"] or str(old.get("origem") or "").strip()
        gtin = item["gtin"] or str(old.get("gtin") or "").strip()
        unidade = item["unidade_comercial"] or str(old.get("unidade") or "").strip()
        cest = item["cest"] or str(old.get("cest") or "").strip()
        icms = (profile.get("icms_code") if profile else "") or codes.get("icms_code", "")
        if not origem:
            missing.append("Origem (0 a 8)")
        if not gtin:
            missing.append("GTIN / SEM GTIN")
        if not unidade:
            missing.append("Unidade")
        if icms == "500" and not cest:
            missing.append("CEST (exigido para ICMS-ST)")
        if missing:
            pending.append({
                "id": item["id"],
                "sku": item["sku"] or f"#{item['id']}",
                "name": item["name"],
                "stock": item["stock"],
                "missing": missing,
                "safe_defaults_available": not (item["origem"] and item["gtin"] and item["unidade_comercial"]),
            })
    return {"total_produtos": len(items), "pendentes": pending}


def aplicar_padrao_seguro_produtos(db, data, username):
    """Aplica apenas padrões seguros (origem=0, gtin=SEM GTIN, unidade=UN) nos campos vazios.
    Nunca inventa NCM, CEST, CFOP, CSOSN ou CST."""
    if data.get("confirm") is not True:
        raise Problem("Confirme a aplicação dos padrões seguros antes de continuar.")
    ids = data.get("product_ids")
    if ids is not None and (not isinstance(ids, list) or not all(type(x) is int and x > 0 for x in ids)):
        raise Problem("Lista de produtos inválida.")
    items = rows(db, CATALOG_PRODUCTS)
    if ids is not None:
        id_set = set(ids)
        items = [item for item in items if item["id"] in id_set]
    atualizados = 0
    for item in items:
        updates = {}
        if not item["origem"]:
            updates["origem"] = "0"
        if not item["gtin"]:
            updates["gtin"] = "SEM GTIN"
        if not item["unidade_comercial"]:
            updates["unidade_comercial"] = "UN"
        if updates:
            local_id = local_product_id(db, item)
            assignments = ", ".join(f"{col}=?" for col in updates)
            db.execute(f"UPDATE products SET {assignments} WHERE id=?", (*updates.values(), local_id))
            atualizados += 1
    if ids is not None:
        escopo = "ids:" + ",".join(str(x) for x in ids[:20])
        if len(ids) > 20:
            escopo += ",..."
        target = f"{escopo};atualizados:{atualizados}"[:160]
    else:
        target = f"geral;atualizados:{atualizados}"
    db.execute("INSERT INTO security_audit(actor,action,target,result) VALUES (?,?,?,?)",
               (username, "POST /api/fiscal/produtos-padrao-seguro", target, "concluída"))
    return {"atualizados": atualizados}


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
    fields = {"equipment": entry["equipment"], "brand": document.get("brand", ""),
              "model": document.get("model", ""), **data}
    if data.get("send") is not True:
        fields["equipment"] = entry["equipment"]
    context = {
        "equipment": string(fields, "equipment", "O equipamento", 150),
        "brand": string(fields, "brand", "A marca", 100),
        "model": string(fields, "model", "O modelo", 100),
        "brief": string(fields, "brief", "a descrição breve do serviço", 5000, required=True),
        "findings": string(fields, "findings", "O diagnóstico", 5000),
    }
    sanitized = sanitize_context(context)
    if data.get("send") is not True or context != sanitized:
        return {"preview": sanitized}
    model, api_key = gemini
    return generate_draft(model, api_key, {
        "equipamento": sanitized["equipment"],
        "marca": sanitized["brand"],
        "modelo": sanitized["model"],
        "serviço solicitado": sanitized["brief"],
        "sintomas relatados ou constatações fornecidas": sanitized["findings"],
    })


class StoreServer(ThreadingHTTPServer):
    tls = None

    def finish_request(self, request, client_address):
        request.settimeout(30)
        if self.tls:
            with self.tls.wrap_socket(request, server_side=True) as secure:
                super().finish_request(secure, client_address)
        else:
            super().finish_request(request, client_address)


class Handler(BaseHTTPRequestHandler):
    def origin(self):
        scheme = "https" if isinstance(self.connection, ssl.SSLSocket) else "http"
        return f"{scheme}://{self.headers['Host']}"


    def log_request(self, code="-", size="-"):
        self.log_message('"%s %s %s" %s %s', self.command, self.path.partition("?")[0], self.request_version, code, size)

    def respond(self, status, payload, content_type, attachment=None, cookie=None, location=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if cookie:
            self.send_header("Set-Cookie", cookie + ("; Secure" if isinstance(self.connection, ssl.SSLSocket) else ""))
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
        audit_id = None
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
            cookie_header = self.headers.get("Cookie", "")
            with connect(self.server.database) as db:
                user = access.current_user(db, cookie_header)
                setup = local and not db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone()
            if self.command == "GET" and path.path == "/login":
                html = (ROOT / "public/login.html").read_text()
                if setup:
                    html = html.replace("Acesso à loja</h1>", "Criar primeiro administrador</h1>").replace(
                        ">Entrar</button>", ">Criar administrador</button>").replace(
                        '<label>Usuário', '<input type="hidden" name="setup" value="1"><label>Usuário')
                return self.respond(200, html.encode(), "text/html; charset=utf-8")
            if not user and path.path not in ("/login", "/style.css"):
                if self.command == "GET" and not path.path.startswith("/api/"):
                    return self.respond(303, b"", "text/plain", location="/login")
                raise Problem("Entre com seu usuário e senha.", 401)
            if self.command == "POST" and path.path == "/login":
                if self.headers.get("Origin") not in (None, self.origin()):
                    raise Problem("A origem da solicitação não é permitida.", 403)
                if self.headers.get_content_type() != "application/x-www-form-urlencoded":
                    raise Problem("Envie o código pelo formulário de acesso.", 415)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 1 <= length <= 2048:
                        raise ValueError()
                    fields = parse_qs(self.rfile.read(length).decode())
                    username = fields.get("username", [""])[0].strip()
                    password = fields.get("password", [""])[0]
                except ValueError:
                    raise Problem("Dados de acesso inválidos.") from None
                with connect(self.server.database, write=True) as db:
                    if setup and fields.get("setup") == ["1"] and not db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
                        add_account(db, username, password, admin=True)
                    try:
                        cookie = access.login(db, username, password, self.client_address[0])
                    except access.LoginDelay:
                        raise Problem("Aguarde antes de tentar entrar novamente.", 429) from None
                if cookie:
                    return self.respond(303, b"", "text/plain", cookie=cookie, location="/")
                error_html = (ROOT / "public" / "login.html").read_text(encoding="utf-8").replace(
                    '<p class="notice error" role="alert" hidden></p>',
                    '<p class="notice error" role="alert">Usuário ou senha incorretos.</p>',
                )
                return self.respond(401, error_html.encode(), "text/html; charset=utf-8")
            if self.command == "GET" and path.path in assets:
                filename, mime = assets[path.path]
                return self.respond(200, (ROOT / "public" / filename).read_bytes(), f"{mime}; charset=utf-8")
            sector = access.sector(path.path)
            if sector and sector not in user["permissions"]:
                raise Problem("Seu usuário não tem permissão para este setor.", 403)
            if path.path.startswith("/api/accounts") and not user["admin"]:
                raise Problem("Apenas o administrador pode gerenciar acessos.", 403)
            if self.command == "POST" and path.path == "/api/entradas/xml":
                xml = self.read_fiscal_xml()
                destination = supplier_destination(required=True)
                with connect(self.server.database, write=True) as db:
                    identifier = entradas.save_note(db, entradas.read_note(xml, destination))
                return self.respond(200, json.dumps({"id": identifier}).encode(), "application/json")
            incoming_xml = re.fullmatch(r"/api/entradas/notas/([1-9][0-9]{0,14})/xml", path.path)
            if self.command == "GET" and incoming_xml:
                with connect(self.server.database) as db:
                    note = entradas.note_detail(db, supplier_destination(required=True), int(incoming_xml[1]))
                if note["xml"] is None:
                    raise Problem("O XML completo desta NF-e ainda está indisponível.", 404)
                return self.respond(200, note["xml"], "application/xml", note["access_key"] + ".xml")
            nfe55_match = re.fullmatch(r"/api/sales/([1-9][0-9]{0,14})/fiscal/nfe55/(emitir|montar|consultar)", path.path)
            if self.command == "POST" and nfe55_match:
                return self.handle_nfe55(int(nfe55_match[1]), nfe55_match[2], path.query, user["username"])
            danfe = re.fullmatch(r"/api/sales/([1-9][0-9]{0,14})/fiscal/([1-9][0-9]{0,14})/danfe", path.path)
            if self.command == "GET" and danfe:
                with connect(self.server.database) as db:
                    record = one(db, "SELECT key,xml,model FROM fiscal_documents WHERE sale_id=? AND id=? AND model IN ('55','65')",
                                 (int(danfe[1]), int(danfe[2])), "Documento fiscal não encontrado para esta venda.")
                pdf = danfe_nfe.pdf_bytes(record["xml"], record["model"])
                suffix = "-nfe.pdf" if record["model"] == "55" else "-nfce.pdf"
                return self.respond(200, pdf, "application/pdf", record["key"] + suffix)
            fiscal_match = re.fullmatch(r"/api/(sales|orders)/([1-9][0-9]{0,14})/fiscal(?:/([1-9][0-9]{0,14}))?", path.path)
            if fiscal_match:
                return self.handle_fiscal(*fiscal_match.groups())
            document_match = re.fullmatch(r"/(os|orcamentos-venda)/([1-9][0-9]{0,14})(/whatsapp)?", path.path)
            if self.command == "GET" and document_match:
                is_sale = document_match[1] == "orcamentos-venda"
                with connect(self.server.database) as db:
                    entry = (sales_quote if is_sale else order)(db, int(document_match[2]))
                emission = (date.fromisoformat(entry["issued_on"]) if is_sale else now()).strftime("%d/%m/%Y")
                if document_match[3]:
                    url = link_orcamento(entry, emission, venda=is_sale)
                    if not url:
                        raise Problem("Salve o orçamento e informe um telefone válido com DDD.", 400)
                    return self.respond(303, b"", "text/plain", location=url)
                html = (render_sales_quote if is_sale else render_document)(entry, emission)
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
            certificate_route = path.path == "/api/fiscal/certificado"
            setup_route = path.path == "/api/fiscal/configuracao"
            bulk_fiscal_route = path.path in (
                "/api/fiscal/produtos-padrao-seguro",
                "/api/fiscal/migrar-produtos-nfce",
            )
            can_edit_fiscal = bool(local and user and user["admin"])
            if setup_route and not can_edit_fiscal:
                raise Problem("A configuração fiscal está disponível ao administrador no computador da loja.", 403)
            if write:
                origin = self.origin()
                if certificate_route and not local:
                    raise Problem("Troque o certificado no navegador do computador que executa a loja.", 403)
                strict_origin = certificate_route or setup_route or bulk_fiscal_route
                if self.headers.get("Origin") not in ((origin,) if strict_origin else (None, origin)):
                    raise Problem("A origem da solicitação não é permitida.", 403)
                if self.headers.get_content_type() != "application/json":
                    raise Problem("Envie os dados em JSON.", 415)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    limit = certificado_fiscal.MAX_REQUEST_BYTES if certificate_route else 256_000
                    if not 1 <= length <= limit:
                        if certificate_route:
                            raise Problem("Selecione um arquivo de certificado A1 de até 1 MB.", 413)
                        raise Problem("Tamanho da solicitação inválido.", 413)
                    data = json.loads(self.rfile.read(length))
                except (ValueError, RecursionError):
                    raise Problem("JSON inválido.") from None
                if not isinstance(data, dict):
                    raise Problem("Formato de dados inválido.")
            if self.command == "POST" and path.path == "/api/logout":
                with connect(self.server.database, write=True) as db:
                    db.execute("DELETE FROM account_sessions WHERE token=?", (access.token_key(cookie_header),))
                return self.respond(200, b'{"ok":true}', "application/json",
                                    cookie=f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict")
            print_match = re.fullmatch(r"/api/orders/([1-9][0-9]{0,14})/print", path.path)
            draft_match = re.fullmatch(r"/api/orders/([1-9][0-9]{0,14})/draft", path.path)
            issue = re.fullmatch(r"/api/(orders|sales)/([1-9][0-9]{0,14})/fiscal/(emitir|consultar)", path.path)
            cancellation = re.fullmatch(r"/api/sales/([1-9][0-9]{0,14})/cancelar", path.path)
            if write and (issue or certificate_route or setup_route or path.path == "/api/accounts"):
                action = self.command + " " + path.path
                target = ""
                if path.path == "/api/accounts":
                    operation = data.get("action")
                    if operation in ("enable", "disable", "logout", "password"):
                        action += " " + operation
                    if type(data.get("id")) is int:
                        target = str(data["id"])
                with connect(self.server.database, write=True) as db:
                    audit_id = db.execute("INSERT INTO security_audit(actor,action,target,result) VALUES (?,?,?,?)",
                                          (user["username"], action, target, "iniciada")).lastrowid
            if certificate_route and self.command in ("GET", "POST"):
                if write:
                    with fiscal_lock(self.server.database):
                        result = fiscal_configuration(self.server.database, local, data, can_edit=can_edit_fiscal)
                else:
                    result = fiscal_configuration(self.server.database, local, can_edit=can_edit_fiscal)
                status = 200
            elif setup_route and self.command in ("GET", "PUT"):
                cfg_path = emissao.settings_path().resolve()
                if write:
                    with fiscal_lock(self.server.database):
                        configuracao_fiscal.save(cfg_path, data)
                        result = fiscal_configuration(self.server.database, local, can_edit=True)
                else:
                    result = configuracao_fiscal.editor(cfg_path)
                status = 200
            elif self.command == "POST" and issue:
                result = issue_note(self.server.database, issue[1], int(issue[2]), issue[3], data,
                                    catalog=self.server.catalog_database if issue[1] == "sales" else None)
                status = 200
            elif self.command == "POST" and path.path == "/api/entradas/consultar":
                key = data.get("access_key", "")
                if not isinstance(key, str):
                    raise Problem("Informe a chave de acesso da NF-e em texto.")
                result = sync_supplier_notes(self.server.database, key or None)
                status = 200
            elif self.command == "POST" and path.path == SCIENCE_PATH:
                identifier = data.get("note_id")
                if data.get("confirm") is not True or type(identifier) is not int or not 1 <= identifier < 10**15:
                    raise Problem("Selecione um resumo e confirme o envio da Ciência da Operação.")
                result = acknowledge_supplier_note(self.server.database, identifier, user["username"])
                status = 200
            elif self.command == "POST" and print_match:
                result = print_order(self.server.database, int(print_match[1]), data)
                status = 200
            elif self.command == "POST" and draft_match:
                result = draft_order(self.server.database, int(draft_match[1]), data, self.server.gemini)
                status = 200
            elif self.command == "GET" and re.fullmatch(r"/api/cep/[^/]+", path.path):
                cep_value = path.path.removeprefix("/api/cep/")
                result = cep_ibge.buscar_cep(cep_value, actor=user["username"])
                status = 200
            elif self.command == "POST" and bulk_fiscal_route:
                if path.path == "/api/fiscal/migrar-produtos-nfce" and not (local and user["admin"]):
                    raise Problem("Execute a migração como administrador no computador da loja.", 403)
                with fiscal_lock(self.server.database), connect(
                    self.server.database, write=True, catalog=self.server.catalog_database
                ) as db:
                    if path.path == "/api/fiscal/produtos-padrao-seguro":
                        result = aplicar_padrao_seguro_produtos(db, data, user["username"])
                    else:
                        result = migrar_produtos_nfce(db)
                        target = f"migrados:{len(result['migrados'])},nao_encontrados:{len(result['nao_encontrados'])}"
                        db.execute("INSERT INTO security_audit(actor,action,target,result) VALUES (?,?,?,?)",
                                   (user["username"], "POST /api/fiscal/migrar-produtos-nfce", target, "concluída"))
                status = 200
            else:
                uses_catalog = (
                    path.path == "/api/products"
                    or path.path.startswith("/api/products/")
                    or path.path == "/api/fiscal/produtos-pendentes"
                    or (cancellation and self.command == "POST")
                    or (path.path in ("/api/sales", "/api/entradas/receber") and self.command == "POST")
                )
                catalog = self.server.catalog_database if uses_catalog else None
                with connect(self.server.database, write=write, catalog=catalog) as db:
                    db.create_function("casefold", 1, str.casefold)
                    if path.path == "/api/sales" and write and data.get("seller_id") is not None and "comissoes" not in user["permissions"]:
                        raise Problem("Sem permissão para registrar comissão.", 403)
                    if cancellation and self.command == "POST":
                        result = cancel_sale(db, int(cancellation[1]), data, user["username"])
                    elif path.path == "/api/accounts/audit" and not write:
                        result = rows(db, "SELECT occurred_at,actor,action,target,result FROM security_audit ORDER BY id DESC LIMIT 100")
                    elif path.path == "/api/accounts":
                        result = manage_accounts(db, self.command, data)
                    elif self.command == "POST" and path.path == "/api/entradas/receber":
                        result = register_stock_receipt(db, data, user["username"])
                    else:
                        result = dispatch(db, self.command, path.path, parse_qs(path.query), data)
                status = 201 if self.command == "POST" and not cancellation else 200
                if path.path == "/api/config":
                    result["user"] = user
                    if lan and user["admin"]:
                        result["network"] = {"url": lan.url}
                if isinstance(result, dict) and "fiscal" not in user["permissions"]:
                    result.pop("fiscal_documents", None)
                    result.pop("emission", None)
                    result.pop("nfe55", None)
                if isinstance(result, dict) and "comissoes" not in user["permissions"]:
                    result.pop("commission_cents", None)
                    for line in result.get("lines", []):
                        for key in ("rate", "commission_cents", "voided_at"):
                            line.pop(key, None)
        except (Problem, ErroImpressao, DraftError, fiscal.FiscalError) as error:
            status, result = error.status, {"error": str(error)}
        except CatalogStorageError as error:
            status, result = 503, {"error": str(error)}
        except sqlite3.OperationalError as error:
            self.log_error("Erro de armazenamento: %s", error)
            status, result = 503, {"error": "Banco temporariamente indisponível. Tente novamente."}
        if audit_id is not None:
            outcome = f"HTTP {status}"
            if isinstance(result, dict) and result.get("state") in ("autorizada", "rejeitada", "pendente"):
                outcome += " " + result["state"]
            if isinstance(result, dict) and type(result.get("id")) is int:
                target = str(result["id"])
            if path.path == "/api/accounts" and self.command == "POST" and status < 300:
                target = str(next(row["id"] for row in result if row["username"] == data["username"].strip()))
            with connect(self.server.database, write=True) as db:
                db.execute("UPDATE security_audit SET target=?,result=? WHERE id=?", (target, outcome, audit_id))
        self.respond(status, json.dumps(result, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def handle_nfe55(self, sale_id, action, query, actor):
        if self.headers.get("Origin") != self.origin():
            raise Problem("A origem da solicitação não é permitida.", 403)
        environment = parse_qs(query).get("ambiente")
        if environment not in (["1"], ["2"]):
            raise Problem("Informe o ambiente de emissão da NF-e.")
        signed = self.read_fiscal_xml() if action == "emitir" else None
        form = None
        if action == "montar":
            if self.headers.get_content_type() != "application/json":
                raise Problem("Envie os dados fiscais em JSON.", 415)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 32000:
                    raise ValueError()
                form = json.loads(self.rfile.read(length))
            except (ValueError, RecursionError):
                raise Problem("Dados fiscais inválidos.") from None
            if not isinstance(form, dict):
                raise Problem("Confira os dados fiscais da venda.")
        result = issue_nfe55(self.server.database, sale_id, environment[0], signed=signed, form=form,
                             catalog=getattr(self.server, "catalog_database", None), actor=actor)
        with connect(self.server.database) as db:
            documents = fiscal.documents(db, "sales", sale_id)
        payload = {name: result[name] for name in ("state", "message", "document_id", "pdf_error") if name in result}
        payload["documents"] = documents
        return self.respond(200, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def read_fiscal_xml(self):
        if self.headers.get("Origin") not in (None, self.origin()):
            raise Problem("A origem da solicitação não é permitida.", 403)
        if self.headers.get_content_type() not in ("application/xml", "text/xml"):
            raise Problem("Envie o arquivo da nota em XML.", 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 1 <= length <= fiscal.MAX_XML_BYTES:
            raise Problem("Selecione um arquivo XML de até 1 MB.", 413)
        xml = self.rfile.read(length)
        if len(xml) != length:
            raise Problem("O envio do arquivo XML ficou incompleto.")
        return xml

    def handle_fiscal(self, origin, identifier, document_id):
        write = self.command in ("POST", "DELETE")
        if write and self.headers.get("Origin") not in (None, self.origin()):
            raise Problem("A origem da solicitação não é permitida.", 403)
        identifier = int(identifier)
        xml = None
        if self.command == "POST" and document_id is None:
            xml = self.read_fiscal_xml()
        lock = fiscal_lock(self.server.database) if write else nullcontext()
        with lock, connect(self.server.database, write=write) as db:
            column = fiscal.origin_column(origin)
            if self.command == "GET" and document_id is not None:
                record = one(db, f"SELECT key, xml FROM fiscal_documents WHERE id = ? AND {column} = ?",
                             (int(document_id), identifier), "XML não encontrado.")
                return self.respond(200, record["xml"], "application/xml", record["key"] + ".xml")
            if xml is not None:
                if origin == "sales" and db.execute("SELECT 1 FROM sale_cancellations WHERE sale_id=?", (identifier,)).fetchone():
                    raise Problem("A venda está cancelada. O vínculo de novos XMLs está desabilitado.", 409)
                if origin == "sales" and db.execute("""SELECT 1 FROM fiscal_issues WHERE model='55' AND origin_id=?
                                                       AND state='pendente'""", (identifier,)).fetchone():
                    raise Problem("Esta venda tem um envio de NF-e 55 pendente. Consulte o protocolo antes de vincular XML.", 409)
                result = fiscal.attach_document(db, origin, identifier, xml)
            elif self.command == "DELETE" and document_id is not None:
                if db.execute("SELECT 1 FROM fiscal_issues WHERE document_id=?", (int(document_id),)).fetchone():
                    raise Problem("O XML autorizado faz parte do histórico de emissão da loja.", 409)
                db.execute(f"DELETE FROM fiscal_documents WHERE id = ? AND {column} = ?", (int(document_id), identifier))
                result = fiscal.documents(db, origin, identifier)
            elif self.command == "GET":
                result = fiscal.documents(db, origin, identifier)
            else:
                raise Problem("Página não encontrada.", 404)
        return self.respond(201 if xml is not None else 200, json.dumps(result).encode(), "application/json")

    do_GET = do_POST = do_PUT = do_DELETE = handle_request


def main():
    parser = argparse.ArgumentParser(description="Sistema local de atendimento e vendas.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--lan", help="IPv4 do computador da loja com a máscara da rede, por exemplo 192.168.1.8/24")
    parser.add_argument("--tls-cert", type=Path, help="Cadeia de certificados HTTPS em PEM")
    parser.add_argument("--tls-key", type=Path, help="Chave privada HTTPS em PEM")
    parser.add_argument("--ai-model", help="Modelo do Gemini para rascunhos de laudo")
    parser.add_argument("--gemini-env", type=Path, default=BOT_ROOT / ".env",
                        help="Arquivo de configuração do Gemini")
    parser.add_argument("--database", type=Path, default=pasta_dados() / "loja.sqlite3",
                        help="Banco de ordens de serviço, vendas e comissões da loja")
    parser.add_argument("--catalog-database", type=Path,
                        default=None,
                        help="Banco do Messenger Bot que compartilha produtos e estoque")
    parser.add_argument("--abrir", action="store_true", help="Abrir o navegador ao iniciar")
    fiscal_commands = parser.add_mutually_exclusive_group()
    fiscal_commands.add_argument("--consultar-dfe-uma-vez", action="store_true",
                                 help="Consultar um lote DF-e com o cursor e a trava do banco da loja")
    fiscal_commands.add_argument("--emitir-nfe55", type=Path, metavar="XML",
                                 help="Transmitir uma NF-e 55 assinada e vinculá-la à venda informada")
    fiscal_commands.add_argument("--consultar-nfe55", action="store_true",
                                 help="Consultar o protocolo do XML 55 já enviado para a venda informada")
    parser.add_argument("--venda-nfe55", type=int, metavar="ID")
    parser.add_argument("--ambiente-nfe55", choices=sorted(emissao.ENV))
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("entradas_fiscais").setLevel(logging.INFO)
    nfe55_command = args.emitir_nfe55 is not None or args.consultar_nfe55
    if nfe55_command and (not args.venda_nfe55 or args.venda_nfe55 < 1 or not args.ambiente_nfe55):
        parser.error("Informe --venda-nfe55 e --ambiente-nfe55.")
    if not nfe55_command and (args.venda_nfe55 is not None or args.ambiente_nfe55):
        parser.error("Use --venda-nfe55 e --ambiente-nfe55 com um comando de NF-e 55.")
    if args.consultar_dfe_uma_vez or nfe55_command:
        if not args.database.is_file():
            parser.error("Informe o arquivo SQLite já inicializado da loja.")
        try:
            if args.consultar_dfe_uma_vez:
                result = sync_supplier_notes(args.database)
                failed = result["failed"]
            else:
                signed = None
                if args.emitir_nfe55:
                    with args.emitir_nfe55.open("rb") as file:
                        signed = file.read(fiscal.MAX_XML_BYTES + 1)
                result = issue_nfe55(args.database, args.venda_nfe55, emissao.ENV[args.ambiente_nfe55], signed=signed)
                failed = result["state"] != "autorizada" or bool(result.get("pdf_error"))
        except (Problem, fiscal.FiscalError) as error:
            parser.exit(1, f"{error}\n")
        except (OSError, sqlite3.Error):
            parser.exit(1, "Não foi possível acessar o arquivo ou o banco fiscal informado.\n")
        print(json.dumps(result, ensure_ascii=False))
        raise SystemExit(int(failed))
    catalogo_local = os.name == "nt" and args.catalog_database is None and not os.getenv("BOT_DB_PATH")
    if args.catalog_database is None:
        args.catalog_database = (args.database.parent / "produtos.db" if catalogo_local
                                 else BOT_ROOT / os.getenv("BOT_DB_PATH", "database/produtos.db"))
    try:
        interface = local_network(args.lan) if args.lan else None
    except ValueError as error:
        parser.error(str(error))
    tls = None
    if interface or args.tls_cert or args.tls_key:
        if not (args.tls_cert and args.tls_key):
            parser.error("O acesso em rede exige --tls-cert e --tls-key.")
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            tls.load_cert_chain(args.tls_cert, args.tls_key)
        except OSError as error:
            parser.error(f"Não foi possível carregar o certificado HTTPS: {error}")
    with StoreServer(("0.0.0.0" if interface else "127.0.0.1", args.port), Handler) as server:
        try:
            if args.catalog_database.resolve() == args.database.resolve():
                raise ValueError("Informe bancos diferentes para o catálogo do bot e a origem da loja.")
            server.tls = tls
            args.database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if args.database.parent.resolve() == ROOT / "dados":
                args.database.parent.chmod(0o700)
            if catalogo_local and not args.catalog_database.exists():
                if args.database.exists() and args.database.stat().st_size:
                    raise ValueError("Restaure o produtos.db associado à loja ou indique --catalog-database.")
                from armazenamento_loja import criar_catalogo_local
                criar_catalogo_local(args.catalog_database)
            args.database.touch(mode=0o600, exist_ok=True)
            args.database.chmod(0o600)
            try:
                with fiscal_lock(args.database):
                    certificado_fiscal.migrate(args.database)
            except (ValueError, fiscal.FiscalError, Problem, OSError):
                print("Migração do A1 pendente. Confira o cofre do usuário e reinicie a loja.", file=sys.stderr)
            with connect(args.database) as db:
                db.executescript(SCHEMA)
                db.executescript(access.SCHEMA)
                comissoes.migrate_entries(db)
                migrate_sale_discounts(db)
                migrate_sale_customer(db)
                faturamento.migrate_costs(db)
                fiscal.migrate(db)
                migrate_customers_address(db)
            with connect(args.database, write=True) as db:
                link_previous_customers(db)
            with connect(args.database, catalog=args.catalog_database) as db:
                initialize_catalog(db)
            with connect(args.database, write=True, catalog=args.catalog_database) as db:
                migracao_nfce = migrar_produtos_nfce(db)
                if migracao_nfce["migrados"]:
                    print(f"Migração fiscal de produtos: {len(migracao_nfce['migrados'])} produto(s) atualizado(s).", flush=True)
                if migracao_nfce["nao_encontrados"]:
                    print("Códigos antigos sem produto correspondente: " + ", ".join(migracao_nfce["nao_encontrados"]), flush=True)
            port = server.server_address[1]
            server.lan = LanAccess(interface, port) if interface else None
        except (ValueError, OSError, sqlite3.Error) as error:
            parser.exit(1, f"Não foi possível conectar a loja ao catálogo {args.catalog_database}: {error}\n")
        port = server.server_address[1]
        server.allowed_hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        if interface:
            server.allowed_hosts.add(f"{interface.ip}:{port}")
        server.database = args.database
        server.catalog_database = args.catalog_database
        server.gemini = gemini_config(args.gemini_env, args.ai_model)
        scheme = "https" if tls else "http"
        print(f"Sistema da loja em {scheme}://127.0.0.1:{port}", flush=True)
        if args.abrir:
            import webbrowser
            webbrowser.open(f"{scheme}://127.0.0.1:{port}")
        if server.lan:
            print(f"Acesso na rede em {server.lan.url}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
