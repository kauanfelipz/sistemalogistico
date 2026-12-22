# Sistema de atendimento da loja

Aplicação local para entrada de equipamentos, ordens de serviço, etiquetas e vendas de balcão. Depois de iniciada, funciona sem internet e guarda os dados em SQLite no computador da loja.

## Instalar no Windows de 64 bits

Abra **Instalar-Loja-Windows-x64.exe** e, ao terminar, escolha **Abrir a loja agora**. Nas próximas vezes, use **Sistema da Loja** no menu Iniciar ou na área de trabalho. O programa inicia o servidor no computador e abre o navegador. Mantenha a janela da loja aberta durante o uso. No primeiro acesso, crie o administrador.

A instalação é por usuário e inclui o Python e as dependências. Uma instalação nova cria um catálogo vazio. Os bancos de vendas e estoque e a configuração fiscal ficam em `%LOCALAPPDATA%\OverSystem\Loja\dados`, fora da pasta do programa. Use sempre o mesmo usuário do Windows para operar a loja. Em **Fiscal**, configure o emitente e envie o A1 original. A senha fica no Gerenciador de Credenciais desse usuário.

Para usar um catálogo existente do Messenger Bot desde o primeiro acesso, execute `"%LOCALAPPDATA%\Programs\OverSystemLoja\Loja.exe" --abrir --catalog-database "C:\caminho\produtos.db"` no Prompt de Comando e use esses argumentos também no atalho. O estoque e as vendas da instalação Linux exigem migração dos dois bancos antes de operar com dados reais. Para etiquetas, configure a variável de usuário `LOJA_IMPRESSORA_WINDOWS` com o nome da fila da impressora térmica compatível com ESC/POS e reabra a loja. Para usar outras estações, configure o HTTPS como descrito em **Usar em outros computadores**.

## Iniciar no Linux

É necessário ter Python 3.10 ou superior, a base de fusos horários do sistema e um navegador atual. Rode na pasta do projeto:

```bash
python3 loja.py
```

