import json
from calendar import monthrange
from uuid import uuid4

import comissoes
from ordem_documento import quote_items, total_item


MAX_AMOUNT = 999_999_999_999_999
SCHEMA = """
CREATE TABLE IF NOT EXISTS employees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS order_charges (
    order_id INTEGER PRIMARY KEY REFERENCES orders(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    due_on TEXT,
    paid_on TEXT,
    payment TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    CHECK ((paid_on IS NULL) = (payment IS NULL))
);
CREATE TABLE IF NOT EXISTS payables (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_key TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL CHECK (category IN ('bill', 'salary')),
    description TEXT NOT NULL,
    employee_id INTEGER REFERENCES employees(id),
    competence TEXT,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    due_on TEXT NOT NULL,
    paid_on TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    CHECK ((category = 'salary' AND employee_id IS NOT NULL AND competence IS NOT NULL)
        OR (category = 'bill' AND employee_id IS NULL AND competence IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS employee_salary_month ON payables(employee_id, competence)
    WHERE category = 'salary';
CREATE TABLE IF NOT EXISTS fixed_costs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL CHECK (category IN ('bill', 'salary')),
    description TEXT NOT NULL,
    employee_id INTEGER REFERENCES employees(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    due_day INTEGER NOT NULL CHECK (due_day BETWEEN 1 AND 31),
    next_month INTEGER NOT NULL,
    competence_offset INTEGER NOT NULL,
    ended INTEGER NOT NULL DEFAULT 0 CHECK (ended IN (0, 1)),
    revision INTEGER NOT NULL DEFAULT 1,
    CHECK ((category = 'salary') = (employee_id IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS employee_active_fixed_salary ON fixed_costs(employee_id)
    WHERE ended = 0 AND category = 'salary';
"""


def migrate_costs(db):
    for table in ("products", "sale_lines"):
        fields = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
        if "cost_cents" not in fields:
            db.execute(f"ALTER TABLE {table} ADD COLUMN cost_cents INTEGER CHECK (cost_cents >= 0)")
    if "fixed_cost_id" not in {row["name"] for row in db.execute("PRAGMA table_info(payables)")}:
        db.execute("ALTER TABLE payables ADD COLUMN fixed_cost_id INTEGER REFERENCES fixed_costs(id)")


def month_number(value):
    return int(value[:4]) * 12 + int(value[5:7]) - 1


def month_parts(number):
    year, offset = divmod(number, 12)
    return year, offset + 1


def month_text(number):
    year, month = month_parts(number)
    return f"{year:04d}-{month:02d}"


def fixed_costs_due(db, today):
    return db.execute("SELECT 1 FROM fixed_costs WHERE ended = 0 AND next_month <= ? LIMIT 1",
                      (month_number(today),)).fetchone() is not None


def generate_fixed_costs(db, today):
    current_month = month_number(today)
    plans = db.execute("SELECT * FROM fixed_costs WHERE ended = 0 AND next_month <= ?", (current_month,)).fetchall()
    for plan in plans:
        for month in range(plan["next_month"], current_month + 1):
            year, month_of_year = month_parts(month)
            day = min(plan["due_day"], monthrange(year, month_of_year)[1])
            due_on = f"{month_text(month)}-{day:02d}"
            competence = None
            if plan["category"] == "salary":
                competence = month_text(month + plan["competence_offset"])
            db.execute("""
                INSERT INTO payables (request_key, category, description, employee_id, competence,
                                      amount_cents, due_on, fixed_cost_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(employee_id, competence) WHERE category = 'salary' DO NOTHING
            """, (uuid4().hex, plan["category"], plan["description"], plan["employee_id"], competence,
                  plan["amount_cents"], due_on, plan["id"]))
        db.execute("UPDATE fixed_costs SET next_month = ? WHERE id = ?", (current_month + 1, plan["id"]))


