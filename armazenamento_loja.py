import sqlite3
from contextlib import closing
from pathlib import Path


CATALOG_PRODUCTS = """
    SELECT p.id, COALESCE(loja_sku, '') AS sku, nome AS name, descricao AS description,
           condicao AS condition, CAST(ROUND(preco * 100) AS INTEGER) AS price_cents,
           estoque AS stock, loja_revision AS revision,
           local.cost_cents, local.stock_minimum, COALESCE(local.fiscal_codes, '{}') AS fiscal_codes,
           COALESCE(local.tax_profile, '') AS tax_profile,
           COALESCE(local.origem, '') AS origem,
           COALESCE(local.gtin, '') AS gtin,
           COALESCE(local.unidade_comercial, '') AS unidade_comercial,
           COALESCE(local.cest, '') AS cest
    FROM catalog.produtos p LEFT JOIN main.products local ON local.bot_product_id = p.id
    WHERE p.ativo = 1
"""
CATALOG_REQUIRED_FIELDS = {"id", "nome", "descricao", "condicao", "preco", "preco_minimo", "estoque", "ativo"}


class CatalogStorageError(ValueError):
    pass


def criar_catalogo_local(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS produtos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nome TEXT NOT NULL,
                categoria TEXT,
                descricao TEXT NOT NULL,
                condicao TEXT NOT NULL CHECK(condicao IN ('novo', 'usado')),
                preco REAL NOT NULL CHECK(preco >= 0),
                preco_minimo REAL,
                estoque INTEGER NOT NULL DEFAULT 1 CHECK(estoque >= 0),
                garantia TEXT,
                pagamento TEXT,
                entrega TEXT,
                ativo INTEGER NOT NULL DEFAULT 1,
                criado_em DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)


def attach_catalog(db, path):
    db.execute("ATTACH DATABASE ? AS catalog", (Path(path).resolve().as_uri() + "?mode=rw",))


def require_atomic_journals(db):
    for schema in ("main", "catalog"):
        if db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0] != "delete":
            raise CatalogStorageError("Reinicie o sistema da loja para restabelecer o acesso seguro ao estoque.")
        db.execute(f"PRAGMA {schema}.synchronous = FULL")


def migrate_stock_minimum_v1(db):
    """Migração incremental do limite opcional, sem alterar o catálogo compartilhado."""
    fields = {row["name"] for row in db.execute("PRAGMA main.table_info(products)")}
    if "stock_minimum" not in fields:
        db.execute("ALTER TABLE products ADD COLUMN stock_minimum INTEGER CHECK (stock_minimum IS NULL OR (typeof(stock_minimum) = 'integer' AND stock_minimum BETWEEN 0 AND 999999999))")


