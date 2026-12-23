"""Exportação local da NF-e autorizada e do DANFE correspondente."""

import argparse
import os
import re
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree

from fiscal import FiscalError, MAX_XML_BYTES, NFE, document_metadata, xml_tree


DS = "{http://www.w3.org/2000/09/xmldsig#}"


def _authorized(xml, model="55"):
    if not 1 <= len(xml) <= MAX_XML_BYTES:
        raise FiscalError("O XML da NF-e precisa ter até 1 MB.")
    root = xml_tree(xml)
    if (root.tag != NFE + "nfeProc" or root.get("versao") != "4.00"
            or [child.tag for child in root] != [NFE + "NFe", NFE + "protNFe"]):
        raise FiscalError("Informe o XML nfeProc versão 4.00 com o protocolo de autorização.")
    note = document_metadata(root)
    protocol = root.find(f"{NFE}protNFe/{NFE}infProt")
    if note["model"] != model:
        raise FiscalError("O modelo do XML não corresponde ao documento solicitado.")
    if not re.fullmatch(r"[0-9]{15}(?:[0-9]{2})?", protocol.findtext(NFE + "nProt", "")):
        raise FiscalError("O número do protocolo de autorização da NF-e é inválido.")
    try:
        received = datetime.fromisoformat(protocol.findtext(NFE + "dhRecbto", "").replace("Z", "+00:00"))
        if received.tzinfo is None:
            raise ValueError
    except ValueError:
        raise FiscalError("A data e a hora do protocolo de autorização da NF-e são inválidas.") from None
    return root, note


def validate_authorized(xml):
    return _authorized(xml)[1]


def _write(path, content, *, preserve_existing=False):
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".nfe-", delete=False) as file:
            temporary = Path(file.name)
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        if preserve_existing:
            try:
                os.link(temporary, path)
            except FileExistsError:
                with path.open("rb") as existing:
                    if existing.read(MAX_XML_BYTES + 1) != content:
                        raise FiscalError("Já existe um XML diferente para esta chave e ambiente.", 409) from None
        else:
            os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _pdf(root, key):
    if root.findtext(f"{NFE}protNFe/{NFE}infProt/{NFE}cStat") != "100":
        raise FiscalError("O DANFE exige autorização cStat 100. A autorização fora de prazo (150) consta no XML.")
    if root.findtext(f"{NFE}NFe/{NFE}infNFe/{NFE}ide/{NFE}tpImp") != "1":
        raise FiscalError("O DANFE A4 retrato exige tpImp 1 no XML autorizado.")
    if not re.fullmatch(r"[0-9]{44}", key):
        raise FiscalError("O DANFE com código de barras Code 128C exige uma chave de 44 dígitos numéricos.")
    try:
        from brazilfiscalreport.danfe import Danfe
    except ImportError:
        raise FiscalError("Instale as dependências fiscais de requirements.txt para gerar o DANFE.", 503) from None

    # A biblioteca recebe apenas XML já analisado sem DTD. O XML oficial é salvo com seus bytes originais.
    try:
        return bytes(Danfe(xml=ElementTree.tostring(root, encoding="unicode")).output())
    except Exception:
        raise FiscalError("Não foi possível gerar o DANFE a partir do XML autorizado.", 500) from None


def pdf_bytes(xml, model="55"):
    if model not in ("55", "65"):
        raise FiscalError("Modelo de documento não suportado.")
    root, note = _authorized(xml, model)
    signature = root.find(f"{NFE}NFe/{DS}Signature")
    reference = signature.find(f"{DS}SignedInfo/{DS}Reference") if signature is not None else None
    digest = reference.findtext(DS + "DigestValue") if reference is not None else None
    if (not digest or reference.get("URI") != "#NFe" + note["key"]
            or not signature.findtext(DS + "SignatureValue")
            or digest != root.findtext(f"{NFE}protNFe/{NFE}infProt/{NFE}digVal")):
        raise FiscalError("O XML da NF-e precisa conter a assinatura e o protocolo correspondente para baixar o DANFE.")
    if model == "55":
        return _pdf(root, note["key"])
    if root.findtext(f"{NFE}protNFe/{NFE}infProt/{NFE}cStat") not in ("100", "150"):
        raise FiscalError("O DANFE NFC-e exige protocolo de autorização.")
    if not root.findtext(f"{NFE}NFe/{NFE}infNFeSupl/{NFE}qrCode"):
        raise FiscalError("O XML da NFC-e não contém o QR Code necessário para o DANFE.")
    try:
        from brazilfiscalreport.danfce import Danfce
    except ImportError:
        raise FiscalError("Instale as dependências fiscais de requirements.txt para gerar o DANFE NFC-e.", 503) from None
    try:
        return bytes(Danfce(xml=ElementTree.tostring(root, encoding="unicode")).output())
    except Exception:
        raise FiscalError("Não foi possível gerar o DANFE NFC-e a partir do XML autorizado.", 500) from None


def _render(root, key, path):
    pdf = _pdf(root, key)
    try:
        _write(path, pdf)
    except OSError:
        raise FiscalError("Não foi possível salvar o arquivo do DANFE.", 500) from None
    return path


def export_authorized(xml, output_dir):
    root, note = _authorized(xml)
    try:
        directory = Path(output_dir).absolute()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if note["environment"] == "2":
            directory /= "homologacao"
            directory.mkdir(mode=0o700, exist_ok=True)
        xml_path = directory / (note["key"] + "-nfe.xml")
        _write(xml_path, xml, preserve_existing=True)
    except OSError:
        raise FiscalError("Não foi possível salvar o XML autorizado na pasta de saída da NF-e.", 500) from None

    try:
        pdf_path = _render(root, note["key"], xml_path.with_suffix(".pdf"))
    except FiscalError as error:
        return {"xml_path": str(xml_path), "pdf_path": None, "pdf_error": str(error)}
    return {"xml_path": str(xml_path), "pdf_path": str(pdf_path), "pdf_error": None}


def regenerate(xml_path):
    xml_path = Path(xml_path).absolute()
    try:
        with xml_path.open("rb") as file:
            xml = file.read(MAX_XML_BYTES + 1)
    except OSError:
        raise FiscalError("Não foi possível ler o XML autorizado informado.") from None
    root, note = _authorized(xml)
    return _render(root, note["key"], xml_path.with_name(note["key"] + "-nfe.pdf"))


def main():
    parser = argparse.ArgumentParser(description="Gera o DANFE A4 a partir do XML autorizado da NF-e modelo 55.")
    parser.add_argument("xml", type=Path, help="Caminho do XML nfeProc salvo.")
    args = parser.parse_args()
    try:
        print(regenerate(args.xml))
    except FiscalError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
