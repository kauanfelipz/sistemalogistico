---
name: os-clientes-ia-impressao
description: "Conduz ajustes em recepção, ordens de serviço, cadastro e migração de clientes, rascunho de laudo com IA Gemini, orçamento via WhatsApp, impressão A4 e etiquetas térmicas ESC/POS (CLA58). Use quando mexer em OS, clientes, Gemini ou impressão. Não use para regras fiscais da SEFAZ nem comissões."
---

# Fluxo de OS, clientes, laudo com IA e impressão

1. **Resiliência da recepção/OS:** salvar entrada e gerar OS nunca pode falhar ou reverter por erro de impressão da etiqueta. A etiqueta pode ser reimpressa depois dentro da OS.
2. **Clientes e histórico:** cada OS mantém snapshot dos dados de contato usados na emissão. Na migração/agrupamento, só agrupar registros com telefone ou CPF/CNPJ informado; entradas apenas por nome permanecem separadas.
3. **Orçamento e valores:** somar `Valor do serviço` + peças/outros serviços (`Peça ou produto` vs `Serviço`; legado como `A classificar`), mantendo `Valor cheio` (cartão) e valor com desconto no Pix.
4. **Rascunho de laudo com IA (Gemini):**
   - Ler `GEMINI_API_KEY` do ambiente ou `.env` (`--gemini-env`), respeitar `--ai-model` e `GEMINI_MODEL` (padrão `Gemini 3.5 Flash-Lite`).
   - Enviar exclusivamente equipamento, marca, modelo e textos técnicos informados (sem dados pessoais do cliente).
   - Manter revisão humana explícita (`Usar na OS`) e funcionamento offline da loja quando não houver internet.
5. **WhatsApp e A4:** validar telefone com DDD na prévia do WhatsApp sem disparar envio automático; manter layout A4 Over System Electronics compatível com `Imprimir / Salvar em PDF`.
6. **Etiqueta térmica ESC/POS:** respeitar dimensões configuráveis (padrão `58 × 40 mm`), largura imprimível máxima de `48 mm` (CLA58), `/dev/usb/lp0` no Linux (Pillow + `fonts-dejavu-core`), `LOJA_IMPRESSORA_WINDOWS` no Windows e fallback `Imprimir pelo navegador`.
7. Valide sintaxe Python e revise o `git diff` com o subagente `revisor`.
