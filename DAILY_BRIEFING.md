# Daily Briefing

Implementado em 16/10/2026, sem dependências Python externas. Entrada:
`daily_briefing.py`; implementação isolada em `pandagent/daily_briefing.py`.
Não altera `PandaClient` nem seu roteamento de modelos locais.

## Arquitetura verificada e decisão

- GitManager: `server.py::load_projects` lê `projects.json`, também consumido pelo
  panda-cli e git-mcp. `ecosystem_status` já reúne status e pendências, mas depende
  de helpers do servidor e não possui histórico diário. O briefing lê o mesmo
  formato diretamente, sem iniciar o servidor ou mudar o registro.
- Planejamento central: `gitmanager/todos/<projeto>.json`, formato `todos` com
  strings ou objetos `text`/`done`. Além dele, documentos com nomes explícitos
  ROADMAP, PLANNING, PLAN, TODO, TASKS, PENDENCIAS e PLANEJAMENTO são lidos com
  limites. Documentos rastreados podem estar em subpastas; os principais nomes
  ingleses também são detectados ainda não rastreados na raiz e em `docs`.
- Pandagent: pacote stdlib compartilhado, originalmente cliente de inferência
  local compatível com OpenAI. Não tinha transporte Telegram nem executor Codex.
  O briefing fica como módulo independente, sem redirecionar consumidores.
- Telegram: reutiliza exatamente `panda-cli/watchdog/telegram_alert.py::send`.
  Esse transporte já resolve TELEGRAM_TOKEN/TELEGRAM_CHAT_ID pelo ambiente ou
  `panda-home-bot/.env`. Não cria bot, dependência ou credencial nova e não exige
  que o processo do home-bot esteja aberto. Sua saída de diagnóstico é suprimida
  para evitar URLs contendo tokens nos logs do briefing.
- Skills: panda-ecosystem orienta descoberta pelo registro; powershell orienta
  execução Windows; OpenAI Docs confirmou `codex exec`, login ChatGPT e
  `forced_login_method="chatgpt"`. Não há chamadas ao cliente HTTP de PandaClient
  ou API paga. O comando existente `panda codex` só abre o aplicativo desktop.
- Agendamento: segue o Agendador de Tarefas já usado por panda-cli, com configuração
  própria para execução perdida, concorrência e logon. Não usa automação do app
  Codex, serviço extra ou nova integração externa.

## Dados e economia

Descobre projetos a cada execução usando `PROJECTS_JSON` ou, por padrão,
`../gitmanager/projects.json`. Só executa Git local de leitura: status, log,
ls-files e diff numstat com textconv/ext-diff desativados. Nenhum fetch, pull,
push, add, commit, alteração de datas ou hooks de commit. `GIT_OPTIONAL_LOCKS=0`
evita atualização opcional do índice.

Por projeto: até 8 assuntos de commits dos últimos 7 dias, contagem de arquivos
alterados, objetivo/status/prioridade, até 6 pendências centrais e 6 linhas de
planejamento. Até 6 documentos de no máximo 64 KiB cada. A coleta dos projetos não
lê código, patches, arquivos .env, chaves, diffs de conteúdo nem remotos. O remetente existente lê
suas próprias credenciais só no momento de entrega.

Limite total do prompt: **24.000 caracteres**, incluindo instruções e até 2.800
caracteres do relatório anterior (não é um limite exato de tokens). Projetos com
falhas, mudanças e pendências entram primeiro; o JSON informa omissões. Histórico
local mantém todos os snapshots coletados. Modelo padrão `gpt-6-luna`, esforço
baixo, uma chamada por relatório preparado, sem fallback silencioso de modelo.

Codex CLI tem login ChatGPT verificado, API keys removidas do ambiente filho,
provider OpenAI e login ChatGPT forçados, configuração do usuário ignorada,
sessão efêmera, diretório temporário, sandbox read-only e shell/multi-agent
desativados. Documentos de projeto não são carregados. A saída usa JSON Schema
e valida zero ou uma próxima ação com projeto e motivo antes de preparar a entrega.
Credenciais e identificadores comuns são filtrados antes de persistir, enviar ao
modelo e entregar. Evite registrar segredos em assuntos de commits/planejamentos;
nenhum filtro de texto reconhece todo possível dado sensível.

Comparação com último snapshot anterior: HEAD, assinatura de estado/numstat local,
prioridade, planejamento e contagens concluídas/abertas. `unchanged_since` mede
ausência de mudança nos sinais coletados; não prova abandono. Alterações com o
mesmo numstat podem passar despercebidas. A primeira execução declara ausência
de histórico. Não apresenta commits locais como publicados.

## Operação

```powershell
# Sem modelo e sem mensagem; grava preview.json
panda py run-project pandagent daily_briefing.py --collect-only

# Usa a assinatura ChatGPT, sem mensagem nem marcar o dia como enviado
panda py run-project pandagent daily_briefing.py --preview

# Execução manual completa; no máximo uma entrega por data local
panda py run-project pandagent daily_briefing.py

# Testes isolados (nenhum acesso real ao modelo ou Telegram)
python -m unittest discover -s tests -v
```

Opções: `--registry`, `--state-dir`, `--codex`, `--model`, `--timeout` (240 segundos
por padrão). Modelo indisponível, falta de login ou franquia interrompem o fluxo;
nunca há fallback para API paga. `codex login` restaura a sessão quando necessário.