def report(db, month):
    orders = []
    for row in db.execute("""
        SELECT o.id, o.customer, o.equipment, o.stage, d.content,
               c.amount_cents, c.due_on, c.paid_on, c.payment, COALESCE(c.revision, 0) AS revision
        FROM orders o
        LEFT JOIN order_charges c ON c.order_id = o.id
        LEFT JOIN order_documents d ON d.order_id = o.id AND c.order_id IS NULL
        WHERE (c.order_id IS NULL AND o.stage <> 'Cancelada')
           OR (c.order_id IS NOT NULL AND (c.paid_on IS NULL OR substr(c.paid_on, 1, 7) = ?))
        ORDER BY o.id DESC
    """, (month,)):
        entry = dict(row)
        detail = json.loads(entry.pop("content") or "{}")
        items = quote_items(detail)
        entry["quote_cents"] = sum(map(total_item, items)) - detail.get("discount_cents", 0) if items else None
        orders.append(entry)

    payables = [dict(row) for row in db.execute("""
        SELECT p.*, e.name AS employee
        FROM payables p LEFT JOIN employees e ON e.id = p.employee_id
        WHERE p.paid_on IS NULL OR substr(p.paid_on, 1, 7) = ?
        ORDER BY p.paid_on IS NOT NULL, p.due_on, p.id
    """, (month,))]
    products = [dict(row) for row in db.execute("""
        SELECT l.name, SUM(l.quantity) AS quantity,
               SUM(l.quantity * l.price_cents - l.discount_cents) AS sales_cents,
               SUM(l.cost_cents * l.quantity) AS known_cost_cents,
               SUM(CASE WHEN l.cost_cents IS NULL THEN l.quantity ELSE 0 END) AS unknown_quantity,
               SUM(COALESCE(e.amount_cents, 0)) AS commission_cents,
               SUM(CASE WHEN l.cost_cents IS NOT NULL THEN
                   l.quantity * (l.price_cents - l.cost_cents) - l.discount_cents - COALESCE(e.amount_cents, 0)
               END) AS known_margin_cents
        FROM sales v JOIN sale_lines l ON l.sale_id = v.id
        LEFT JOIN commission_entries e ON e.sale_id = l.sale_id AND e.product_id = l.product_id
            AND e.voided_at IS NULL
        WHERE substr(v.sold_at, 1, 7) = ?
            AND NOT EXISTS (SELECT 1 FROM sale_cancellations c WHERE c.sale_id=v.id)
        GROUP BY l.product_id, l.name ORDER BY sales_cents DESC, l.name, l.product_id
    """, (month,))]
    for product in products:
        product["after_commission_cents"] = product["sales_cents"] - product["commission_cents"]
    commission_paid = db.execute("""
        SELECT COALESCE(-SUM(amount_cents), 0) FROM commission_entries
        WHERE rate IS NULL AND is_reimbursement = 0 AND voided_at IS NULL AND substr(recorded_at, 1, 7) = ?
    """, (month,)).fetchone()[0]
    sellers = [dict(row) for row in db.execute(comissoes.BALANCES) if row["balance_cents"] > 0]
    commission_due = sum(seller["balance_cents"] for seller in sellers)
    return {
        "orders": orders,
        "payables": payables,
        "fixed_costs": [dict(row) for row in db.execute("""
            SELECT f.id, f.category, f.description, f.amount_cents, f.due_day, f.revision, e.name AS employee
            FROM fixed_costs f LEFT JOIN employees e ON e.id = f.employee_id
            WHERE f.ended = 0 ORDER BY f.category, COALESCE(e.name, f.description) COLLATE NOCASE, f.id
        """)],
        "products": products,
        "employees": [dict(row) for row in db.execute("SELECT id, name FROM employees ORDER BY name COLLATE NOCASE, id")],
        "sellers": sellers,
        "summary": {
            "sales_cents": sum(product["sales_cents"] for product in products),
            "orders_paid_cents": sum(entry["amount_cents"] for entry in orders if entry["paid_on"]),
            "orders_due_cents": sum(entry["amount_cents"] for entry in orders if entry["revision"] and not entry["paid_on"]),
            "bills_paid_cents": sum(entry["amount_cents"] for entry in payables if entry["category"] == "bill" and entry["paid_on"]),
            "salaries_paid_cents": sum(entry["amount_cents"] for entry in payables if entry["category"] == "salary" and entry["paid_on"]),
            "payables_due_cents": sum(entry["amount_cents"] for entry in payables if not entry["paid_on"]) + commission_due,
            "commission_paid_cents": commission_paid,
            "commission_due_cents": commission_due,
        },
    }
