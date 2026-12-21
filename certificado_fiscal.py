import base64
import json
import os
import re
import secrets
import subprocess
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from fiscal import FiscalError

MAX_BYTES = 1024 * 1024
MAX_REQUEST_BYTES = 4 * ((MAX_BYTES + 2) // 3) + 4096


@dataclass(frozen=True, repr=False)
class Credential:
    pfx: bytes
    password: str
    uploaded: bool = False


def credential_path(database):
    return Path(str(database) + ".certificado-a1")


def uploaded_credential(data):
    password, encoded = data.get("password"), data.get("pfx")
    if not isinstance(password, str) or not 1 <= len(password) <= 256:
        raise FiscalError("Informe a senha do certificado A1, com até 256 caracteres.")
    if not isinstance(encoded, str) or not encoded:
        raise FiscalError("Selecione o arquivo .pfx ou .p12 do certificado A1.")
    try:
        password.encode("utf-8")
        pfx = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise FiscalError("O arquivo ou a senha do certificado está em formato inválido.") from None
    if not 1 <= len(pfx) <= MAX_BYTES:
        raise FiscalError("Selecione um arquivo de certificado A1 de até 1 MB.", 413)
    return Credential(pfx, password, uploaded=True)


def vault(action, identifier, password=""):
    if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise FiscalError("Referência do certificado inválida.", 503)
    if os.name == "nt":
        try:
            import win32cred
            target = "OverSystem/Loja/A1/" + identifier
            if action == "guardar":
                win32cred.CredWrite({"Type": win32cred.CRED_TYPE_GENERIC, "TargetName": target,
                                     "CredentialBlob": password.encode("utf-8"),
                                     "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE}, 0)
            elif action == "ler":
                return win32cred.CredRead(target, win32cred.CRED_TYPE_GENERIC)["CredentialBlob"].decode("utf-8")
            elif action == "remover":
                win32cred.CredDelete(target, win32cred.CRED_TYPE_GENERIC)
            return ""
        except (ImportError, OSError, UnicodeError):
            raise FiscalError("Confira o Gerenciador de Credenciais do usuário do Windows.", 503) from None
    try:
        result = subprocess.run(["/usr/bin/python3", "-I", str(Path(__file__).with_name("cofre_a1.py")),
                                 action, identifier], input=password.encode(), capture_output=True,
                                check=True, timeout=15)
        return result.stdout.decode()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise FiscalError("Abra o cofre de senhas da sessão Linux da loja e tente novamente.", 503) from None


def migrate(database):
    path = credential_path(database)
    if path.exists():
        data = json.loads(path.read_bytes())
        if "password" in data:
            save(database, uploaded_credential(data))


def load(database, cfg):
    try:
        with credential_path(database).open("rb") as file:
            saved = file.read(MAX_REQUEST_BYTES + 1)
    except FileNotFoundError:
        pass
    except OSError:
        raise FiscalError("Não foi possível ler o certificado salvo na loja.", 503) from None
    else:
        try:
            data = json.loads(saved) if len(saved) <= MAX_REQUEST_BYTES else None
            if not isinstance(data, dict):
                raise ValueError()
            if "secret_id" in data:
                data["password"] = vault("ler", data["secret_id"])
            return uploaded_credential(data)
        except (ValueError, RecursionError):
            raise FiscalError("O certificado salvo está indisponível. Envie o arquivo novamente em Fiscal.", 503) from None

    path = cfg.get("certificado")
    password = os.environ.get("LOJA_FISCAL_SENHA")
    if not isinstance(path, str) or not path or password is None:
        raise FiscalError("Cadastre o certificado digital A1 em Fiscal.", 503)
    try:
        return Credential(Path(path).read_bytes(), password)
    except (OSError, ValueError):
        raise FiscalError("O arquivo do certificado configurado no servidor está indisponível. Envie um certificado em Fiscal.", 503) from None


def save(database, credential):
    path = credential_path(database)
    previous_id = None
    if path.exists():
        try:
            previous_id = json.loads(path.read_bytes()).get("secret_id")
        except (ValueError, AttributeError):
            pass
    identifier = secrets.token_hex(16)
    installed = False
    vault("guardar", identifier, credential.password)
    temporary = None
    try:
        if vault("ler", identifier) != credential.password:
            raise FiscalError("Não foi possível confirmar a senha no cofre.", 503)
        # NamedTemporaryFile cria o arquivo com permissão 0600. Troque o par de uma vez.
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                prefix=path.name + ".", delete=False) as file:
            temporary = Path(file.name)
            json.dump({"pfx": base64.b64encode(credential.pfx).decode("ascii"), "secret_id": identifier},
                      file, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        installed = True
        temporary = None
        if previous_id:
            with suppress(FiscalError):
                vault("remover", previous_id)
    except OSError:
        raise FiscalError("Não foi possível salvar o certificado. Tente novamente.", 503) from None
    finally:
        if not installed:
            with suppress(FiscalError):
                vault("remover", identifier)
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink()


def certificate_cnpj(cert):
    from cryptography import x509

    oid = x509.ObjectIdentifier("2.16.76.1.3.3")
    try:
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        names = ()
    for item in names:
        if isinstance(item, x509.OtherName) and item.type_id == oid:
            # DOC-ICP-04: 14 posições em ASN.1 OCTET STRING ou PrintableString.
            if item.value[:2] in (b"\x04\x0e", b"\x13\x0e") and len(item.value) == 16:
                return item.value[2:].decode("ascii", errors="replace")
            return ""
    serials = cert.subject.get_attributes_for_oid(x509.NameOID.SERIAL_NUMBER)
    return serials[0].value if len(serials) == 1 else ""


def inspect(credential, issuer):
    try:
        from cryptography import x509
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
        from cryptography.hazmat.primitives.serialization.pkcs12 import load_key_and_certificates
    except ImportError:
        raise FiscalError("Instale as dependências fiscais de requirements.txt no servidor.", 503) from None
    try:
        key, cert, _ = load_key_and_certificates(credential.pfx, credential.password.encode("utf-8"))
    except (ValueError, UnsupportedAlgorithm):
        raise FiscalError("Arquivo .pfx ou .p12 inválido ou senha incorreta.") from None
    if cert is None or not isinstance(key, RSAPrivateKey):
        raise FiscalError("O arquivo precisa conter o certificado A1 e sua chave privada RSA.")
    if credential.uploaded:
        try:
            cnpj = certificate_cnpj(cert)
        except (ValueError, x509.DuplicateExtension):
            raise FiscalError("Não foi possível ler o CNPJ do certificado A1.") from None
        if not re.fullmatch(r"[A-Z0-9]{12}[0-9]{2}", cnpj):
            raise FiscalError("O certificado A1 precisa identificar o CNPJ do emitente.")
        if cnpj != issuer:
            raise FiscalError("O CNPJ do certificado é diferente do CNPJ do emitente configurado.")
    current = datetime.now(timezone.utc)
    expires = cert.not_valid_after_utc
    if current > expires:
        state, message = "expirado", "O certificado A1 está vencido. Envie o certificado renovado em Fiscal."
    elif current < cert.not_valid_before_utc:
        state, message = "futuro", "O certificado A1 ainda não entrou no período de validade."
    elif expires - current <= timedelta(days=30):
        state, message = "vencendo", "O certificado A1 vence nos próximos 30 dias."
    else:
        state, message = "valido", "Certificado dentro do período de validade."
    return {"state": state, "message": message, "expires_at": expires.isoformat()}


def ensure_valid(info):
    if info["state"] in ("expirado", "futuro"):
        raise FiscalError(info["message"])
