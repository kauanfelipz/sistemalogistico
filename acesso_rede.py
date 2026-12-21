import hashlib
import hmac
import ipaddress
import secrets
import time
from http.cookies import CookieError, SimpleCookie


COOKIE = "loja_sessao"
DURATION = 12 * 60 * 60
PRIVATE_NETWORKS = tuple(ipaddress.IPv4Network(network) for network in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))


def local_network(address):
    interface = ipaddress.IPv4Interface(address)
    if not any(interface.network.subnet_of(network) for network in PRIVATE_NETWORKS):
        raise ValueError("Use um endereço privado da rede da loja.")
    return interface


class LanAccess:
    def __init__(self, interface, port):
        self.interface = interface
        self.url = f"https://{interface.ip}:{port}"

    def allows(self, address):
        return ipaddress.IPv4Address(address) in self.interface.network


SECTORS = ("faturamento", "fiscal", "comissoes")
SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE NOT NULL,
    salt BLOB NOT NULL, digest BLOB NOT NULL, admin INTEGER NOT NULL DEFAULT 0,
    permissions TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS disabled_accounts (account_id INTEGER PRIMARY KEY REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS login_delays (scope TEXT PRIMARY KEY, failures INTEGER NOT NULL, until INTEGER NOT NULL, touched INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS security_audit (id INTEGER PRIMARY KEY, occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS account_sessions (
    token TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id), expires INTEGER NOT NULL
);
"""


def password_digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)


def create_account(db, username, password, admin=False):
    salt = secrets.token_bytes(16)
    db.execute("INSERT INTO accounts(username,salt,digest,admin) VALUES (?,?,?,?)",
               (username, salt, password_digest(password, salt), admin))


def token_key(header):
    cookies = SimpleCookie()
    try:
        cookies.load(header)
    except CookieError:
        return ""
    if COOKIE in cookies:
        return hashlib.sha256(cookies[COOKIE].value.encode()).hexdigest()
    return ""


class LoginDelay(Exception):
    pass


def login_scopes(username, address):
    return ("user:" + username.casefold(), "ip:" + address)


def login(db, username, password, address="local"):
    now = int(time.time())
    scopes = login_scopes(username, address)
    db.execute("DELETE FROM login_delays WHERE touched < ?", (now - 3600,))
    if db.execute("SELECT 1 FROM login_delays WHERE scope IN (?,?) AND until>?", (*scopes, now)).fetchone():
        raise LoginDelay()

    row = db.execute("SELECT * FROM accounts WHERE username=? AND id NOT IN (SELECT account_id FROM disabled_accounts)", (username,)).fetchone()
    digest = password_digest(password, row["salt"] if row else bytes(16))
    if not row or not hmac.compare_digest(digest, row["digest"]):
        for scope in scopes:
            row_delay = db.execute("SELECT failures FROM login_delays WHERE scope=?", (scope,)).fetchone()
            failures = min(14, row_delay[0] + 1 if row_delay else 1)
            delay = min(300, 2 ** (failures - 5)) if failures >= 5 else 0
            db.execute("INSERT OR REPLACE INTO login_delays VALUES (?,?,?,?)", (scope, failures, now + delay, now))
        return None
    db.execute("DELETE FROM login_delays WHERE scope=?", (scopes[0],))
    token = secrets.token_urlsafe(32)
    cookie = f"{COOKIE}={token}"
    db.execute("DELETE FROM account_sessions WHERE expires<=?", (int(time.time()),))
    db.execute("INSERT INTO account_sessions VALUES (?,?,?)",
               (token_key(cookie), row["id"], int(time.time()) + DURATION))
    return f"{cookie}; Max-Age={DURATION}; Path=/; HttpOnly; SameSite=Strict"


def current_user(db, header):
    row = db.execute("""SELECT a.username,a.admin,a.permissions FROM accounts a
                        JOIN account_sessions s ON s.account_id=a.id WHERE token=? AND expires>? AND a.id NOT IN (SELECT account_id FROM disabled_accounts)""",
                     (token_key(header), int(time.time()))).fetchone()
    if row:
        return {"username": row["username"], "admin": bool(row["admin"]),
                "permissions": list(SECTORS) if row["admin"] else row["permissions"].split()}


def sector(path):
    if "/fiscal" in path or path == "/api/entradas" or path.startswith("/api/entradas/"):
        return "fiscal"
    if path.startswith(("/api/sellers", "/api/commission-", "/comissoes/")):
        return "comissoes"
    if (path.endswith("/charge") or path.startswith(("/api/billing", "/api/payables", "/api/employees", "/api/fixed-costs"))
            or (path.startswith("/api/sales/") and path.endswith("/cancelar"))):
        return "faturamento"
