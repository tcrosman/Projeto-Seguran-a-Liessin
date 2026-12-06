# SecureEdu — Resumo executivo das correções de segurança

**Para:** direção da escola e equipe de TI
**Assunto:** correções de segurança e privacidade do sistema de autorização de saída de alunos
**Status:** correções de código concluídas e testadas · **ainda não implantadas em produção**

> Documento de acompanhamento técnico completo: `CORRECOES_SEGURANCA.md` (mesma pasta).

---

## 1. Em uma frase

Uma revisão de segurança encontrou **18 pontos de risco** no sistema. **17 já foram
corrigidos no código e verificados com testes automatizados** (mais um reforço
extra identificado numa revisão detalhada do fluxo de saída); o que resta são
**uma decisão pedagógica da escola** e **ajustes de configuração do servidor** no
momento da implantação — não há mais correção de programação pendente.

---

## 2. Por que isto importa

O sistema controla **quem pode retirar cada aluno da escola** e guarda **dados
pessoais de crianças e responsáveis** (contatos, vínculos familiares, documentos
e atestados). Falhas aqui têm dois tipos de consequência:

- **Segurança física da criança** — uma saída autorizada para a pessoa errada.
- **Privacidade e conformidade (LGPD)** — exposição de dados de menores e de
  famílias a quem não deveria vê-los.

As correções abaixo atacam exatamente esses dois riscos.

---

## 3. O que foi corrigido (17 pontos)

As correções estão agrupadas por tema. A sigla entre parênteses (N1, N2, …)
remete ao item correspondente no relatório técnico.

### a) Quem pode autorizar e quem pode ver cada dado *(controle de acesso)*

- **Autorizações de saída voltaram a ser confiáveis (N1, N2).** O sistema deixou
  de aprovar pedidos de contas **bloqueadas** ou de vínculos **já revogados**, e
  a fila de aprovação não esconde mais pedidos pendentes. Antes, um pedido podia
  ser aprovado para quem não tinha mais direito de retirar o aluno.
- **Dupla checagem no momento de liberar (reforço do N1).** Além da conferência
  feita na aprovação, a portaria agora **reconfere, na hora de liberar**, se o
  responsável ainda tem vínculo ativo com o aluno e conta aprovada. Se o vínculo
  tiver sido removido depois da aprovação, a saída **não é liberada** e a equipe
  é orientada a conferir com a secretaria. É a última barreira antes de a criança
  sair.
- **Cada responsável vê só o que lhe diz respeito (N11).** Um responsável não
  enxerga mais o acompanhante escolhido pelo **outro** responsável do mesmo
  aluno — relevante em casos de guarda compartilhada.
- **Documentos e atestados ficam restritos (N12).** O perfil "Básico" da equipe
  não acessa mais os documentos anexados; eles ficam limitados a quem precisa.
- **Portaria com acesso mínimo.** O perfil da portaria enxerga apenas a lista de
  saídas do dia, nada além do necessário para liberar o aluno.

### b) Contas e acesso da equipe *(autenticação)*

- **Senhas fortes + verificação em duas etapas para a equipe (N4).** Senhas
  previsíveis passaram a ser recusadas e administradores e o perfil "Básico"
  agora confirmam o login com um **código enviado por e-mail**. Uma senha
  vazada, sozinha, deixou de ser suficiente para entrar.
- **"Sair" agora encerra a sessão de verdade (N5).** Ao sair, a sessão é
  invalidada no servidor; um acesso deixado aberto em computador compartilhado
  não pode mais ser reaproveitado.
- **Proteção contra tentativa-e-erro de senha (N7).** O limite de tentativas de
  login ficou à prova de ataques rápidos e simultâneos, e o aviso de novos
  cadastros aos administradores não pode mais ser usado para inundá-los.
- **Nomes de usuário sem ambiguidade (N16).** Eliminada a confusão entre maiúsculas
  e minúsculas que permitia contas parecidas coexistirem.

### c) Integridade dos dados e rastreabilidade *(operação e auditoria)*

- **Registro de quem fez o quê (N8).** As ações sensíveis passaram a ser
  efetivamente auditadas, sem gravar dados indevidos no log.
- **Edição de saída mais segura (N6).** A alteração de uma saída agora é validada,
  protegida contra conflito entre operadores e registrada.
- **Importação de planilha confiável (N9).** A importação em massa parou de
  corromper e duplicar cadastros de alunos.
- **Fila de pedidos não acumula lixo (N10).** Pedidos de saída com data vencida
  passam a expirar automaticamente, em vez de ficar eternamente "aguardando".
- **Pequenos defeitos de dados (N14, N15).** Arquivos que ficavam órfãos ao
  recusar uma saída deixaram de ocorrer, e a contagem de "saídas de hoje" passou
  a usar o horário de Brasília (antes errava perto da virada do dia).

### d) Exposição na rede e desempenho *(infraestrutura em código)*

- **Servidor não mais exposto indevidamente (N17).** O atalho de execução parou
  de abrir o servidor em todas as interfaces de rede; ele fica restrito ao
  acesso local, e a produção deve usar o servidor adequado atrás do proxy.
- **Limite por IP real do agressor (ProxyFix).** Preparado o reconhecimento do
  IP real do cliente quando o sistema roda atrás de um proxy, para que o limite
  de tentativas de login distinga de fato cada origem.
- **Mais estabilidade sob carga (N13).** As conexões com o banco de dados passaram
  a ser reaproveitadas (pool), reduzindo a sobrecarga a cada acesso.

---

## 4. Como sabemos que funciona

- Foi criada uma bateria de **66 testes automatizados**, todos passando no CI com PostgreSQL 16.
- Para **cada** correção, foi comprovado que o teste correspondente **falha no
  código antigo** e **passa com a correção** — ou seja, o teste captura de fato o
  problema que foi resolvido.
- Os testes rodaram em uma cópia local descartável do sistema. **Nenhum teste
  tocou o site de produção nem dados reais de alunos.**

---

## 5. O que ainda depende da escola (não é correção de programação)

1. **Regras físicas de saída (N18) — decisão da escola.** O sistema está pronto
   para aplicar regras como: **idade/série mínima** para um aluno sair sozinho
   (hoje o sistema aceita até para os menores), **conferência do documento** do
   acompanhante na portaria e **janela de horário** tolerada para a liberação.
   Falta a escola **definir essas regras**; o código então as aplica.

2. **Ajustes de implantação — com a TI.** Na hora de publicar, configurar:
   verificação em duas etapas garantindo que todo administrador tenha e-mail
   válido; reconhecimento do proxy para o limite por IP; tamanho do pool de
   conexões conforme a carga; e as medidas-padrão de servidor (HTTPS, chave
   secreta forte, permissões de banco e rotação de logs). Os valores concretos
   estão no relatório técnico.

3. **Item condicional (N3).** Só passa a exigir ajuste **se** a escola decidir
   integrar o sistema diretamente ao cadastro acadêmico (modo que hoje não está
   ativo). Enquanto não estiver, não há ação necessária.

---

## 6. Próximos passos recomendados

1. **Direção:** decidir as regras físicas de saída (item 5.1) para liberar a
   última correção pendente.
2. **TI:** revisar o checklist de implantação (item 5.2) e agendar a publicação
   em ambiente de homologação antes da produção.
3. **Ambos:** validar o fluxo em homologação com casos reais da rotina da escola
   antes de liberar para as famílias.

---

*Todo o trabalho está em uma branch de desenvolvimento, sem nada publicado ou
implantado. Nenhum dado pessoal de aluno, credencial ou detalhe de infraestrutura
consta deste documento.*
