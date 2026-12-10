# SecureEdu — Correções de segurança (em progresso)

Documento de acompanhamento das correções de segurança feitas sobre o código da
branch `codex/director-demo`, commit base **`5726ad8`**. **Trabalho em progresso:
nada aqui foi implantado em produção.**

- **Onde foi testado:** instância local do próprio sistema, com PostgreSQL 16
  descartável. Nenhum teste tocou o site de produção (`portalsecureedu.com`).
- **Estado dos testes:** **78 testes passam** no CI com PostgreSQL 16, sem
  regressões. Para cada achado corrigido, foi verificado que o teste novo
  **falha no código original** e passa após a correção.
- **Achados corrigidos:** 17 de 18 (N1, N2, **N4 completo**, N5, N6, N7, N8, N9,
  N10, N11, N12, N13, N14, N15, N16, N17) **+ ProxyFix (item J)**, que liga o
  limite por IP real do N7 quando o app roda atrás de um proxy reverso.
- **Arquivo de testes novo:** `s2e-api/tests/test_achados_seguranca.py`.

> Os 18 achados foram numerados N1–N18 na revisão do código. Este README cobre o
> que já foi corrigido e o que falta. A descrição completa de cada achado, com a
> magnitude medida em demonstração, está no relatório de revisão à parte.

---

## Como rodar os testes

Requer um PostgreSQL local descartável (banco `secureedu_test`).

```bash
# na pasta s2e-api/
export APP_ENV=test
export SECUREEDU_TEST_DATABASE_URL="postgresql://<usuario>@127.0.0.1:5432/secureedu_test"
python -m pytest tests/ -q
```

Sem essas variáveis, os testes que precisam de banco são **pulados** (não falham).

---

## O que mudou (corrigido)

### N1 — Aprovação/edição não reconferiam vínculo nem bloqueio *(gravidade: alta)*

**Problema:** a escola podia revogar o vínculo de um responsável com o aluno, ou
bloquear a conta dele, e mesmo assim uma solicitação antiga dele continuava sendo
aprovada — gerando ordem de saída para a portaria em nome de quem a escola já tinha
desvinculado/bloqueado. O responsável também conseguia editar solicitações de um
filho já desvinculado.

**Correção:**
- `web.py` (aprovação): a consulta agora exige, na mesma query, que o vínculo
  responsável↔aluno exista **e** que a conta esteja `aprovado`.
- `pais.py` (edição pelo pai): exige o vínculo atual na consulta inicial e no
  re-check transacional (`FOR UPDATE`).
- `web.py` (bloqueio de responsável): ao bloquear, as solicitações `aguardando` são
  marcadas como `cancelado` e as saídas `pendente` dele como `nao_realizada`
  (defesa em profundidade).

**Arquivos:** `app/api/web.py`, `app/api/pais.py`.
**Testes:** `test_n1_nao_aprova_solicitacao_de_conta_bloqueada`,
`test_n1_nao_aprova_apos_vinculo_revogado`, `test_n1_bloquear_cancela_pendencias`.

### N1 (extensão) — barreira final na liberação pela portaria *(gravidade: média)*

**Problema (achado na revisão do fluxo de saída):** o vínculo e o status da conta
eram conferidos na **aprovação** e o **bloqueio** cancelava as pendências — mas a
**liberação** em si (`concluir_saida`) confiava na ordem já aprovada e não
reconferia nada. Se o vínculo fosse removido **depois** da aprovação sem passar
pelo bloqueio (ex.: reconciliação com o cadastro escolar no modo `sql`), a
portaria ainda conseguia liberar o aluno com base na ordem antiga.

**Correção:** no momento da liberação, para saídas originadas de um pedido de
responsável (`solicitacao_id` preenchido), revalida-se que o vínculo
responsável↔aluno ainda existe **e** que a conta está `aprovado`. Se não, a saída
é marcada como `nao_realizada` (em vez de liberada), com registro em auditoria e
aviso para conferir com a secretaria. Saídas registradas direto pela equipe (sem
`solicitacao_id`) não têm esse vínculo e seguem liberando normalmente.

**Arquivos:** `app/api/web.py`.
**Testes:** `test_fluxo_liberacao_bloqueada_apos_vinculo_removido`,
`test_fluxo_liberacao_ok_com_vinculo_ativo`,
`test_fluxo_liberacao_direta_da_equipe_nao_depende_de_vinculo`.

