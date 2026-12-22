---
name: estoque-vendas-comissoes
description: "Guia mudanças em produtos e catálogo compartilhado com o Messenger Bot, entradas de estoque por XML ou manuais, orçamentos, vendas de balcão, cancelamentos, comissões, recebimentos e faturamento/custos fixos. Use quando alterar saldo, preço negociado, desconto, margem ou fechamento de vendedor. Não use para leiaute XML SEFAZ nem impressão térmica."
---

# Fluxo de estoque, vendas, comissões e faturamento

1. Antes de alterar código de banco ou financeiro, consulte `backend-dados` em modo leitura.
2. Mantenha o modo **rollback journal** nos dois bancos (`dados/loja.sqlite3` e `produtos.db`) para garantir transação conjunta entre venda e baixa de estoque.
3. Valide regras de negócio obrigatórias:
   - **Orçamento e OS:** incluir produto em orçamento não movimenta estoque.
   - **Venda:** histórico preserva nome, preço negociado e custo unitário vigentes na hora da venda; desconto de item e desconto geral reduzem a base da comissão.
   - **Cancelamento:** exige permissão `Finanças e faturamento`, mantém registro como cancelado, devolve itens ao estoque e estorna comissões abertas; deixa **pendente de revisão** se houver nota de produção, envio fiscal em andamento em produção ou comissão em período fechado.
   - **Comissões:** 5% padrão / 10% especial, arredondado para centavos; pagamento acima do saldo vira adiantamento; `Estornar` mantém lançamento visível; `Quitar e fechar` / `Fechar período` / estorno da última quitação preservam integridade; importação de CSV da pasta `Vendedores` é idempotente e não mexe em estoque.
   - **Entradas de estoque:** saldo só muda ao executar `Confirmar entrada no estoque`. Chave de 44 dígitos evita duplicidade entre XML, DF-e e lançamento manual. Sugestão de custo vem do valor líquido pós-desconto / quantidade comercial (alertar para caixas/frete).
   - **Faturamento:** `Valor após comissão` e `Margem` (apenas unidades com custo registrado); custos fixos mensais geram parcelas até o mês atual sem duplicar.
4. Teste exclusivamente em cópias temporárias dos dois bancos (inclua venda com desconto, cancelamento normal, cancelamento pendente de revisão, entrada com chave duplicada e fechamento/estorno de comissão).
5. Confira registro em `security_audit` para entradas de estoque e passe o `git diff` pelo `revisor`.
