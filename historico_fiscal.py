import json

import emissao_fiscal as emissao
from fiscal import FiscalError


PAGE_SIZE = 30
TRANSACTIONS = """
    WITH transactions AS (
        SELECT '65' AS model, v.id, v.sold_at AS occurred_at, '' AS customer,
               '' AS equipment, '' AS service, NULL AS stage, v.total_cents AS amount_cents, NULL AS detail, c.cancelled_at
        FROM sales v LEFT JOIN sale_cancellations c ON c.sale_id=v.id WHERE :model IN ('', '65')
        UNION ALL
        SELECT 'NFSe', o.id, COALESCE(c.paid_on, o.received_on), o.customer,
               o.equipment, o.work_needed, o.stage, NULL, d.content, NULL
        FROM orders o
        LEFT JOIN order_documents d ON d.order_id = o.id
        LEFT JOIN order_charges c ON c.order_id = o.id
        WHERE :model IN ('', 'NFSe') AND (
            d.order_id IS NOT NULL OR c.order_id IS NOT NULL OR TRIM(o.work_needed) <> '' OR
            EXISTS (SELECT 1 FROM fiscal_documents f WHERE f.order_id = o.id) OR
            EXISTS (SELECT 1 FROM fiscal_issues i WHERE i.model = 'NFSe' AND i.origin_id = o.id)
        )
    ), page AS (
        SELECT t.* FROM transactions t
        WHERE (:month = '' OR substr(t.occurred_at, 1, 7) = :month) AND (
            :search = '' OR CAST(t.id AS TEXT) = :identifier OR
            instr(casefold(t.customer || ' ' || t.equipment || ' ' || t.service), :search) > 0 OR
            (t.model = '65' AND EXISTS (
                SELECT 1 FROM sale_lines l WHERE l.sale_id = t.id AND
                    instr(casefold(l.name || ' ' || l.sku), :search) > 0
            ))
        )
        ORDER BY t.occurred_at DESC, t.model, t.id DESC LIMIT :limit OFFSET :offset
    )
    SELECT t.*, i.state AS issue_state,
           CASE WHEN t.model = '65' THEN (
               SELECT group_concat(l.name, ', ') FROM sale_lines l WHERE l.sale_id = t.id
           ) END AS items,
           (SELECT group_concat(DISTINCT f.environment) FROM fiscal_documents f
            WHERE (t.model = '65' AND f.sale_id = t.id)
               OR (t.model = 'NFSe' AND f.order_id = t.id AND f.model = 'NFSe')) AS note_environments
    FROM page t LEFT JOIN fiscal_issues i ON i.origin_id = t.id AND i.model = t.model AND i.environment = :environment
    ORDER BY t.occurred_at DESC, t.model, t.id DESC
"""


def transactions(db, month, model, search, page):
    try:
        cfg = emissao.settings()
        environment = emissao.ENV[cfg["ambiente"]]
    except FiscalError:
        cfg, environment = {}, None
    ready = {kind: emissao.model_configured(cfg, kind) for kind in ("65", "NFSe")}
    records = db.execute(TRANSACTIONS, {
        "month": month, "model": model, "search": search.casefold(),
        "identifier": search.removeprefix("#").lstrip("0"),
        "limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE, "environment": environment,
    }).fetchall()

    entries = []
    for row in records[:PAGE_SIZE]:
        record = dict(row)
        kind = record["model"]
        note_environments = (record.pop("note_environments") or "").split(",")
        note_environments = sorted(filter(None, note_environments))
        state = record.pop("issue_state")
        value = record["amount_cents"]
        detail = record.pop("detail")
        needs_classification = False
        if kind == "NFSe":
            try:
                value = emissao.service_amount({"document": json.loads(detail) if detail else {}})
            except FiscalError:
                needs_classification = True
        if state != "autorizada" and (environment in note_environments or not environment and note_environments):
            state = "vinculada"
        if record["cancelled_at"]:
            state = "venda_cancelada"
        if not state:
            if record["stage"] == "Cancelada":
                state = "cancelada"
            elif needs_classification:
                state = "classificar"
            elif kind == "NFSe" and not value:
                state = "informar_servico"
            else:
                state = "nova" if ready[kind] else "configurar"
        record.update(state=state, amount_cents=value, note_environments=note_environments)
        entries.append(record)
    return {"entries": entries, "environment": environment, "more": len(records) > PAGE_SIZE}