### N2 — Fila de aprovação escondia pendências *(gravidade: alta)*

**Problema:** `/admin/solicitacoes` trazia `ORDER BY criado_em DESC LIMIT 100` e só
depois separava pendentes do histórico. Com mais de 100 registros recentes, um
pedido pendente mais antigo sumia da tela e nunca era analisado.

**Correção:** duas consultas separadas — **todas** as pendentes (sem limite, mais
antigas primeiro) e o histórico paginado à parte.

**Arquivos:** `app/api/web.py`.
**Teste:** `test_n2_pendencia_antiga_aparece_apesar_do_limite`.

### N4 — Autenticação fraca da equipe *(gravidade: alta)* — **completo**

Dois problemas no mesmo achado: política de senha fraca **e** ausência de 2FA na
equipe. Ambos corrigidos.

**Parte 1 — Política de senha.** Exigia só 8 caracteres e composição simples;
senhas previsíveis como `Senha@123456`, `Password1!`, `Liessin2024!` passavam.
*Correção:* mínimo **12 caracteres**, exige minúscula e recusa senhas previsíveis
(lista local: `senha`, `password`, nomes da escola/sistema, sequências). Checagem
100% local.
*Arquivos:* `app/schemas/user_schema.py`.
*Testes:* `test_rejeita_senhas_fracas_e_previsiveis`, `test_aceita_senha_forte`.

**Parte 2 — 2FA por e-mail para admin/Básico.** Admin e Básico entravam só com
senha; os pais já tinham 2FA. Uma senha vazada dava acesso total ao painel.
*Correção:* após validar a senha, os perfis **admin e Básico** recebem um código de
6 dígitos por e-mail (expira em 10 min) e só obtêm sessão completa após verificá-lo
em `/verificar`. A senha correta sozinha cria apenas uma **sessão temporária** que
não acessa nenhuma rota protegida. O mesmo `register_attempt` do N7 limita as
tentativas de código (atômico, por usuário). Espelha o fluxo de 2FA dos pais:
código com HMAC (`digest_token`), trava por usuário e guarda de duplo-submit (60s).
- **Escopo:** o **vigia** (portaria) mantém login direto — é terminal compartilhado,
  de baixo privilégio (só vê a lista de saídas do dia). Decisão documentada; a escola
  pode estender o 2FA ao vigia depois.
- **Fecha fechado:** conta admin/Básico **sem e-mail** não loga (mostra aviso para
  cadastrar o e-mail) em vez de pular o 2FA. **Atenção de implantação:** garanta que
  todo admin/Básico tenha e-mail válido antes de subir, e mantenha ao menos um admin
  com e-mail confirmado para não se trancar para fora.
*Arquivos:* `app/core/database.py` (tabela `tokens_2fa_equipe`), `app/api/web.py`
(login + rota `/verificar`), `app/templates/auth/verify_2fa.html` (tela).
*Testes:* `test_n4_senha_correta_sozinha_nao_loga`,
`test_n4_codigo_errado_nao_loga_correto_loga`, `test_n4_basico_tambem_exige_2fa`,
`test_n4_vigia_entra_sem_2fa`.

### N6 — Edição de saída sem validação, trava, sincronia ou auditoria *(gravidade: média)*

**Problema:** a edição aceitava `tipo_saida` inválido e horário impossível, não
travava a linha (podia alterar uma saída que a portaria tinha acabado de liberar),
deixava a saída divergente da solicitação do pai e não gerava auditoria.

**Correção:** valida os dados (como no registro), **trava a linha** (`FOR UPDATE`) e
só altera se ainda estiver `pendente`, **sincroniza** a solicitação vinculada e
**registra auditoria** (`log_aluno`, com valores antigos e novos).

**Arquivos:** `app/api/web.py`.
**Testes:** `test_n6_edicao_rejeita_dados_invalidos`,
`test_n6_edicao_sincroniza_solicitacao_e_audita`.

### N7 — Limite de tentativas burlável + flood de cadastro *(gravidade: média→alta)*

**Problema:** o login checava o bloqueio e só registrava a falha **depois** da
verificação de senha; com requisições concorrentes, dezenas passavam antes de o
bloqueio ser gravado (demonstrado: **20/20** tentativas processadas, limite nominal
5). O cadastro de pais não tinha limite e disparava um e-mail aos administradores
por cadastro.

