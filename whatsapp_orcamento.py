import re
from urllib.parse import quote

from identidade import COMPLEMENTO_LOJA, NOME_LOJA
from ordem_documento import moeda, payment_options, quantidade, quote_items, total_item


MAX_URL = 6000


def numero_whatsapp(telefone):
    internacional = telefone.strip().startswith(("+", "00"))
    telefone = re.sub(r"[\s().-]", "", telefone)
    if not re.fullmatch(r"\+?[0-9]+", telefone):
        return ""
    numero = telefone.removeprefix("+") if telefone.startswith("+") else telefone[2:] if internacional else telefone
    if not internacional and len(numero) in (10, 11):
        numero = "55" + numero
    if numero.startswith("55"):
        return numero if re.fullmatch(r"55[1-9][1-9][2-9][0-9]{7,8}", numero) else ""
    if internacional and re.fullmatch(r"[1-9][0-9]{7,14}", numero):
        return numero
    return ""


def texto_curto(texto, limite):
    compactado = " ".join(texto.split())
    recorte = compactado[:limite]
    while len(quote(recorte)) > limite * 3:
        recorte = recorte[:-1]
    return recorte if recorte == compactado else recorte[:-1].rstrip() + "…"


def link_orcamento(ordem, emissao, *, venda=False):
    numero = numero_whatsapp(ordem["phone"])
    documento = ordem["document"]
    itens = quote_items(documento)
    if not numero or not itens:
        return ""
    codigo = "OV" if venda else "OS"
    cabecalho = [
        f"Olá, {texto_curto(ordem['customer'], 100)}!",
        f"*Orçamento {codigo} {ordem['id']:05d} · {NOME_LOJA} {COMPLEMENTO_LOJA}*",
        f"Emissão: {emissao}",
    ]
    if not venda:
        equipamento = " · ".join(filter(None, (
            ordem["equipment"], documento.get("brand"), documento.get("model"),
        )))
        cabecalho.insert(2, f"Equipamento: {texto_curto(equipamento, 240)}")
    if ordem.get("work_needed"):
        cabecalho.append(f"Serviço previsto: {texto_curto(ordem['work_needed'], 700)}")
    subtotal = sum(total_item(item) for item in itens)
    desconto = documento.get("discount_cents", 0)
    rodape = []
    if desconto:
        rodape.extend((f"Subtotal: {moeda(subtotal)}", f"Desconto: {moeda(desconto)}"))
    total = subtotal - desconto
    rodape.append(f"*Valor cheio do orçamento: {moeda(total)}*")
    rodape.extend(f"{label}: {value}" for label, value in payment_options(documento, total))
    for campo, rotulo in (("payment_terms", "Outras condições"), ("warranty", "Garantia")):
        if documento.get(campo):
            rodape.append(f"{rotulo}: {texto_curto(documento[campo], 180)}")
    dias = documento.get("quote_days", 0)
    if dias:
        unidade = "dia útil" if dias == 1 else "dias úteis"
        rodape.append(f"Validade: {dias} {unidade} a partir da emissão.")

    prefixo = f"https://wa.me/{numero}?text="
    linhas = []
    complemento = "Consulte o orçamento completo para os demais itens."

    def montar(linhas_itens):
        return prefixo + quote("\n\n".join(map("\n".join, (cabecalho, linhas_itens, rodape))))

    for item in itens:
        unidades = quantidade(item["quantity_milli"])
        servico = texto_curto(item["name"], 145)
        valor = moeda(total_item(item))
        if item["quantity_milli"] != 1000:
            servico += f" ({moeda(item['price_cents'])}/un.)"
        linha = f"• {unidades} × {servico} — {valor}"
        if len(montar([*linhas, linha, complemento])) > MAX_URL:
            linhas.append(complemento)
            break
        linhas.append(linha)
    return montar(linhas)
