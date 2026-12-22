---
name: fiscal-nfe-reforma
description: "Orienta alterações e diagnósticos em NFC-e (65), NF-e (55), NFS-e de Montes Claros/MG, consulta DF-e recebida, certificado A1 e transição IBS/CBS da Reforma Tributária de 2027. Use quando o usuário pedir ajustes fiscais, XML, SEFAZ, NT 2026.005, NT 009 ou certificado. Não use para layout de etiquetas, comissões ou OS sem vínculo fiscal."
---

# Fluxo fiscal, DF-e e Reforma Tributária 2027

1. Antes de editar, delegue análise ao subagente `fiscal-nfe` (somente leitura) para checar impacto no leiaute e nos registros existentes.
2. Trabalhe apenas contra **homologação** ou XMLs/bancos fictícios; nunca dispare testes contra produção da SEFAZ.
3. Preserve regras de imutabilidade:
   - Consultas e reenvios de XML já assinado usam o snapshot daquele envio.
   - Alterações em `Produtos → Dados fiscais` valem para novas NFC-e ou correção de rejeições.
   - Impeça vínculo duplicado da mesma chave de 44 dígitos e ambiente em dois registros.
   - Desvincular remove apenas a cópia local; cancelamento fiscal ocorre no emissor.
4. Confira pontos críticos do README:
   - Transição em homologação via `Testar IBS/CBS a partir de` sem alterar retroativamente notas anteriores à data.
   - Diferenciar recolhimento de IBS/CBS no DAS vs regime regular (NT 2026.005 para NF-e/NFC-e e NT 009 para NFS-e/Montes Claros).
   - Revenda interna ICMS-ST: CFOP `5.405`, CSOSN `500`, `CEST`, origem, GTIN e unidade.
   - Pagamento na NFC-e: cartão integrado (`CNPJ` da instituição + código autorização) e Pix dinâmico (`ID EndToEnd`).
   - DF-e recebidas: respeitar bloqueio de 1 hora, preservar avanço de lotes na consulta por chave, distinguir resumo de XML completo.
   - Certificado A1: validar `.pfx`/`.p12`, senha, CNPJ e validade antes de aplicar troca sem reinício; nunca gravar senha fora do cofre do SO.
5. Registre operações fiscais em `security_audit` (UTC) e trate status `iniciada` impedindo reenvio cego.
6. Não invente alíquotas ou códigos tributários: sinalize claramente o que precisa ser validado pela contabilidade.
7. Ao final, liste exatamente o que validar em homologação e chame `revisor` no `git diff`.