**Correção:**
- Novo `register_attempt` (`rate_limit.py`): conta a tentativa e decide o bloqueio
  **na mesma operação atômica** (UPSERT com trava de linha), chamado **antes** da
  verificação de senha/código. Aplicado ao login da equipe, login dos pais e 2FA.
  Fecha o bypass por concorrência (passou a ≤5 por janela).
- Notificação de novos cadastros aos administradores: **limitada a 1 por 15 min** e
  sem dados pessoais.

**Arquivos:** `app/core/rate_limit.py`, `app/api/web.py`, `app/api/pais.py`.
**Testes:** `test_n7_login_concorrente_respeita_o_limite`,
`test_n7_cadastro_nao_inunda_administradores`.
**Observação:** o limite por **IP real** (em vez de por conta) é ligado pelo
`ProxyFix` (item J, abaixo), agora implementado. O limite por conta funciona
mesmo sem ele; o `ProxyFix` acrescenta o limite por IP quando há proxy reverso.

### N8 — Auditoria incompleta e usuário digitado indo para o log *(gravidade: média)*

**Problema:** a função `log_aluno` não era chamada em lugar nenhum; não havia
registro de criação/exclusão de usuário, aprovação/bloqueio de responsável nem
aprovação/rejeição de solicitação. E o login falho gravava no log o texto digitado
no campo usuário — que podia conter a senha.

**Correção:**
- Nova tabela `auditoria` (append-only) e função `registrar_evento`, acionada em:
  criar/excluir usuário, aprovar/bloquear responsável, aprovar/rejeitar solicitação
  e alterar horários. A edição de aluno/saída já audita via `log_aluno` (N6).
- O login falho **não grava mais o texto digitado** no campo usuário.

**Arquivos:** `app/core/database.py` (tabela), `app/core/audit_logger.py`
(`registrar_evento`), `app/api/web.py` (chamadas + login).
**Testes:** `test_n8_acoes_admin_geram_auditoria`,
`test_n8_login_falho_nao_registra_usuario_digitado`.
**Observação (infraestrutura):** o ganho pleno depende de o usuário do banco ter só
`INSERT`/`SELECT` em `auditoria` (sem `UPDATE`/`DELETE`) e da rotação/externalização
dos logs em arquivo.

### N9 — Importação de planilha corrompia e duplicava dados *(gravidade: média)*

**Problema:** `pd.read_excel(arquivo)` lido sem tipagem: célula vazia virava o
texto `'nan'` (responsáveis/horários) e uma turma numérica virava `'5.0'`.
Reimportar a mesma planilha **duplicava** todos os alunos. Fotos eram associadas
por nome, então homônimos recebiam a mesma foto (a foto da criança errada). No
cadastro individual, a série não era validada.

**Correção:**
- Leitura como texto e sem NaN: `pd.read_excel(..., dtype=str, keep_default_na=False)`.
- **Chave de deduplicação** (nome+série+turma): a reimportação não duplica, e
  linhas repetidas dentro do próprio arquivo são ignoradas; a tela informa quantos
  foram ignorados.
- Foto **não atribuída** quando o nome aparece mais de uma vez na planilha (evita
  foto trocada entre homônimos).
- Cadastro individual passa a validar a série com `normalizar_serie`.

**Arquivos:** `app/api/web.py`.
**Testes:** `test_n9_importacao_nao_grava_nan_nem_turma_flutuante`,
`test_n9_reimportacao_nao_duplica`, `test_n9_foto_nao_vai_para_homonimo`,
`test_n9_cadastro_individual_recusa_serie_invalida`.
**Observação:** a planilha não traz ID escolar; por isso a chave é nome+série+turma.
Quando o modo `sql` (diretório escolar) estiver ativo, o ID oficial deve ser a chave.

### N10 — Solicitações `aguardando` vencidas nunca expiravam *(gravidade: média)*

**Problema:** a aprovação recusava datas passadas, mas a solicitação ficava
`aguardando` para sempre, entupindo a fila.

**Correção:** nova função `expirar_solicitacoes_pendentes` (chamada no
`maintenance.py`) marca como `expirada` as solicitações `aguardando` com data
vencida.

**Arquivos:** `app/core/database.py`, `maintenance.py`.
**Teste:** `test_n10_solicitacao_aguardando_vencida_expira`.