Abra [127.0.0.1:8765](http://127.0.0.1:8765) no navegador e mantenha o programa em execução enquanto estiver usando a loja. Se a porta estiver ocupada, use `python3 loja.py --port 8766` e abra a porta indicada no terminal.

## Usuários e permissões

No primeiro acesso pelo endereço local do computador que roda a loja, crie o administrador. Em **Usuários e permissões**, cadastre cada funcionário com uma senha individual. Contas novas podem atender clientes, trabalhar em OS, produtos e vendas. Selecione o usuário, marque os setores adicionais e clique em **Salvar permissões**. A alteração vale na próxima solicitação. Recarregue a página do funcionário para atualizar os menus.

Para cancelar uma venda, abra **Vendas → Histórico → Detalhes → Cancelar venda**, informe o motivo e confirme. É preciso ter acesso a **Finanças e faturamento**. A venda permanece no histórico como cancelada, os itens voltam ao estoque e as comissões em aberto são estornadas. O sistema deixa a venda pendente de revisão quando há nota de produção vinculada, envio fiscal em andamento em produção ou comissão em período fechado. A devolução de pagamentos é feita pelo meio usado na venda.

## Usar em outros computadores

Use um certificado TLS próprio para o servidor web, emitido por uma autoridade confiável nos computadores da loja, com o IP da rede e 127.0.0.1 nos nomes alternativos (SAN). Mantenha a chave privada no servidor, com permissão 600. O A1 fiscal tem outra finalidade.

```bash
./.venv/bin/python loja.py --lan 192.168.1.8/24 --tls-cert servidor.pem --tls-key servidor.key
```

Substitua o IP e os caminhos pelos da instalação. No servidor, abra **https://127.0.0.1:8765**. Nos demais computadores, use o endereço HTTPS indicado em **Acesso na rede**. Se o navegador alertar sobre o certificado, confira o endereço e a autoridade instalada antes de entrar. Para usar apenas o computador da loja, o comando local da primeira seção continua válido.

O administrador pode desativar ou reativar funcionários, redefinir suas senhas e encerrar sessões em **Usuários e permissões**. Desativação e troca de senha encerram as sessões anteriores. Após cinco falhas de login, o sistema aplica espera progressiva por usuário e IP.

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

## Entrada de produtos de fornecedores

Em **Entradas de estoque**, use **Consultar NF-e recebidas** com o CNPJ e o certificado A1 configurados, ou **Importar XML do fornecedor** se tiver o arquivo completo. Cada consulta lê um lote e grava o último NSU. As entradas de estoque consultam o Ambiente Nacional de produção. Para manter as entradas em produção com a emissão em homologação, defina `"dfe": {"ambiente": "producao"}` no arquivo de configuração fiscal. Sem esse campo, vale o ambiente de emissão. A UF do autor vem de `emitente.uf` e assume MG nos cadastros antigos. Quando a SEFAZ retorna 137 ou 656, ou o lote chega ao último NSU, aguarde a hora indicada pela loja. [Nota Técnica da distribuição NF-e](https://www.nfe.fazenda.gov.br/portaL/exibirArquivo.aspx?AspxAutoDetectCookieSupport=1&conteudo=uWO2d%2FgTuWg%3D)

Para localizar uma NF-e específica, cole a chave de 44 dígitos do DANFE em **Chave de acesso da NF-e** e clique em **Consultar pela chave**. A tela informa o código devolvido pela SEFAZ e guarda o resultado da última consulta. A consulta por chave preserva o avanço da busca em lotes. As notas de saída próprias são localizadas nos XMLs vinculados no histórico fiscal.

Quando a linha mostra **Somente resumo**, **Registrar Ciência da Operação** pede uma confirmação antes de enviar o evento fiscal. Aguarde a hora indicada e use **Consultar XML** para buscar o documento. Se o CNPJ estiver autorizado a baixar o XML de terceiros, a consulta pela chave oferece o download sem lançar uma entrada de estoque.

Para XML importado ou de origem antiga, clique em **Verificar na SEFAZ**. O recebimento vinculado à NF-e usa os itens do XML completo retornado pelo serviço. Enquanto só houver resumo, o arquivo permanece pendente. Selecione **Conferir itens**, associe cada item de estoque a um produto do catálogo ou cadastre um produto novo e confirme as quantidades recebidas. O custo sugerido pelo XML considera o valor do item após o desconto, dividido pela quantidade comercial. Confira o custo por unidade de estoque, especialmente se a mercadoria vier em caixas ou com frete. Para um produto já cadastrado, você pode usar o custo informado nas próximas vendas. Um produto novo precisa de preço de venda para entrar no catálogo compartilhado. O saldo só muda depois de **Confirmar entrada no estoque**.

Use **Lançar manualmente** para informar o fornecedor, a data e os produtos sem importar o XML. Se tiver a chave da NF-e, informe-a também para evitar que a mesma compra seja lançada de novo pelo XML ou pela consulta. A lista **Entradas lançadas** mantém o registro dos produtos, das quantidades e dos custos informados.

## Notas fiscais e Reforma Tributária de 2027

### Configuração inicial pela tela

No próprio computador da loja, entre como administrador e abra **Fiscal → Configurar emissão**. Preencha o CNPJ, a razão social e o ambiente. Em **NFC-e de vendas** e **NFS-e de serviços**, preencha as séries, a numeração e os parâmetros dos tipos de nota que a loja usa. Os dados de produto e as alíquotas mensais da NFC-e também ficam nessa tela. Use os dados fornecidos pela contabilidade e comece pela homologação. Ao salvar o cadastro, envie o certificado A1 pela mesma tela.

O programa salva a configuração em `dados/fiscal.json` ou no caminho indicado por `LOJA_FISCAL_CONFIG`. Se já houver configuração, a tela carrega os dados ao abrir. Se já houver certificado configurado pelo campo `certificado` e pela variável `LOJA_FISCAL_SENHA`, ele continua em uso para o mesmo emitente até o envio de outro certificado pela tela.

Em **Transição no ambiente de teste**, preencha **Testar IBS/CBS a partir de** para programar a troca em homologação. Por exemplo, com **31/12/2026**, a NFC-e e a NFS-e de teste saem sem os grupos de IBS/CBS até 30/12. As novas notas de teste geradas desde 31/12 usam o leiaute e os parâmetros de IBS/CBS configurados. Antes da virada, cadastre os códigos nos produtos e nas OS, as alíquotas mensais da NFC-e e o leiaute aplicável à NFS-e.

### Atualizar o certificado digital A1

No computador que executa a loja, abra o sistema pelo endereço local com um usuário que tenha permissão fiscal. Vá a **Fiscal**, selecione o arquivo renovado `.pfx` ou `.p12`, digite a senha e clique em **Salvar certificado**. A tela mostra a razão social, o CNPJ do emitente, o ambiente de emissão e a validade do certificado. O programa valida o arquivo, a senha, o CNPJ e as datas antes de aplicar a troca. O certificado passa a valer no sistema para as próximas emissões e consultas de NFC-e e NFS-e sem reiniciar.

O envio pela tela usa o cofre de senhas do desktop Linux (Secret Service, Python do sistema com PyGObject e typelib Secret 1). Inicie a loja na sessão Linux do operador com o cofre desbloqueado. O arquivo local guarda o PFX e a referência ao segredo. Na inicialização, certificados antigos são migrados após confirmar a leitura da senha no cofre. Se o terminal indicar migração pendente, desbloqueie o cofre e reinicie. Cópias antigas podem conter a senha. Para recuperação em outro computador, mantenha o A1 original e sua senha sob guarda separada.

### Emitir e consultar notas

- Em **Fiscal → Histórico de transações**, use a busca e os filtros de tipo de nota e mês para encontrar vendas e ordens de serviço. **Abrir NFC-e** ou **Abrir NFS-e** leva aos controles de emissão, consulta e XML do registro. A situação acompanha o ambiente fiscal selecionado. Para serviços, o histórico mostra o valor bruto lançado na OS, e o valor final é confirmado na hora de emitir.
- Em **Produtos e estoque → Dados fiscais do produto**, registre NCM, CFOP de referência, CST/CSOSN do ICMS, atividade do Simples Nacional (`cAtivSN`), CST do IBS/CBS e `cClassTrib` quando aplicável. As vendas novas guardam uma cópia dos códigos de cada produto. Confirme o CFOP e a tributação da operação no emissor.
- Na OS, classifique os itens extras como **Peça ou produto** ou **Serviço**. Os itens do catálogo entram como produto e os avulsos antigos aparecem como **A classificar**. A tela **Dados fiscais do serviço principal** mostra os valores brutos por tipo e permite guardar os códigos usados na NFS-e.
- Em **Vendas → Histórico → Detalhes → Notas fiscais da venda**, use **Emitir NFC-e** para o cupom de balcão. Para emitir NF-e de mercadoria, preencha o destinatário e os dados da operação e use **Emitir NF-e 55 e baixar DANFE**. A loja monta e assina o XML da venda, pede confirmação do ambiente e baixa o DANFE A4 após a autorização. **Importar XML assinado** transmite uma NF-e preparada fora da loja. Use **Vincular XML** para uma nota já autorizada e baixe o DANFE pelo histórico.
- Alterações em **Produtos → Dados fiscais** são aplicadas às vendas já registradas ao montar uma nova NFC-e ou corrigir um envio rejeitado. Reabra a venda para conferir os códigos atuais. Consultas e reenvios de um XML já assinado usam os dados daquele envio.
- Para revenda interna ao consumidor final com ICMS-ST já recolhido, a NFC-e aceita CFOP 5.405 com CSOSN 500. Informe também o CEST no perfil do produto em **Fiscal → Configurar emissão → NFC-e de vendas**, junto com origem, GTIN e unidade.
- Na emissão de NFC-e, informe o tipo real de integração do pagamento. Para cartão integrado, preencha o CNPJ da instituição de pagamento e o código de autorização do comprovante. Para Pix, selecione chave/QR fixo ou QR gerado para a venda. Na segunda opção, informe também o ID EndToEnd do comprovante.
- Em **Ordens de serviço → Notas fiscais da OS**, use **Emitir NFS-e** para serviços prestados em Montes Claros/MG. **Vincular XML** também aceita a NFS-e emitida no portal e a NF-e ou NFC-e referente às peças, conforme a operação.
- Os XMLs ficam no banco local e aparecem com o ambiente de produção ou homologação. A importação confere a estrutura e impede o vínculo da mesma chave e ambiente a dois registros. Consulte a situação fiscal da nota no emissor. **Desvincular** elimina a cópia local; o cancelamento fiscal é feito no emissor.

Em **Fiscal → Configurar emissão → NF-e 55 de mercadorias**, configure a série, o próximo número de partida, o CRT e os CST de PIS e COFINS da operação. Para venda do Simples Nacional, a tela aceita CST 49 ou 99 e gera os grupos PISOutr/COFINSOutr sem destaque. A contabilidade deve confirmar qual código corresponde à operação. A emissão direta também aceita CST 04 a 09, com seus grupos sem incidência. O ICMS usa CSOSN 102, 103, 300, 400 ou 500. Os produtos usam NCM, CFOP, CSOSN e dados do perfil fiscal já cadastrado, com o CFOP compatível com o destino. A modalidade de frete informa o tipo de transporte e o total segue a venda registrada.

Se a emissão ficar pendente, use **Consultar autorização da NF-e 55**. Para transmitir um XML preparado em outro emissor, use **Importar XML assinado** ou o comando abaixo. O XML deve estar na versão 4.00, com `tpImp=1`, namespace fiscal padrão e o mesmo ambiente da loja.

```bash
./.venv/bin/python loja.py --emitir-nfe55 caminho/nota-assinada.xml --venda-nfe55 123 --ambiente-nfe55 homologacao
```

Após a autorização, o resultado informa os caminhos do XML completo e do DANFE A4 em `dados/nfe/`, com subpasta `homologacao` para testes. Se a transmissão ficar pendente, use `--consultar-nfe55` com a mesma venda e ambiente para consultar o protocolo. Se o DANFE falhar, a nota continua autorizada. Reexecute a consulta da venda para exportar a partir do banco ou gere o PDF offline com `./.venv/bin/python -m danfe_nfe caminho/chave-nfe.xml`.

Confirme com a contabilidade os códigos e alíquotas aplicáveis e se o IBS/CBS da empresa é recolhido no DAS ou no regime regular. Os leiautes usam grupos diferentes conforme essa opção. Consulte a [NT 2026.005 para NF-e/NFC-e](https://www.nfe.fazenda.gov.br/portal/exibirArquivo.aspx?conteudo=zSgnErINMF8%3D), a [NT 009 para NFS-e](https://www.gov.br/nfse/pt-br/noticias/publicada-a-nota-tecnica-009-da-nfs-e) e as [orientações de Montes Claros](https://financas.montesclaros.mg.gov.br/pagina/nota-fiscal-de-servicos-eletronica-nacional).

## Faturamento da loja

- Em **Equipamentos**, use **Lançar pagamento** na OS e informe o valor acordado. O orçamento preenche o valor inicial para conferência. Selecione **Pago** e informe a data e a forma de pagamento ao receber.
- Em **Produtos e estoque**, informe o **Custo unitário (R$)**. Cada nova venda guarda o custo vigente. Em **Faturamento → Produtos vendidos**, o **Valor após comissão** é a venda líquida após descontar a comissão, mesmo quando falta o custo. A **Margem** também deduz o custo e leva em conta as unidades com custo registrado na venda.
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

O catálogo compartilhado padrão é `../messenger_bot/database/produtos.db` e precisa estar inicializado pelo Messenger Bot. Se o bot usar outro arquivo, passe o mesmo caminho em `python3 loja.py --catalog-database /caminho/produtos.db`.

No primeiro acesso, a loja vincula os produtos antigos ao catálogo compartilhado. Produtos com correspondência única por nome passam a usar o preço e estoque do bot. Os produtos exclusivos da loja mantêm preço, estoque e código e entram com condição inicial **Novo**, que pode ser editada no catálogo.

Ordens de serviço, vendas e comissões ficam em `dados/loja.sqlite3`. Para usar outro banco para esses registros, passe `--database /caminho/loja.sqlite3`. Para um backup completo, com a loja e o bot fechados, guarde uma cópia desse arquivo e de `produtos.db`. A integração usa o modo de diário de rollback do SQLite para gravar a venda e baixar o estoque juntos.

O banco guarda os dados da recepção, das vendas e do estoque. As contas e permissões ficam no mesmo banco da loja.

## Backup protegido e recuperação

Com GnuPG instalado, crie uma pasta de destino fora do disco da loja e importe a chave pública de recuperação no GnuPG do usuário responsável. Guarde a chave privada e sua senha em local independente. O comando abaixo copia os bancos de loja e estoque na mesma transação de leitura, verifica a integridade, remove as sessões da cópia e inclui a configuração fiscal existente. A recuperação do A1 exige o PFX original e sua senha.

```bash
./.venv/bin/python backup_loja.py --destino /mnt/backup-loja --destinatario IMPRESSAO_DIGITAL_COMPLETA
```

Para executar diariamente às 22h, use a linha abaixo no crontab do usuário da loja após ajustar os caminhos e testar a primeira cópia. Se usar configuração fiscal ou banco personalizados, informe também LOJA_FISCAL_CONFIG e --banco. O destino deve estar montado e acessível na hora programada.

```cron
0 22 * * * /home/kauan/projetoloja/.venv/bin/python /home/kauan/projetoloja/backup_loja.py --destino /mnt/backup-loja --destinatario IMPRESSAO_DIGITAL_COMPLETA
```

Para testar a restauração, decifre com `gpg --output backup.tar --decrypt arquivo.tar.gpg` e extraia o arquivo em uma pasta privada vazia. Confira uma venda e sua movimentação no catálogo copiado, além do histórico fiscal. Para recuperação da instalação, feche a loja e o bot e preserve os arquivos atuais antes de colocar as cópias em seus caminhos originais. O vínculo com o catálogo usa o caminho absoluto. Reenvie o certificado pelo painel Fiscal.

Se o caminho do catálogo mudou, use os dois bancos extraídos do mesmo backup. Com a loja e o bot fechados, rode o comando abaixo sobre as cópias restauradas. Ele verifica os bancos, mostra os caminhos anterior e novo e registra a revinculação na auditoria.

```bash
python3 backup_loja.py --revincular-catalogo --banco /nova/pasta/loja.sqlite3 --catalog-database /nova/pasta/produtos.db
```

No Windows instalado, use `"%LOCALAPPDATA%\Programs\OverSystemLoja\runtime\python.exe" "%LOCALAPPDATA%\Programs\OverSystemLoja\app\backup_loja.py"` no Prompt de Comando com as mesmas opções e os caminhos locais. Depois inicie a loja apontando `--catalog-database` para o novo caminho.

A tabela local `security_audit` registra operações de usuários, configuração e emissão fiscal e entradas de estoque. A data é UTC. Uma operação com resultado `iniciada` exige conferir o registro correspondente antes de tentar novamente.