def initialize_catalog(db):
    fields = {row["name"] for row in db.execute("PRAGMA catalog.table_info(produtos)")}
    if not CATALOG_REQUIRED_FIELDS <= fields:
        raise ValueError("O arquivo selecionado não tem o catálogo do Messenger Bot inicializado.")
    catalog_file = next(row["file"] for row in db.execute("PRAGMA database_list") if row["name"] == "catalog")
    if db.execute("SELECT 1 FROM main.sqlite_master WHERE name = 'loja_catalogo'").fetchone():
        verify_catalog_path(db, catalog_file)

    # SQLite só faz um commit atômico entre arquivos com rollback journals, sem WAL.
    for schema in ("main", "catalog"):
        db.execute(f"PRAGMA {schema}.journal_mode = DELETE")
    require_atomic_journals(db)
    with db:
        db.execute("BEGIN IMMEDIATE")
        fields = {row["name"] for row in db.execute("PRAGMA catalog.table_info(produtos)")}
        if "loja_sku" not in fields:
            db.execute("ALTER TABLE catalog.produtos ADD COLUMN loja_sku TEXT COLLATE NOCASE")
        if "loja_revision" not in fields:
            db.execute("ALTER TABLE catalog.produtos ADD COLUMN loja_revision INTEGER NOT NULL DEFAULT 1")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS catalog.loja_produto_sku ON produtos(loja_sku)")
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS catalog.loja_produto_revisao
            AFTER UPDATE OF nome, descricao, condicao, preco, preco_minimo, estoque, ativo, loja_sku ON produtos
            FOR EACH ROW BEGIN
                UPDATE produtos SET loja_revision = OLD.loja_revision + 1 WHERE id = OLD.id;
            END
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS loja_catalogo (
                id INTEGER PRIMARY KEY CHECK (id = 1), catalog_path TEXT NOT NULL
            )
        """)
        verify_catalog_path(db, catalog_file)
        fields = {row["name"] for row in db.execute("PRAGMA main.table_info(products)")}
        if "bot_product_id" not in fields:
            db.execute("ALTER TABLE products ADD COLUMN bot_product_id INTEGER")
        migrate_stock_minimum_v1(db)
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS shop_bot_product ON products(bot_product_id)")
        import_products(db)
        db.execute("INSERT OR IGNORE INTO loja_catalogo VALUES (1, ?)", (catalog_file,))


def verify_catalog_path(db, catalog_file):
    linked = db.execute("SELECT catalog_path FROM loja_catalogo WHERE id = 1").fetchone()
    if linked and linked["catalog_path"] != catalog_file:
        raise ValueError("A loja já está vinculada a outro catálogo. Confira o caminho informado.")


def relink_catalog(db, actor):
    require_atomic_journals(db)
    with db:
        db.execute("BEGIN IMMEDIATE")
        for schema in ("main", "catalog"):
            if (db.execute(f"PRAGMA {schema}.integrity_check").fetchone()[0] != "ok"
                    or db.execute(f"PRAGMA {schema}.foreign_key_check").fetchone() is not None):
                label = "loja" if schema == "main" else "catálogo"
                raise CatalogStorageError(f"Falha na verificação de integridade do banco ({label}).")
        fields = {row["name"] for row in db.execute("PRAGMA catalog.table_info(produtos)")}
        if not (CATALOG_REQUIRED_FIELDS | {"loja_sku", "loja_revision"}) <= fields:
            raise CatalogStorageError("Use o produtos.db já integrado à loja e extraído do mesmo backup.")
        existing = db.execute("SELECT catalog_path FROM loja_catalogo WHERE id=1").fetchone()
        if not existing:
            raise CatalogStorageError("O banco da loja restaurado não tem um vínculo anterior.")
        if db.execute("""SELECT 1 FROM main.products p LEFT JOIN catalog.produtos c ON c.id=p.bot_product_id
                         WHERE p.bot_product_id IS NOT NULL AND c.id IS NULL LIMIT 1""").fetchone():
            raise CatalogStorageError("O catálogo restaurado não contém todos os produtos vinculados à loja.")
        old_path = existing["catalog_path"]
        new_path = next(row["file"] for row in db.execute("PRAGMA database_list") if row["name"] == "catalog")
        print(f"Catálogo anterior: {old_path}\nCatálogo informado: {new_path}", flush=True)
        if old_path == new_path:
            return
        db.execute("UPDATE loja_catalogo SET catalog_path=? WHERE id=1", (new_path,))
        db.execute("INSERT INTO security_audit(actor,action,target,result) VALUES (?,?,?,?)",
                   (actor, "Revincular catálogo", f"{old_path}\n{new_path}", "concluída"))


def normalized_name(name):
    return " ".join(name.casefold().split())


def import_products(db):
    catalog_by_name = {}
    for row in db.execute("SELECT id, nome, loja_sku FROM catalog.produtos WHERE ativo = 1"):
        catalog_by_name.setdefault(normalized_name(row["nome"]), []).append(row)
    unlinked = db.execute(
        "SELECT id, sku, name, price_cents, stock FROM products WHERE bot_product_id IS NULL ORDER BY id"
    ).fetchall()
    for row in unlinked:
        matches = catalog_by_name.get(normalized_name(row["name"]), [])
        if len(matches) > 1 or (matches and matches[0]["loja_sku"] not in (None, row["sku"])):
            raise ValueError(f"Há mais de um cadastro possível para {row['sku']} ({row['name']}).")
        if matches:
            product_id = matches[0]["id"]
            db.execute("UPDATE catalog.produtos SET loja_sku = ? WHERE id = ?", (row["sku"], product_id))
        else:
            product_id = db.execute("""
                INSERT INTO catalog.produtos (nome, descricao, condicao, preco, estoque, loja_sku)
                VALUES (?, ?, 'novo', ?, ?, ?)
            """, (row["name"], row["name"], row["price_cents"] / 100, row["stock"], row["sku"])).lastrowid
        db.execute("UPDATE products SET bot_product_id = ? WHERE id = ?", (product_id, row["id"]))


def local_product_id(db, item):
    # A tabela antiga sustenta as referências do histórico. O estoque fica em catalog.produtos.
    row = db.execute("SELECT id FROM products WHERE bot_product_id = ?", (item["id"],)).fetchone()
    if row:
        return row["id"]
    return db.execute("""
        INSERT INTO products (sku, name, price_cents, stock, bot_product_id)
        VALUES ('@catalog:' || lower(hex(randomblob(16))), ?, ?, 0, ?)
    """, (item["name"], item["price_cents"], item["id"])).lastrowid
