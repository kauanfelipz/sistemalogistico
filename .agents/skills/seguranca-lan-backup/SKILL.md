---
name: seguranca-lan-backup
description: "Orienta mudanças e auditorias em usuários e permissões, sessões, bloqueio após falhas de login, acesso LAN HTTPS/TLS, cofre de senhas do A1, tabela security_audit e backup_loja.py com GnuPG. Use quando mexer em autenticação, rede, segredos, logs de auditoria ou backup/restauração. Não use para regras de negócio de vendas ou layout de OS."
---

# Fluxo de segurança, LAN HTTPS, auditoria e backup

1. Antes de editar qualquer mecanismo de acesso, TLS, cofre ou backup, consulte `seguranca-auditoria` em modo leitura.
2. **Usuários e sessões:**
   - Validar permissões no servidor em todas as rotas restritas (`Finanças e faturamento`, `Fiscal`, `Usuários e permissões`).
   - Desativação de conta e redefinição de senha encerram imediatamente as sessões anteriores.
   - Preservar espera progressiva por usuário e IP após 5 falhas de login.
3. **Rede LAN HTTPS:**
   - Nunca sugerir expor o servidor sem TLS fora de `127.0.0.1`.
   - Certificado web (com SAN contendo IP da rede e `127.0.0.1`) é separado do certificado fiscal A1; chave privada em Linux com permissão `600`.
4. **Cofres de segredos:**
   - Linux: Secret Service (PyGObject + typelib Secret 1). Não silenciar falha de cofre bloqueado nem deixar migração pendente despercebida.
   - Windows: Gerenciador de Credenciais do usuário da loja.
   - Nunca escrever senha do A1, `GEMINI_API_KEY` ou chave TLS em logs, respostas HTTP, `fiscal.json` ou repositório.
5. **Auditoria (`security_audit`):** gravar sempre em UTC com usuário/ação/resultado. Qualquer fluxo que grave `iniciada` precisa exigir conferência antes de permitir nova tentativa.
6. **Backup (`backup_loja.py`):**
   - Ler `loja.sqlite3` e `produtos.db` na mesma transação consistente, verificar integridade SQLite, remover sessões da cópia e incluir `fiscal.json` (sem incluir senha do A1).
   - Em instruções de teste/restauração, usar pasta privada vazia e preservar arquivos atuais antes de substituir.
7. Passe o `git diff` por `seguranca-auditoria` e `revisor` antes de finalizar.
