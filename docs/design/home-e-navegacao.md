# Home e navegação

## Diagnóstico

A navegação anterior agrupava clientes e OS junto de outras tarefas em seções amplas (`public/index.html:17`) e a recepção, com formulário integral, era a entrada inicial (`public/index.html:52`). As rotas por hash e a estrutura de vendas são contratos existentes (`public/app.js`, função `route`).

## Organização

Sete grupos: Início; Atendimento e clientes; Vendas; Estoque; Financeiro; Fiscal; Configurações. O registro de entrada continua em Recepção; as funções de emissão de venda continuam no detalhe da venda. Usuários e rede permanecem ocultos até a inicialização autorizada. A Home apresenta data, ambiente fiscal quando disponível, ações diretas, contagens reais da oficina e ordens recentes com acesso ao detalhe. Sem métricas inventadas.

## Contratos e estados

IDs e eventos dos formulários e modais existentes permanecem; rotas existentes continuam válidas. O resumo e a lista mostram carregamento, vazio e erro com opção de tentar novamente; a tentativa é desabilitada durante a carga. Formulários conservam seus estados de sucesso e envio. Dados dinâmicos são inseridos com os utilitários seguros existentes. O menu destaca a rota atual; em até 900 px, abre por botão com estado acessível e fecha por Escape ou navegação. Tabelas usam rolagem própria.