### N11 — Um responsável via o acompanhante escolhido pelo outro *(gravidade: média — privacidade/guarda)*

**Problema:** no histórico do filho (`/pais/historico/<id>`), todas as saídas
mostravam o acompanhante, inclusive o definido pelo **outro** responsável. Em
guarda disputada, isso expunha com quem a criança saiu.

**Correção (padrão conservador):** o acompanhante só aparece nas saídas originadas
de uma **solicitação feita pelo próprio responsável**; nas demais (inclusive as
criadas pela escola) fica oculto. Implementado por `LEFT JOIN` na solicitação com
`CASE WHEN ss.responsavel_id = <pai logado>`.

**Arquivos:** `app/api/pais.py`.
**Teste:** `test_n11_responsavel_nao_ve_acompanhante_do_outro`.
**Observação:** este é o padrão mais restritivo. A escola pode decidir liberar mais
(ex.: ambos os responsáveis veem tudo) — a regra fica num único ponto, fácil de
ajustar.

### N12 — Perfil Básico acessava os documentos anexados *(gravidade: baixa→média)*

**Problema:** a rota `/uploads/<arquivo>` liberava qualquer arquivo (inclusive
atestados em `documents/`) a qualquer sessão de equipe que não fosse porteiro —
ou seja, o perfil **Básico** baixava documentos sem necessidade (need-to-know).

**Correção:** o Básico passa a receber **403** em `documents/`. Os documentos
ficam restritos ao Avançado e à portaria do dia (regra do porteiro, inalterada).
As fotos seguem liberadas ao Básico para o fluxo de saída.

**Arquivos:** `app/api/web.py`.
**Testes:** `test_n12_basico_nao_acessa_documentos`,
`test_n12_avancado_ainda_acessa_documentos`.
**Observação:** se a escola decidir que o Básico precisa de documentos, basta
afrouxar essa checagem — mas o padrão agora é o mínimo necessário.

### N14 — Arquivo órfão quando a saída era recusada *(gravidade: baixa)*

**Problema:** o documento anexado era salvo no disco **antes** da checagem de
duplicidade; se a saída fosse recusada, o arquivo ficava órfão.

**Correção:** o arquivo só é salvo **depois** de passar na checagem de duplicidade.

**Arquivos:** `app/api/web.py`.
**Teste:** `test_n14_sem_arquivo_orfao_quando_recusada`.

### N15 — Contagem de "saídas de hoje" usava data UTC *(gravidade: baixa)*

**Problema:** `/configuracoes` usava `datetime.now()` (UTC no servidor), errando a
contagem perto da virada do dia no horário de Brasília.

**Correção:** passou a usar `school_now()` (horário da escola).

**Arquivos:** `app/api/web.py`.
**Teste:** `test_n15_configuracoes_usa_relogio_da_escola`.

### N16 — Nomes de usuário/e-mail ambíguos por maiúsculas *(gravidade: baixa)*

**Problema:** `username` era único distinguindo maiúsculas, mas o login ignorava
maiúsculas; `Caso` e `caso` podiam coexistir e o login casava com as duas.

**Correção:** a migração cria índices únicos em `lower(username)` e `lower(email)`
(usuários) e `lower(email)` (responsáveis), **só quando não há colisão prévia**
(para não travar a inicialização; dados devem ser saneados antes).

**Arquivos:** `app/core/database.py`.
**Teste:** `test_n16_username_case_insensitive_unico`.

### N5 — Logout não invalidava a sessão no servidor *(gravidade: média)*

**Problema:** a sessão do Flask é um cookie assinado no cliente. O logout só
esvaziava o cookie do próprio navegador; uma cópia do cookie capturada antes do
logout (ex.: terminal compartilhado, XSS, histórico) continuava válida até
expirar, porque o servidor não guardava nada que a invalidasse.

**Correção:** o logout agora **incrementa `auth_version`** no banco (equipe em
`usuarios`, responsável em `responsaveis`). O middleware já compara, a cada
requisição, o `auth_version` do cookie com o do banco; ao divergir, limpa a
sessão. Assim, qualquer cookie ainda em circulação é rejeitado na requisição
seguinte. Efeito colateral aceito: o logout encerra **todas** as sessões abertas
daquele usuário, não só a do navegador atual — o comportamento esperado de um
"sair".

