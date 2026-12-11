import hashlib
import hmac
import ipaddress
import os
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
    def __init__(self, interface, port, password_file):
        self.interface = interface
        self.url = f"http://{interface.ip}:{port}"
        self.key = secrets.token_bytes(32)
        try:
            fd = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write(secrets.token_urlsafe(16) + "\n")
        self.password = password_file.read_text(encoding="utf-8").strip()
        if not self.password or len(self.password) > 128:
            raise ValueError("O arquivo do código de acesso à rede está inválido.")

    def allows(self, address):
        return ipaddress.IPv4Address(address) in self.interface.network

    def checks_password(self, candidate):
        return hmac.compare_digest(candidate.encode(), self.password.encode())

    def session_cookie(self):
        limit = str(int(time.time()) + DURATION)
        value = limit + "." + self.signature(limit)
        return f"{COOKIE}={value}; Max-Age={DURATION}; Path=/; HttpOnly; SameSite=Strict"

    def signature(self, limit):
        return hmac.new(self.key, limit.encode(), hashlib.sha256).hexdigest()

    def authenticated(self, cookie_header):
        cookies = SimpleCookie()
        try:
            cookies.load(cookie_header)
            if COOKIE not in cookies:
                return False
            limit, signature = cookies[COOKIE].value.split(".", 1)
            valid_limit = limit.isascii() and limit.isdigit() and len(limit) <= 12
            return (
                valid_limit and int(limit) > time.time()
                and hmac.compare_digest(signature.encode(), self.signature(limit).encode())
            )
        except (CookieError, ValueError):
            return False
