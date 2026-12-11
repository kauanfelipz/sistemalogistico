import os
import subprocess
from datetime import datetime
from html import escape
from pathlib import Path

from identidade import COMPLEMENTO_LOJA, ENDERECO_LOJA, NOME_LOJA
from ordem_documento import moeda


ESTILO = (Path(__file__).resolve().parent / "public" / "comissoes-pdf.css").read_text(encoding="utf-8")


def data_local(valor):
    return datetime.fromisoformat(valor).strftime("%d/%m/%Y %H:%M")


def descrever_lancamento(lancamento):
    titulo = escape(lancamento["description"])
    detalhes = []
    if lancamento["sale_id"]:
        detalhes.append(f"Venda {lancamento['sale_id']}")
        detalhes.append(f"Quantidade {lancamento['quantity']}")
    elif lancamento["rate"]:
        detalhes.append("Histórico antigo")
    if lancamento["voided_at"]:
        detalhes.append("Estornado: " + escape(lancamento["void_reason"]))
    corpo = f"<strong>{titulo}</strong>"
    if detalhes:
        corpo += f"<small>{' · '.join(detalhes)}</small>"
    return corpo


def render_report(extrato, emissao, *, for_pdf=False):
    periodo = extrato["period"]
    vendedor = escape(extrato["name"])
    titulo = "Comissões do período"
    if periodo:
        situacao = f"Período quitado em {data_local(periodo['closed_at'])}"
    else:
        situacao = "Período em aberto"
    vendas = []
    pagamentos = []
    reembolsos = []
    vendido = gerado = pago = reembolsavel = 0
    for entry in extrato["entries"]:
        descricao = descrever_lancamento(entry)
        linha = "<tr class='voided'>" if entry["voided_at"] else "<tr>"
        data = data_local(entry["recorded_at"])
        if entry["rate"]:
            valor = moeda(entry["sale_cents"])
            comissao = moeda(entry["amount_cents"])
            vendas.append(f"""{linha}<td>{descricao}</td><td>{data}</td>
                <td>{valor}</td><td>{entry['rate']}%</td><td>{comissao}</td></tr>""")
            if not entry["voided_at"]:
                vendido += entry["sale_cents"]
                gerado += entry["amount_cents"]
        elif entry["is_reimbursement"]:
            reembolsos.append(f"""{linha}<td>{descricao}</td><td>{data}</td>
                <td>{moeda(entry['amount_cents'])}</td></tr>""")
            if not entry["voided_at"]:
                reembolsavel += entry["amount_cents"]
        else:
            pagamentos.append(f"""{linha}<td>{descricao}</td><td>{data}</td>
                <td>{moeda(-entry['amount_cents'])}</td></tr>""")
            if not entry["voided_at"]:
                pago -= entry["amount_cents"]

    vendas_html = "".join(vendas) or '<tr><td colspan="5">Nenhuma venda neste período.</td></tr>'
    pagamentos_html = ""
    if pagamentos:
        pagamentos_html = f"""<section><h2>Pagamentos registrados</h2>
          <table><thead><tr><th scope="col">Pagamento</th><th scope="col">Data</th>
          <th scope="col">Valor</th></tr></thead><tbody>{"".join(pagamentos)}</tbody></table></section>"""
    resumo = (
        ("Vendas comissionadas", moeda(vendido)), ("Comissão gerada", moeda(gerado)),
        ("Recebimentos avulsos", moeda(reembolsavel)), ("Pago", moeda(pago)),
        ("A receber", moeda(max(gerado + reembolsavel - pago, 0))),
    )
    reembolsos_html = ""
    if reembolsos:
        reembolsos_html = f"""<section><h2>Recebimentos avulsos</h2>
          <table><thead><tr><th scope="col">Descrição</th><th scope="col">Data</th>
          <th scope="col">Valor</th></tr></thead><tbody>{"".join(reembolsos)}</tbody></table></section>"""
    valores = "".join(f"<td><span>{nome}</span><strong>{valor}</strong></td>" for nome, valor in resumo)
    adiantamento = ""
    if pago > gerado + reembolsavel:
        adiantamento = f"<p>Adiantamento: {moeda(pago - gerado - reembolsavel)}</p>"
    script = "" if for_pdf else '<script src="/ordem.js" defer></script>'
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{titulo} | {vendedor}</title>
  <style>{ESTILO}</style>
  {script}
</head>
<body class="{'pdf' if for_pdf else ''}">
  <nav class="toolbar" aria-label="Documento">
    <a href="/#comissoes/{extrato['id']}">Voltar ao extrato</a>
    <button type="button" id="print-order">Imprimir / Salvar em PDF</button>
  </nav>
  <main class="paper">
    <header class="letterhead">
      <p class="brand">{NOME_LOJA} <span>{COMPLEMENTO_LOJA}</span></p>
      <p class="address">{ENDERECO_LOJA}</p>
    </header>
    <h1>{titulo}</h1>
    <div class="report-meta">
      <strong>{vendedor}</strong>
      <p>{situacao} · Emitido em {emissao}</p>
    </div>
    <table class="summary" aria-label="Resumo do período"><tbody><tr>{valores}</tr></tbody></table>
    {adiantamento}
    <section>
      <h2>Produtos vendidos</h2>
      <table><thead><tr><th scope="col">Produto</th><th scope="col">Data</th><th scope="col">Valor da venda</th>
        <th scope="col">Taxa</th><th scope="col">Comissão</th></tr></thead><tbody>{vendas_html}</tbody></table>
    </section>
    {reembolsos_html}
    {pagamentos_html}
  </main>
</body>
</html>"""


def download_pdf(html):
    try:
        result = subprocess.run(
            ["wkhtmltopdf", "--quiet", "--encoding", "UTF-8", "--page-size", "A4",
             "--margin-top", "12mm", "--margin-bottom", "14mm", "--margin-left", "14mm",
             "--margin-right", "14mm", "--disable-javascript", "--disable-local-file-access", "-", "-"],
            input=html.encode(), capture_output=True, timeout=20, check=True,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.stdout.startswith(b"%PDF-") else None
