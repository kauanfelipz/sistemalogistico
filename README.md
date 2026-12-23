# Sistema de atendimento da loja

Aplicação local para entrada de equipamentos, ordens de serviço, etiquetas e vendas de balcão. Depois de iniciada, funciona sem internet e guarda os dados em SQLite no computador da loja.

## Iniciar no Linux

É necessário ter Python 3.10 ou superior, a base de fusos horários do sistema e um navegador atual. Rode na pasta do projeto:

```bash
python3 loja.py
```

Abra [127.0.0.1:8765](http://127.0.0.1:8765) no navegador e mantenha o programa em execução enquanto estiver usando a loja. Se a porta estiver ocupada, use `python3 loja.py --port 8766` e abra a porta indicada no terminal.

## Usar em outros computadores

No PC da loja, inicie com `python3 loja.py --lan 192.168.1.8/24`, usando o IPv4 e a máscara reais da rede. Abra [127.0.0.1:8765](http://127.0.0.1:8765) nesse PC e clique em **Acesso na rede** para consultar o endereço e o código. Nos outros computadores, abra o endereço indicado e entre com o código. Todos usam os mesmos dados, e a impressão USB sai no computador que roda o sistema.

O acesso usa HTTP na rede privada da loja. Use uma rede confiável, mantenha a porta restrita a essa rede e deixe o computador anfitrião ligado durante o uso. Se o IP do PC mudar, atualize o endereço usado em `--lan`. Para uso apenas no próprio computador, inicie como de costume, sem `--lan`.

## Gerar rascunho do laudo com IA

Na recepção, informe **Equipamento**, **Marca** e **Modelo** conforme disponíveis. Na OS, indique o reparo previsto em **Serviço a realizar**, como “troca do bloco de saída de áudio”. A IA descreve a troca e os testes finais. Se a intervenção ainda estiver em avaliação, escreva o que precisa ser verificado. Anote sintomas relatados ou achados de bancada em **Diagnóstico**. Clique em **Gerar rascunho com IA**, revise o texto, selecione **Usar na OS** e salve a ordem.

A geração usa a API do Gemini e precisa de internet. O servidor lê `GEMINI_API_KEY` do ambiente ou do arquivo `.env` do Messenger Bot. Para usar outro arquivo, passe `--gemini-env CAMINHO`. O modelo padrão é o Gemini 3.5 Flash-Lite. Para escolher outro, passe `--ai-model NOME` ou defina `GEMINI_MODEL` no ambiente. A chave fica no servidor e somente o equipamento, a marca, o modelo e os textos técnicos informados são enviados ao Gemini.

## Cadastro de clientes

Em **Clientes**, cadastre ou edite nome, telefone, CPF/CNPJ e endereço. Use a busca para abrir o cadastro e consultar as OS vinculadas. Na recepção, digite parte do nome e selecione um cliente na lista de sugestões. Para um primeiro atendimento, preencha o nome e salve a entrada para criar o cadastro. Cada OS guarda os dados de contato usados na emissão.

Na primeira atualização, as OS anteriores alimentam o cadastro. A migração agrupa registros com o mesmo nome, telefone e documento quando há telefone ou documento informado. Entradas identificadas apenas pelo nome ficam separadas.

## Operação diária

Em **Vendas → Orçamentos de venda**, crie propostas de produtos com numeração própria, preços cotados e condições de pagamento. Abra um orçamento salvo para editar, imprimir, salvar em PDF pelo navegador ou preparar o envio no WhatsApp. Em uma OS, use **Adicionar do catálogo** em **Peças, produtos e outros serviços**. Incluir produtos em um orçamento registra os valores cotados sem movimentar o estoque.

1. Em **Recepção**, informe o nome, o equipamento e a data. O telefone é opcional. Use as observações para registrar danos físicos e acessórios faltantes.
2. **Salvar entrada e gerar OS** cria a ordem numerada com situação **Recebida** e abre a prévia da etiqueta. A entrada já estará salva mesmo que a impressão seja cancelada ou falhe.
3. Em **Ordens de serviço**, abra a ordem e preencha **Serviço e orçamento**. Descreva o serviço e informe o **Valor do serviço**. Adicione peças ou outros serviços apenas se forem cobrados separadamente. O sistema soma esses valores e mostra o **Valor cheio**, que pode ser dividido no cartão sem juros. Informe também o valor final com desconto no Pix. O diagnóstico e a garantia podem ser preenchidos depois.
4. Em **Produtos e estoque**, cadastre nome, condição, descrição, preço e quantidade. O código interno é opcional. Use **Editar** para ajustar um produto ou corrigir seu saldo. Produtos ativos e estoque são compartilhados com o Messenger Bot.
5. Em **Vendas**, adicione os produtos e informe a forma de pagamento. Ao registrar, o sistema grava a venda e dá baixa no estoque. O histórico mantém os preços e nomes praticados na hora da venda. O registro é para controle interno do balcão.

No carrinho, preencha **Preço unitário** para negociar o preço de um item. Se deixar em branco, vale o preço do catálogo. Também é possível informar um **Desconto na venda (R$)** sobre o total dos itens. Os dois ajustes valem para aquela venda e aparecem no histórico. A comissão é calculada sobre o valor efetivamente vendido após os descontos.

## Comissões de venda

Cadastre os vendedores em **Comissões**. Na venda de balcão, selecione o vendedor e escolha o percentual de cada produto. O padrão é 5% e o especial é 10%. O valor é calculado sobre o subtotal de cada item, arredondado para centavos e lançado ao registrar a venda. Uma venda sem vendedor segue o fluxo normal de estoque.

Em **Comissões → Extrato**, registre pagamentos para abater do saldo. Um pagamento acima do saldo aparece como adiantamento. Para corrigir um pagamento ou uma comissão lançada por engano, selecione **Estornar** e informe o motivo. O estorno altera o saldo e mantém o lançamento visível no extrato. A venda e o estoque correspondentes permanecem registrados.

Use **Quitar e fechar** para registrar o pagamento integral do saldo e fechar o período do vendedor. Registrar manualmente o valor exato também fecha o período. Com saldo já zerado e lançamentos no extrato, **Fechar período** arquiva os lançamentos sem registrar outro pagamento. Depois do fechamento, o saldo e as vendas comissionadas desse vendedor começam do zero no painel. Em **Períodos quitados**, é possível exportar o histórico e estornar a última quitação para corrigi-la.

Em **Recebimentos**, preencha **Descrição** e **Valor a receber (R$)** para lançar um reembolso ou outro crédito, como a participação em um projeto. O lançamento soma ao saldo a pagar do vendedor e aparece no extrato e no PDF. Use **Estornar** para corrigir um lançamento antes de fechar o período.

**Exportar PDF** mostra os produtos vendidos, valores, taxas, comissões, pagamentos e o total a receber no período selecionado. Quando o Linux tem o `wkhtmltopdf` instalado, o arquivo PDF é baixado diretamente. Se o utilitário estiver indisponível, use **Imprimir / Salvar em PDF** na página do relatório.

Para usar o histórico do programa antigo, selecione um CSV da pasta `Vendedores` no formulário **Importar histórico**. Confira o nome do vendedor antes de importar. O sistema traz as comissões e os pagamentos que constam no arquivo e reconhece os lançamentos de uma importação anterior. As vendas históricas aparecem no relatório de comissões e não movimentam o estoque atual.

## Notas fiscais e Reforma Tributária de 2027

- Em **Produtos e estoque → Dados fiscais do produto**, registre NCM, CFOP de referência, CST/CSOSN do ICMS, atividade do Simples Nacional (`cAtivSN`), CST do IBS/CBS e `cClassTrib` quando aplicável. As vendas novas guardam uma cópia dos códigos de cada produto. Confirme o CFOP e a tributação da operação no emissor.
- Na OS, classifique os itens extras como **Peça ou produto** ou **Serviço**. Os itens do catálogo entram como produto e os avulsos antigos aparecem como **A classificar**. A tela **Dados fiscais do serviço principal** mostra os valores brutos por tipo e permite guardar os códigos usados na NFS-e.
### Preparar a emissão em homologação

Na pasta do projeto, instale as dependências no Python que executará a loja. Na primeira configuração, crie a cópia local do modelo.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
test -e dados/fiscal.json || (umask 077 && mkdir -p dados && cp fiscal.exemplo.json dados/fiscal.json)
```

Em `dados/fiscal.json`, mantenha `ambiente` como `homologacao`, informe o caminho absoluto do certificado A1 e preencha os dados do emitente. Para cada tipo de nota que for testar, confira a série e o primeiro número de homologação. Na seção `nfce.produtos`, use os códigos internos dos produtos da venda. Na seção `nfse`, preencha o regime e os tributos do prestador. Para carregar outra configuração, defina `LOJA_FISCAL_CONFIG` com o caminho do arquivo.

No Bash, informe a senha do A1 no terminal e inicie a loja na mesma sessão.

```bash
read -rsp 'Senha do certificado A1: ' LOJA_FISCAL_SENHA && echo
export LOJA_FISCAL_SENHA
.venv/bin/python loja.py
unset LOJA_FISCAL_SENHA
```

- Em **Vendas → Histórico → Detalhes → Notas fiscais da venda**, confira o ambiente e use **Emitir NFC-e** para a venda de balcão.
- Em **Ordens de serviço → Notas fiscais da OS**, salve a OS, confira o valor dos serviços e a data de competência e use **Emitir NFS-e**.
- Se o retorno ficar pendente, use **Consultar envio**. Quando a autorização é confirmada, o XML fica vinculado ao registro.
- Para uma NF-e modelo 55 emitida externamente, use **Vincular XML** e selecione o arquivo com protocolo de autorização. O histórico também aceita XMLs de NFC-e e, na OS, de NFS-e.

Confirme com a contabilidade os códigos aplicáveis e se o IBS/CBS da empresa é recolhido no DAS ou no regime regular. Os leiautes usam grupos diferentes conforme essa opção. Consulte a [NT 2026.005 para NF-e/NFC-e](https://www.nfe.fazenda.gov.br/portal/exibirArquivo.aspx?conteudo=zSgnErINMF8%3D), a [NT 009 para NFS-e](https://www.gov.br/nfse/pt-br/noticias/publicada-a-nota-tecnica-009-da-nfs-e) e as [orientações de Montes Claros](https://financas.montesclaros.mg.gov.br/pagina/nota-fiscal-de-servicos-eletronica-nacional).

## Faturamento da loja

- Em **Equipamentos**, use **Lançar pagamento** na OS e informe o valor acordado. O orçamento preenche o valor inicial para conferência. Selecione **Pago** e informe a data e a forma de pagamento ao receber.
- Em **Produtos e estoque**, informe o **Custo unitário (R$)**. Cada nova venda guarda o custo vigente, e **Produtos vendidos** mostra os valores após descontos, custos, comissões e margem. Vendas anteriores ao cadastro do custo ficam com o custo em aberto no relatório.
- Em **Contas e salários**, use **Cadastrar funcionário** e depois **Nova despesa** para lançar contas ou salários por mês de referência. Para dar baixa, edite a despesa e informe a data de pagamento. As comissões a pagar abrem o extrato do vendedor.
- Selecione **Custo fixo mensal** ao lançar uma conta ou um salário que se repete. O sistema usa o primeiro vencimento como referência e gera as parcelas até o mês atual ao abrir o faturamento. Você pode editar o valor e o vencimento das próximas parcelas ou encerrar a recorrência na lista **Custos fixos mensais**.
- Use **Mês do faturamento** para consultar as vendas e os pagamentos do período. Os totais pendentes abrangem lançamentos de qualquer mês.

## Imprimir a ordem em A4

Depois de salvar, selecione **Ver OS para imprimir**. O documento usa o cabeçalho da Over System Electronics e inclui os dados preenchidos de entrada, laudo, serviços, valores e condições. Na prévia, use **Imprimir / Salvar em PDF**. Selecione o destino **Salvar como PDF** para gerar um arquivo, ou uma impressora A4 para a via em papel. Oculte os cabeçalhos e rodapés do navegador se aparecerem na prévia.

## Enviar orçamento pelo WhatsApp

Salve a OS com o valor do serviço ou itens do orçamento e um telefone com DDD. Clique em **Enviar orçamento pelo WhatsApp** na OS ou na prévia de impressão. A conversa abre no número cadastrado, com a descrição do serviço, o valor cheio e as opções de cartão e Pix preenchidos. Confira a mensagem no WhatsApp e faça o envio. Para incluir o documento em PDF, salve-o pela prévia e anexe o arquivo à conversa.

## Etiqueta térmica

A etiqueta tem nome, número, data e observações. O campo de número pode mostrar a **OS** ou o **telefone**, conforme a escolha na prévia. Informe a largura e a altura reais da etiqueta. O ponto de partida é 58 × 40 mm.

O cabeçalho da etiqueta usa o nome Over System Electronics. O botão **Imprimir no USB** envia a imagem em ESC/POS direto para `/dev/usb/lp0`. Para a CLA58, a aplicação aceita papel de até 58 mm e usa até 48 mm de largura imprimível. O aviso de envio confirma a transferência para a porta, e a saída no papel pode ser conferida na impressora.

A impressão direta requer Pillow e a fonte DejaVu Sans. Se estiverem ausentes, no Ubuntu ou Debian instale com `sudo apt install python3-pil fonts-dejavu-core`. Em um ambiente virtual com Python, use `python -m pip install -r requirements.txt` com a fonte instalada no Linux.

Se o sistema indicar que a porta está indisponível, confira a conexão e as permissões com `ls -l /dev/usb/lp0`. Em rolos com vão entre etiquetas, confira o alinhamento e o avanço na primeira impressão.

Para usar uma fila de impressão configurada no Linux, selecione **Imprimir pelo navegador**. Reimprima pelo botão **Etiqueta** dentro da OS.

## Dados e cópia de segurança

O catálogo compartilhado padrão é `../bot_messenger/database/produtos.db` e precisa estar inicializado pelo Messenger Bot. Se a pasta `bot_messenger` estiver ausente, a loja procura em `../messenger_bot`. Se o bot usar outro arquivo, passe o mesmo caminho em `python3 loja.py --catalog-database /caminho/produtos.db`. Ao reiniciar, o bot precisa manter o catálogo vinculado no modo de diário `DELETE` para que as vendas e baixas de estoque sejam gravadas juntas.

No primeiro acesso, a loja vincula os produtos antigos ao catálogo compartilhado. Produtos com correspondência única por nome passam a usar o preço e estoque do bot. Os produtos exclusivos da loja mantêm preço, estoque e código e entram com condição inicial **Novo**, que pode ser editada no catálogo.

Ordens de serviço, vendas e comissões ficam em `dados/loja.sqlite3`. Para usar outro banco para esses registros, passe `--database /caminho/loja.sqlite3`. Para um backup completo, com a loja e o bot fechados, guarde uma cópia desse arquivo e de `produtos.db`. A integração usa o modo de diário de rollback do SQLite para gravar a venda e baixar o estoque juntos.

O banco guarda os dados da recepção, das vendas e do estoque. No modo de rede, o código de acesso fica em um arquivo `.acesso-rede` ao lado do banco.
