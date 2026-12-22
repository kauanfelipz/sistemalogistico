---
name: compatibilidade-windows-linux
description: "Verifica compatibilidade cruzada entre Ubuntu/Linux e Windows x64 empacotado (Loja.exe / Instalar-Loja-Windows-x64.exe) em caminhos, encoding, variáveis de ambiente, cofre de senhas e impressão térmica. Use sempre que alterar I/O de arquivos, CLI, inicialização, dependências ou variáveis de ambiente. Não use para ajustes puramente visuais em CSS."
---

# Checklist de compatibilidade Linux e Windows x64

1. **Caminhos e dados:**
   - Usar `pathlib` / `os.path` sem assumir `/` nem caminhos fixos `/home/...`.
   - Lembrar que no Windows x64 os dados ficam em `%LOCALAPPDATA%\OverSystem\Loja\dados` (fora da pasta do programa em `%LOCALAPPDATA%\Programs\OverSystemLoja\Loja.exe`).
   - Preservar argumentos `--abrir`, `--catalog-database`, `--database`, `--port`, `--lan`, `--tls-cert`, `--tls-key`, `--gemini-env` e `--ai-model`.
   - Preservar vínculo absoluto com `produtos.db` e alertar quando migrar bancos Linux → Windows.
2. **Variáveis de ambiente:** checar impacto em `LOJA_IMPRESSORA_WINDOWS`, `LOJA_FISCAL_CONFIG`, `LOJA_FISCAL_SENHA`, `GEMINI_API_KEY` e `GEMINI_MODEL`.
3. **Encoding e datas:** forçar UTF-8 explícito ao ler/gravar JSON, CSV, XML e logs; respeitar fusos horários do sistema e manter UTC em `security_audit`.
4. **Recursos específicos do SO:**
   - Cofre do A1: manter caminhos limpos para Secret Service (Linux) e Gerenciador de Credenciais (Windows).
   - Impressão térmica: `/dev/usb/lp0` (Linux) vs `LOJA_IMPRESSORA_WINDOWS` (Windows) + fallback pelo navegador.
   - PDF de comissões: `wkhtmltopdf` opcional com fallback de impressão do navegador.
5. **Dependências:** não adicionar bibliotecas pesadas/nativas sem avisar o impacto no `requirements.txt` e no instalador Windows x64.
6. Finalize rodando o `revisor` focado no `git diff` e documente qualquer passo que exija teste manual no Windows.