Histórico e logs ficam em `.daily-briefing/`, ignorado pelo Git:

- `history/AAAA-MM-DD.json`: snapshot, relatório e estado de entrega.
- `history/AAAA-MM-DD.txt`: mensagem legível.
- `preview.json`: última coleta ou prévia, fora do histórico de entrega.
- `briefing.log`: log com rotação de 500 KB, três backups, sem saída bruta do CLI.
- `run.lock`: lock do sistema operacional, liberado ao encerrar ou reiniciar.

Consultas Git: timeout de 12 segundos; coleta tem orçamento de 5 minutos, verificado
entre projetos (um projeto em curso pode excedê-lo pelos seus timeouts individuais).
Codex tem timeout e encerramento da árvore de processos. Telegram tem timeout de
10 segundos no remetente reutilizado. Falhas de um projeto são incluídas como
coleta indisponível, sem impedir os demais.

O journal grava `prepared` antes de enviar, `sending` **antes** da requisição e
`sent` depois de sucesso HTTP. Reinícios reutilizam `prepared` sem gastar modelo.
`sending` e `unknown` bloqueiam reenvios: Telegram sendMessage não tem chave de
idempotência; em falha ambígua, é impossível garantir simultaneamente entrega e
ausência de duplicatas. Preferimos não duplicar. Para recuperar, confira o chat;
só se a mensagem não tiver chegado, com a tarefa parada, altere manualmente
`delivery` para `prepared` no JSON daquele dia e execute novamente. Não apague o
histórico para tentar novamente.

Códigos de saída: 0 = sucesso/dia já entregue/fora da janela; 1 = erro anterior à
entrega; 2 = entrega incerta, sem reenvio automático. Mensagem manual completa
conta como o briefing daquele dia: o agendamento desse dia não a repete.

## Agendador de Tarefas do Windows

```powershell
.\scripts\register_daily_briefing.ps1 -PythonPath 'CAMINHO_ABSOLUTO_PYTHON.exe'
.\scripts\register_daily_briefing.ps1 -Status
.\scripts\register_daily_briefing.ps1 -Disable
```

Tarefa `PandaDailyBriefing`: diária às **06:00 no fuso local do Windows**, e no
logon do usuário atual. `StartWhenAvailable`, `IgnoreNew`, limite de 15 minutos,
até 3 novas tentativas a cada 10 minutos e funcionamento em bateria. Usa Python
absoluto, `pythonw.exe` se disponível, diretório explícito, usuário interativo com
privilégios limitados, sem pedir nem guardar senha Windows. Descobre Codex pelo
PATH ou instalação desktop em LocalAppData, inclusive versões novas do app.

Se o PC estiver desligado, executa quando ficar disponível **com o usuário logado**.
Logon depois de 06h recupera o briefing do dia; logon antes de 06h aguarda o
gatilho das 06h. Não gera vários relatórios retroativos após dias desligado.
Não roda antes do logon; esse modo preserva acesso às credenciais ChatGPT do
usuário. Trocar esse comportamento exige outra estratégia de sessão Windows.

## Referências oficiais

- [Autenticação Codex / ChatGPT](https://developers.openai.com/codex/auth)
- [Referência do CLI](https://developers.openai.com/codex/cli/reference)


## Resumo orientado a decisões (18/10/2026)

De terça a domingo, mensagem curta: mudanças concretas e seus efeitos (até três),
alertas que mudaram ou impedem o foco (até dois), acompanhamento da recomendação
anterior e zero ou uma próxima ação executável. Sem novidades, o relatório fica
curto; não precisa preencher seções com backlog antigo. Não usa contagens como
justificativa para prioridade, nem recomenda ações cujas pré-condições seguem
sem confirmação. A coleta continua documental/Git; não verifica serviços, execução
de testes ou estado de implantação. Uma afirmação em commit não comprova resultado.

Às segundas, a mesma entrega das 06h vira revisão semanal: usa os últimos sete
relatórios e um snapshot de até sete dias atrás (ou o primeiro disponível quando
o histórico é menor). Não há segundo envio nem novo agendamento. O histórico
passa a guardar `report_data`, incluindo a recomendação, e o foco usado. Relatórios
antigos continuam válidos; recomendações antigas não viram prioridade do usuário.
Datas com `previous_date` nunca devem ser chamadas de primeira medição.

O foco é opcional e explícito. Crie `.daily-briefing/focus.json` com:

```json
{"project": "pandapoints-dapp", "secondary_project": "rotman", "objective": "Experiência do cliente final e conteúdo"}
```

Pode conter só uma das chaves. `secondary_project` indica a segunda prioridade.
Foco definido pelo usuário em 18/10: DApp primeiro; Rotman em segundo lugar. `--focus-file` permite outro arquivo. Sem arquivo,
o foco fica vazio e a escolha considera continuidade recente. O foco declarado
vem primeiro, depois impedimentos desse foco, continuidade e backlog geral.
Nenhuma prioridade pessoal é inferida automaticamente.

`--preview` agora gera uma prévia nova mesmo se o resumo de hoje já foi enviado.
Não altera o histórico nem envia Telegram. Acompanhamento só pode declarar uma
recomendação concluída com evidência explícita, não porque sumiu da lista ou houve
um commit. Itens concluídos e assuntos novos são fornecidos como pistas; limites
na coleta podem impedir confirmar o resultado.
