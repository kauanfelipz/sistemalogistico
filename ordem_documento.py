from html import escape

from identidade import COMPLEMENTO_LOJA, ENDERECO_LOJA, NOME_LOJA

MAX_CARD_INSTALLMENTS = 12


def moeda(centavos):
    reais, centavos = divmod(centavos, 100)
    return f"R$ {reais:,}".replace(",", ".") + f",{centavos:02d}"


def quantidade(milesimos):
    inteira, fracao = divmod(milesimos, 1000)
    return f"{inteira},{fracao:03d}".rstrip("0") if fracao else str(inteira)


def total_item(item):
    return (item["quantity_milli"] * item["price_cents"] + 500) // 1000


def quote_items(documento):
    itens = documento.get("items", [])
    preco = documento.get("service_price_cents")
    if preco is None:
        return itens
    return [{"name": "Serviço principal", "quantity_milli": 1000, "price_cents": preco}, *itens]


def payment_options(documento, total):
    options = []
    installments = documento.get("card_installments", 0)
    if installments and total > 0:
        amount, remainder = divmod(total, installments)
        split = f"{installments - remainder}x de {moeda(amount)}"
        if remainder:
            split += f" + {remainder}x de {moeda(amount + 1)}"
        options.append(("Cartão", f"Até {installments}x sem juros ({split})."))
    pix = documento.get("pix_price_cents")
    if pix is not None and quote_items(documento):
        info = f"{moeda(pix)} à vista"
        if pix < total:
            info += f" ({moeda(total - pix)} de desconto)"
        options.append(("Pix", info + "."))
    return options


def campo(rotulo, valor, *, largo=False):
    if not valor:
        return ""
    classe = ' class="wide"' if largo else ''
    return f"<div{classe}><dt>{rotulo}</dt><dd>{escape(valor)}</dd></div>"


def texto(rotulo, valor):
    if not valor:
        return ""
    return f"<div class='text-block'><h3>{rotulo}</h3><p>{escape(valor)}</p></div>"


def composicao(documento, titulo="Serviços e componentes"):
    itens = quote_items(documento)
    if not itens:
        return ""
    linhas = []
    subtotal = 0
    for item in itens:
        valor = total_item(item)
        subtotal += valor
        linhas.append(f"""<tr>
        <td>{escape(item["name"])}</td><td>{quantidade(item["quantity_milli"])}</td>
        <td>{moeda(item["price_cents"])}</td><td>{moeda(valor)}</td></tr>""")
    desconto = documento.get("discount_cents", 0)
    resumo = ""
    if desconto:
        resumo = f"<div><dt>Subtotal</dt><dd>{moeda(subtotal)}</dd></div>"
        resumo += f"<div><dt>Desconto</dt><dd>- {moeda(desconto)}</dd></div>"
    return f"""<section>
      <h2>{titulo}</h2>
      <table>
        <thead><tr><th scope="col">Descrição</th><th scope="col">Qtd.</th>
          <th scope="col">Unitário</th><th scope="col">Total</th></tr></thead>
        <tbody>{"".join(linhas)}</tbody>
      </table>
      <dl class="totals">{resumo}
        <div class="grand-total"><dt>Valor cheio do orçamento</dt><dd>{moeda(subtotal - desconto)}</dd></div>
      </dl>
    </section>"""


def render_conditions(documento):
    total = sum(total_item(item) for item in quote_items(documento)) - documento.get("discount_cents", 0)
    condicoes = (
        "".join(texto(label, value) for label, value in payment_options(documento, total))
        + texto("Condições de pagamento", documento.get("payment_terms"))
        + texto("Garantia", documento.get("warranty"))
        + texto("Observações finais", documento.get("notes"))
    )
    dias = documento.get("quote_days", 0)
    if dias:
        unidade = "dia útil" if dias == 1 else "dias úteis"
        condicoes += texto("Validade do orçamento", f"{dias} {unidade} a partir da emissão.")
    return f"<section><h2>Condições</h2>{condicoes}</section>" if condicoes else ""


def render_document(ordem, emissao):
    entrada = "/".join(reversed(ordem["received_on"].split("-")))
    documento = ordem["document"]
    veiculo = documento.get("kind") == "vehicle"
    equipamento = (
        campo("Veículo" if veiculo else "Equipamento", ordem["equipment"])
        + campo("Placa" if veiculo else "Marca", documento.get("plate" if veiculo else "brand"))
        + campo("Modelo", documento.get("model"))
        + campo("Data de entrada", entrada)
    )
    laudo = texto("Diagnóstico", documento.get("diagnosis")) + texto("Serviço a realizar", ordem["work_needed"])
    identification = f"""<section>
      <h2>Entrada e identificação</h2>
      <dl class="facts">{equipamento}</dl>
      {texto("Observações de entrada", ordem["condition_notes"])}
    </section>"""
    if laudo:
        identification += f"<section><h2>Laudo técnico</h2>{laudo}</section>"
    return render_quote_page(ordem, emissao, identification=identification)


def render_sales_quote(quote, emissao):
    return render_quote_page(quote, emissao, venda=True)


def render_quote_page(entry, emissao, *, identification="", venda=False):
    identifier = entry["id"]
    numero = f"{identifier:05d}"
    documento = entry["document"]
    title = "Orçamento de venda" if venda else "Ordem de serviço"
    code = "OV" if venda else "OS"
    back = f"/#vendas/orcamentos/{identifier}" if venda else f"/#ordens/{identifier}"
    back_label = "Voltar ao orçamento" if venda else "Voltar à OS"
    path = "/orcamentos-venda" if venda else "/os"
    status = "" if venda else f"<p>{escape(entry['stage'])}</p>"
    cliente = (
        campo("Nome", entry["customer"])
        + campo("Telefone", entry["phone"])
        + campo("CPF/CNPJ", documento.get("customer_doc"))
        + campo("Endereço", documento.get("address"), largo=True)
    )
    whatsapp = ""
    if entry.get("quote_whatsapp") == "available":
        whatsapp = f"""<a href="{path}/{identifier}/whatsapp" target="_blank" rel="noopener noreferrer">
          Enviar orçamento pelo WhatsApp</a>"""
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{code} {numero} | {NOME_LOJA} {COMPLEMENTO_LOJA}</title>
  <link rel="stylesheet" href="/ordem.css">
  <script src="/ordem.js" defer></script>
</head>
<body>
  <nav class="toolbar" aria-label="Documento">
    <a href="{back}">{back_label}</a>
    <div class="toolbar-actions">{whatsapp}<button type="button" id="print-order">Imprimir / Salvar em PDF</button></div>
  </nav>
  <main class="paper">
    <header class="letterhead">
      <div>
        <p class="brand">{NOME_LOJA} <span>{COMPLEMENTO_LOJA}</span></p>
        <p class="address">{ENDERECO_LOJA}</p>
      </div>
      <dl class="metadata">
        <div><dt>{code}</dt><dd>{numero}</dd></div>
        <div><dt>Emissão</dt><dd>{emissao}</dd></div>
      </dl>
    </header>
    <div class="document-title">
      <h1>{title}</h1>
      {status}
    </div>
    <section>
      <h2>Cliente</h2>
      <dl class="facts">{cliente}</dl>
    </section>
    {identification}
    {composicao(documento, "Produtos" if venda else "Serviços e componentes")}
    {render_conditions(documento)}
    <footer class="signature">Assinatura {NOME_LOJA} {COMPLEMENTO_LOJA}</footer>
  </main>
</body>
</html>"""
