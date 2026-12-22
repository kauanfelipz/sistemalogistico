---
name: auditar-mudanca-loja
description: "Executa a conferência final de qualquer mudança no Sistema da Loja antes do commit (sintaxe, git diff, bancos temporários, impacto fiscal/segurança/Windows e revisão com subagentes). Use quando o usuário pedir para validar, revisar ou fechar uma alteração ou entrega. Não use para criar funcionalidades novas."
---

# Fechamento e auditoria pré-commit

1. Confira `git status` e `git diff --stat`: garanta que nenhum banco real (`dados/loja.sqlite3`, `produtos.db`), `dados/fiscal.json`, certificado `.pfx`/`.p12`, chave `.key` ou `.env` entrou nas mudanças.
2. Rode checagem de sintaxe Python nos arquivos alterados (`./.venv/bin/python -m py_compile ...` ou `python3 -m py_compile ...`) e execute a suíte automatizada existente no repositório, se houver — usando apenas dados temporários/mockados e nunca produção SEFAZ.
3. Acione o subagente `revisor` no `git diff`. Conforme a área afetada, acione em paralelo:
   - Fiscal / DF-e / A1 / Reforma 2027 → `fiscal-nfe`
   - SQLite / estoque / vendas / comissões / backup → `backend-dados`
   - Login / permissões / TLS / cofre / `security_audit` → `seguranca-auditoria`
4. Verifique se há pendência de teste manual (ex.: emissão em homologação, impressão física na CLA58, build Windows x64 ou restauração GnuPG).
5. Reporte de forma direta: o que passou, riscos restantes por severidade e se está seguro para `git commit`.
