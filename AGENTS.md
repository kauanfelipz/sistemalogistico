# AGENTS.md — Sistema de Atendimento da Loja (Over System Electronics)

## Produto e arquitetura
Aplicação local em Python 3.10+ (pt-BR) para recepção, OS, laudos com IA, vendas de balcão,
orçamentos, comissões, entradas de estoque, faturamento, etiquetas térmicas ESC/POS e emissão
fiscal (NFC-e 65, NF-e 55 e NFS-e Montes Claros/MG). Funciona offline após iniciada.

- Servidor principal: `loja.py` (`python3 loja.py` → `http://127.0.0.1:8765`, ou `--port 8766`).
- LAN HTTPS: `./.venv/bin/python loja.py --lan IP/24 --tls-cert servidor.pem --tls-key servidor.key`.
- Bancos SQLite (integrados via **rollback journal**, NÃO trocar para WAL):
  - Loja (OS, vendas, comissões, clientes, usuários, XMLs, `security_audit`): `dados/loja.sqlite3` (ou `--database`).
  - Catálogo compartilhado com o Messenger Bot: `../messenger_bot/database/produtos.db` (ou `--catalog-database`).
- Configuração fiscal: `dados/fiscal.json` (ou `LOJA_FISCAL_CONFIG`).
- Backup cifrado: `backup_loja.py` com GnuPG (lê ambos os bancos na mesma transação, verifica integridade, remove sessões e inclui `fiscal.json`).
- Windows x64: `Instalar-Loja-Windows-x64.exe` / `Loja.exe`, dados em `%LOCALAPPDATA%\OverSystem\Loja\dados`, fila térmica em `LOJA_IMPRESSORA_WINDOWS`, senha do A1 no Gerenciador de Credenciais.
- Linux: senha do A1 no Secret Service (PyGObject + typelib Secret 1), impressão USB direta em `/dev/usb/lp0` (CLA58, 58×40 mm, largura imprimível até 48 mm) com Pillow e `fonts-dejavu-core`; PDF de comissões via `wkhtmltopdf` (com fallback Imprimir/Salvar em PDF).
- Rascunho de laudo com IA: API Gemini (`GEMINI_API_KEY` do ambiente ou `.env` do Messenger Bot / `--gemini-env`, modelo padrão `Gemini 3.5 Flash-Lite`, ajustável por `--ai-model` ou `GEMINI_MODEL`).

## Linhas vermelhas (nunca violar)
1. **Bancos e segredos reais:** nunca altere, apague ou rode migrações/testes sobre `dados/loja.sqlite3`, `produtos.db`, `dados/fiscal.json`, certificados `.pfx`/`.p12`, chaves TLS `.key` ou `.env` reais. Use cópias em pasta temporária.
2. **Rollback journal obrigatório:** nunca altere o journal mode dos bancos SQLite sem ordem explícita; venda + baixa de estoque dependem da transação conjunta entre `loja.sqlite3` e `produtos.db`.
3. **Fiscal em produção:** nunca dispare emissão, consulta DF-e ou cancelamento contra produção da SEFAZ em testes. Respeite o bloqueio de 1 hora na distribuição DF-e. Não invente CFOP, CSOSN, CEST, CST IBS/CBS ou alíquotas — mudanças tributárias exigem confirmação com a contabilidade.
4. **XML e auditoria imutáveis:** nunca sobrescreva XML assinado (consultas/reenvios usam o XML original; correção exige novo envio). Operações registradas em `security_audit` (UTC) com resultado `iniciada` exigem conferência antes de qualquer retry.
5. **Privacidade na IA:** ao chamar Gemini, envie somente equipamento, marca, modelo e textos técnicos informados (nunca CPF/CNPJ, telefone, endereço, segredos ou XMLs).
6. **Segredos no código:** nunca grave senhas do A1, `GEMINI_API_KEY`, chaves TLS ou tokens em código, logs, commits ou arquivos JSON fora dos cofres do SO.

## Regras de domínio que não podem regredir
- **Cancelamento de venda:** exige permissão `Finanças e faturamento`; preserva histórico como cancelada, devolve estoque e estorna comissões abertas; marca como **pendente de revisão** quando há nota de produção vinculada, envio fiscal em andamento em produção ou comissão em período fechado.
- **Comissões:** 5% padrão / 10% especial sobre valor efetivamente vendido após descontos de item e venda, arredondado em centavos. `Estornar` preserva o lançamento no extrato. `Quitar e fechar` / `Fechar período` isolam o período; importação CSV reconhece registros já importados e não movimenta estoque.
- **Entradas de estoque:** saldo só muda após `Confirmar entrada no estoque`. Chave NF-e de 44 dígitos evita duplicidade entre XML, consulta DF-e e lançamento manual. Resumo DF-e permanece pendente até obter XML completo.
- **Usuários e sessões:** permissões aplicadas no servidor a cada requisição; desativação e troca de senha encerram sessões anteriores; espera progressiva após 5 falhas de login por usuário e IP.
- **Impressão e OS:** salvar entrada/OS nunca pode depender do sucesso da impressão da etiqueta; manter fallback pelo navegador.
- **Linux + Windows:** alterações em caminhos, cofre de senhas, variáveis de ambiente e impressão devem preservar compatibilidade nos dois sistemas.

## Fluxo de trabalho e validação
- Antes de edições arriscadas (fiscal, bancos, permissões, backup), consulte o subagente especialista em modo leitura e aprove o menor diff possível.
- Após alterar código Python, inspecione `git diff` e rode a checagem de sintaxe (`./.venv/bin/python -m py_compile loja.py backup_loja.py` ou `python3 -m py_compile` nos arquivos alterados) além da suíte de testes existente no repositório (se houver). Se testar fluxos com banco, use apenas arquivos temporários.