**Arquivos:** `app/api/web.py` (equipe), `app/api/pais.py` (responsáveis).
**Testes:** `test_n5_logout_equipe_invalida_cookie_antigo` (reusa o cookie
capturado antes do logout e confirma que não loga mais),
`test_n5_logout_pai_invalida_auth_version`.

### N17 — `run.py` da raiz expunha o servidor embutido em todas as interfaces *(gravidade: média)*

**Problema:** fora do modo debug, o `run.py` da raiz subia o servidor de
desenvolvimento do Werkzeug em `0.0.0.0` (todas as interfaces de rede),
expondo-o diretamente na rede em vez de só no loopback.

**Correção:** o bloco `__main__` fixa o host em `127.0.0.1`. O servidor embutido
é só para execução local; em produção o deploy deve usar um servidor WSGI
(ex.: waitress ou gunicorn servindo `run:app`) atrás de um proxy reverso.

**Arquivos:** `run.py` (raiz).
**Teste:** `test_n17_run_py_da_raiz_nao_expoe_em_todas_as_interfaces` (garante que
o código de bind não usa `0.0.0.0`).

### ProxyFix (item J) — liga o limite por IP real do N7 atrás do proxy *(gravidade: média)*

**Problema:** com o app atrás de um proxy reverso (ex.: Nginx), todas as
requisições chegam de `127.0.0.1`. Como o `request.remote_addr` passava a ser
sempre o loopback, o limite por IP do N7 não distinguia clientes — por isso a
correção do N7 caía no limite por **conta** quando o IP era `127.0.0.1`.

**Correção:** `create_app()` passa a envolver o app com o `ProxyFix` do Werkzeug,
que lê o IP real do cliente em `X-Forwarded-For`. Isso só é ativado quando
`TRUST_PROXY_HOPS` indica **quantos proxies há à frente** (padrão `0` = sem
proxy): confiar nesses cabeçalhos sem um proxy real deixaria qualquer cliente
forjar o próprio IP e furar o limite, então o padrão é **não confiar**. Em
produção atrás de um Nginx, defina `TRUST_PROXY_HOPS=1`; o limite por IP real do
N7 passa a valer.

**Arquivos:** `app/__init__.py`.
**Testes:** `test_proxyfix_usa_ip_real_quando_confia_no_proxy`,
`test_proxyfix_ignora_forwarded_sem_proxy_confiavel`.

### N13 — Uma conexão nova ao banco por consulta (sem pool) *(gravidade: baixa/desempenho)*

**Problema:** cada `get_db()` abria e fechava uma conexão PostgreSQL nova — um
handshake TCP/TLS por consulta. Sob carga, isso adiciona latência e pressiona o
limite de conexões do banco.

**Correção:** `get_db()` passa a usar um **pool de conexões por processo**
(`ThreadedConnectionPool`), reaproveitando conexões entre requisições. Detalhes:

- **Por processo e à prova de `fork`:** o pool é criado sob demanda e recriado
  quando o PID muda, porque o gunicorn faz `fork` dos workers e conexões não
  podem ser herdadas entre processos.
- **Teto rígido de conexões:** um semáforo (`BoundedSemaphore`) limita o acesso ao
  número de conexões do pool, de modo que **nunca** são abertas conexões além de
  `DB_POOL_SIZE` — protegendo o limite de conexões do PostgreSQL.
- **Sob saturação, falha controlada:** se não há vaga, a requisição **aguarda até
  `DB_POOL_TIMEOUT_SECONDS`** por uma conexão; esgotado o tempo, falha de forma
  controlada (`OperationalError` → página 503) em vez de abrir conexões extras.
- **Conexão quebrada é descartada**, não reciclada (fechada ou com `rollback`
  falho), evitando propagar uma conexão morta para a próxima requisição.
- **Ajustável / desligável:** `DB_POOL_SIZE` (padrão `5`) define o máximo de
  conexões; `DB_POOL_TIMEOUT_SECONDS` (padrão `5`) a espera máxima por uma vaga;
  `DB_POOL_SIZE=0` desliga o pool e volta a abrir uma conexão por chamada.

**Arquivos:** `app/core/database.py`.
**Testes:** `test_n13_pool_reutiliza_conexao` (com pool, chamadas sequenciais
reaproveitam o mesmo backend — `pg_backend_pid()` igual; com `DB_POOL_SIZE=0`,
cada chamada abre uma conexão nova) e
`test_pool_saturation_does_not_open_overflow_connection` (saturado, não abre
conexão extra e falha com `OperationalError`).

