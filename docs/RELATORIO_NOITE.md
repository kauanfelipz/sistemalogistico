# Relatório — Home e navegação

- Antes: a recepção abria com formulário completo e fila; os menus agrupavam funções distintas em categorias amplas. Depois: Início reúne resumo e trabalho imediato; o formulário continua em Atendimento e clientes → Recepção. A navegação organiza Vendas, Estoque, Financeiro, Fiscal e Configurações em grupos próprios, preservando acesso conforme permissões.
- Código: `public/index.html`, `public/style.css`, `public/app.js`. Especificação: `docs/design/DESIGN.md` e `docs/design/home-e-navegacao.md`. Commit da interface: `449cb04`.
- Validação: 41 testes `unittest` aprovados; `py_compile`, `node --check` e `git diff --check` aprovados. `scripts/check.sh` e pytest não estão disponíveis. Designer revisou e confirmou correções do indicador fiscal e grupos vazios; cibersec não apontou achados de segurança na revisão.
- Conferência visual pendente: abrir em 1440×900, 1280×720 e 768 px; conferir menu e foco por teclado, ausência de rolagem horizontal, estados de carregamento/erro, acesso por perfil e aviso de homologação. Não foi realizado preview em navegador nesta execução.