---

## Achados de auditoria externa (F-01, F-04, F-05, F-09, F-10, F-13, F-16)

Itens de código apontados por uma auditoria externa (relatório sobre o commit
`f6322df`). Os demais (infraestrutura e decisão institucional) seguem em
"O que falta".

### F-09 — Script de demonstração criava equipe sem e-mail (não passava no 2FA) *(gravidade: média)*

**Problema:** `prepare_director_staff.py` criava as três contas de equipe com
`email = None`. Como o 2FA do N4 exige e-mail para admin e básico (fail-closed),
duas das três contas **não conseguiam logar** — regressão exposta pela própria
correção N4.

**Correção:** cada conta recebe um e-mail fictício distinto por sub-endereçamento
do endereço do diretor (`diretor+avancado@…`, `diretor+basico@…`): endereços
distintos (sem recuperação ambígua) e todos entregues na mesma caixa, de modo que
o código de 2FA chega.

**Arquivos:** `prepare_director_staff.py`.
**Teste:** `test_f09_contas_demo_recebem_email_distinto_para_2fa`.

### F-10 — Limite do reset de senha não era atômico *(gravidade: média)*

**Problema:** o "esqueci a senha" (equipe e responsáveis) usava `is_limited`
seguido de `record_failure` — duas transações, com a mesma corrida que o N7 fechou
no login (uma rajada concorrente passa do limite).

**Correção:** passou a usar `register_attempt` (conta e decide o bloqueio na mesma
operação atômica, com trava de linha), o mesmo primitivo já validado sob
concorrência pelo N7.

**Arquivos:** `app/api/web.py`, `app/api/pais.py`.
**Teste:** `test_f10_reset_equipe_usa_limitador_atomico`.

### F-13 — Código morto inseguro removido *(gravidade: média)*

**Problema:** três módulos não registrados/não importados traziam risco se algum
dia fossem reativados: `rest_api.py` (login sem 2FA, isenção de CSRF, sem a
barreira final de liberação), `services/auth.py` (token de reset em texto puro) e
`services/notifications.py` (webhook para URL arbitrária — SSRF).

**Correção:** os três arquivos foram **removidos**. Nenhuma rota ativa os
importava (verificado em todo o repositório).

**Arquivos:** removidos `app/api/rest_api.py`, `app/services/auth.py`,
`app/services/notifications.py`.

### F-16 — Edição de aluno aceitava série inválida *(gravidade: baixa)*

**Problema:** `editar_aluno` fazia `normalizar_serie(serie) or serie`, gravando
texto arbitrário quando a série não era reconhecida — quebrando agrupamento e
horários. O cadastro já validava; a edição não.

**Correção:** a edição recusa série fora das oficiais, como o cadastro.

**Arquivos:** `app/api/web.py`.
**Teste:** `test_f16_editar_aluno_recusa_serie_invalida`.

### F-05 — Runtime fora de suporte e build não reproduzível *(gravidade: alta)*

**Problema:** `runtime.txt` fixava **Python 3.9.18** (fim de suporte em out/2025); o
`requirements.txt` usava apenas limites mínimos (`>=`), sem versões travadas; e
havia **duas listas** de dependências divergentes no repositório (a da raiz estava
obsoleta — Flask 2.3.3 — e não era usada por Render nem CI).

**Correção (feito agora):**
- `runtime.txt` → **Python 3.12** (versão suportada; alinhada ao Python do CI).
- `requirements.txt` com **versões exatas (`==`)** das dependências diretas e dos
  transitivos sensíveis à segurança (Werkzeug, Jinja2, MarkupSafe, itsdangerous,
  WTForms) e de TLS (certifi, urllib3) — o conjunto validado pelos 69 testes.
- **Unificação:** removido o `requirements.txt` obsoleto da raiz; fonte única em
  `s2e-api/requirements.txt` (a que Render e CI usam).

**Pendente (CI, exige rede + ferramentas):** lock transitivo **completo com hashes**
(`pip-compile --generate-hashes`), geração de **SBOM** e **varredura de CVE**
(pip-audit / OSV). Isso não dá para fazer de forma confiável fora do CI.

**Arquivos:** `runtime.txt`, `requirements.txt`, remoção de `../requirements.txt`.

### F-01 — Invariantes estruturais garantidas pelo banco *(gravidade: alta)*

**Problema:** o esquema delegava invariantes críticas ao código das rotas. Sem
`FOREIGN KEY`, `CHECK` nem índice único parcial, o banco **aceitava** ordens de
saída órfãs (aluno inexistente), estados/perfis inválidos e duas saídas
`pendente` para o mesmo aluno/data — bastando um acesso direto, script, migração
ou código futuro que não usasse os *advisory locks* atuais.

**Correção:** o banco passa a recusar isso estruturalmente (defesa em
profundidade; o app continua garantindo o mesmo por lógica/locks):
- **CHECK** de estados/perfis: `usuarios.role`, `saidas.status`,
  `solicitacoes_saida.status` e `tipo_saida` (saída e solicitação).
- **FK → alunos** com `ON DELETE CASCADE` (`saidas`, `solicitacoes_saida`,
  `vinculos_pais_alunos`, `logs_alunos`): elimina órfãos e mantém a exclusão de
  aluno funcionando (remove junto os dependentes, em vez de deixá-los pendurados).
- **FK → responsaveis** (RESTRICT): nada exclui responsáveis, então só impede
  vínculo/solicitação órfãos.
- **FK → usuarios** com `ON DELETE SET NULL` (`saidas.usuario_autorizou`,
  `solicitacoes_saida.revisado_por`): ao excluir um usuário, a saída/solicitação é
  preservada e a referência a "quem autorizou/revisou" vira NULL (sem órfão, sem
  travar o `deletar_usuario`).
- **Índice único parcial** `(aluno, data_saida) WHERE status='pendente'`: no
  máximo uma saída pendente por aluno/data.

**Como foi aplicado com segurança:** FK/CHECK entram como **`NOT VALID`** — valem
para toda **escrita nova** imediatamente, sem varrer nem rejeitar linhas legadas
(não travam o boot sobre dados antigos). O índice parcial é criado apenas se não
houver duplicidade prévia (padrão N16).

**Pendente:** promover as constraints com `VALIDATE CONSTRAINT` após saneamento dos
dados legados; a FK de `logs_alunos.usuario_id` ficou de fora (coluna `NOT NULL` —
exige decidir se o registro de auditoria aceita autor nulo); e a migração dos
campos de **data/hora de TEXT** para tipos nativos não foi feita (alto risco de
regressão nas consultas atuais).

**Arquivos:** `app/core/database.py`.
**Testes:** `test_f01_fk_recusa_saida_com_aluno_inexistente`,
`test_f01_check_recusa_status_de_saida_invalido`,
`test_f01_check_recusa_role_invalido`,
`test_f01_indice_recusa_segunda_saida_pendente_mesmo_aluno_data`,
`test_f01_cascade_exclui_dependencias_do_aluno`.

### F-04 — Transporte (CA) e separação migrator/runtime *(gravidade: alta)*

**Problema:** (a) `DATABASE_SSLMODE` padrão `require` cifra, mas sem CA não valida
a identidade do servidor — e o código não aceitava a CA; (b) o app roda **DDL no
startup**, então o papel de runtime precisava de privilégio de criar/alterar
tabelas, incompatível com privilégio mínimo e com a auditoria append-only.

**Correção (feito agora, em código):**
- **CA / verify-full:** `DATABASE_SSLROOTCERT` passa a ser repassado ao psycopg2.
  Com ele + `DATABASE_SSLMODE=verify-full`, a identidade do servidor é validada.
- **Migrator separado do runtime:** as migrações usam uma conexão dedicada
  (`get_migration_db`), que usa `MIGRATION_DATABASE_URL` quando definida (papel com
  DDL), senão `DATABASE_URL`. O boot só roda DDL quando `RUN_DB_MIGRATIONS` é
  verdadeiro (padrão). Em produção com privilégio mínimo, defina
  `RUN_DB_MIGRATIONS=false` e rode o passo de deploy `python -m app.core.migrate`
  com o papel de migração.

**Pendente (deploy, lido pela TI):** criar de fato o papel de migração e o de
runtime (sem DDL), aplicar os grants mínimos, fornecer a CA e exigir `verify-full`.

**Arquivos:** `app/core/database.py`, `app/core/migrations.py`, `app/__init__.py`,
novo `app/core/migrate.py`.
**Testes:** `test_f04_sslrootcert_incluido_quando_configurado`,
`test_f04_migracao_usa_url_separada_quando_definida`,
`test_f04_boot_pula_ddl_quando_desligado`.

---

## O que falta

> **As correções de código que dá para fazer com segurança foram feitas**: N1–N17,
> ProxyFix (item J) e os achados de auditoria F-01, F-04, F-05, F-09, F-10, F-13 e
> F-16. O que resta é **configuração de implantação**, **decisão institucional** ou
> **resíduos de código deixados de fora por risco/decisão** (abaixo).

### a) Resíduos de código (exigem decisão ou têm risco de regressão)

- **FK de `logs_alunos.usuario_id` → `usuarios`:** ficou de fora porque a coluna é
  `NOT NULL` (não aceita `SET NULL`) — exige decidir se o registro de auditoria deve
  passar a aceitar autor nulo ao excluir o usuário. (As demais FKs → `usuarios`,
  `saidas.usuario_autorizou` e `solicitacoes_saida.revisado_por`, já foram feitas com
  `ON DELETE SET NULL`.)
- **Migração de datas/horários `TEXT` → tipos nativos** (`date`/`time`) (F-01): alto
  risco de regressão — hoje as consultas comparam strings e usam `strftime`. Exige
  reescrever queries com cuidado e teste dedicado.
- **`VALIDATE CONSTRAINT`** das FK/CHECK do F-01: hoje entram como `NOT VALID`
  (valem para escrita nova). Após sanear dados legados, promover para validar o
  histórico também.
- **N11/N12:** foi aplicado o padrão mais restritivo; a escola pode afrouxar depois,
  num único ponto do código, se decidir por isso.

### b) Configuração de implantação (TI — o código já suporta)

- **F-04 (banco):** criar de fato os papéis **migração** (com DDL) e **runtime**
  (sem DDL, grants mínimos); fornecer a **CA** (`DATABASE_SSLROOTCERT`) e exigir
  `DATABASE_SSLMODE=verify-full`; em produção, `RUN_DB_MIGRATIONS=false` + passo de
  deploy `python -m app.core.migrate`.
- **F-05 (cadeia de suprimentos):** no CI, gerar o **lock transitivo com hashes**
  (`pip-compile --generate-hashes`), **SBOM** e **varredura de CVE** (pip-audit/OSV).
- **F-02 (continuidade):** backup automatizado e **restauração testada** de banco +
  arquivos; definir RPO/RTO.
- **F-14 / VPS:** Nginx/systemd/firewall/TLS/monitoramento conferidos (ver o guia de
  implantação). **N7/ProxyFix:** definir `TRUST_PROXY_HOPS` para o limite por IP real
  valer. **N13:** ajustar `DB_POOL_SIZE`/`DB_POOL_TIMEOUT_SECONDS` à carga e ao limite
  de conexões do PostgreSQL. **N8:** grants de `auditoria` só `INSERT`/`SELECT` e
  rotação/externalização dos logs em arquivo.
- **N3:** só passa a exigir ação **se** a escola ativar o modo `sql` do diretório
  escolar (cache/janela de reconfirmação). Hoje inativo.

### c) Decisão institucional (não é bug de código)

- **F-08 (LGPD):** controlador/DPO/jurídico definem finalidade, base legal, prazos e
  papéis; então implementar retenção, exclusão, exportação e resposta a incidentes
  (banco, arquivos, logs e backups).
- **N18:** regras de segurança física da saída — série mínima para sair "sozinho"
  (hoje aceito até para o Berçário), documento do acompanhante conferido na portaria,
  e janela de tolerância de horário. O código aplica as regras depois que a escola as
  definir.

---

## Observações

- **Repositório público:** o repositório atual é público. Não inserir `.env`,
  senhas, dados reais de alunos ou detalhes de infraestrutura aqui.
- **Fim de linha:** o repositório usa `core.autocrlf`. Os arquivos são gravados com
  LF; o git normaliza na gravação.
- **Base de testes:** as senhas de teste fracas foram trocadas por senhas fortes nas
  fixtures (`test_postgres_flow.py`), e o `test_security.py` passou a simular
  `register_attempt` (o login não usa mais `is_limited`/`record_failure`).
