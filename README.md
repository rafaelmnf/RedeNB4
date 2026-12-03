# RedeNB4

Monitoramento em tempo real da frequência cardíaca (BPM) das pulseiras **Polar Verity Sense**, usando **APs Aruba** (InstantOS 8.10) como receptores BLE. Os APs encaminham os advertisements das Polar por WebSocket para o servidor. O servidor decodifica os frames, grava as leituras no PostgreSQL e serve um site com login, onde dá para cadastrar pulseiras e pessoas, acompanhar o BPM ao vivo e receber alertas.

```
Pulseira Polar ──BLE adv──► APs Aruba (cluster) ──WebSocket :8765──► redenb4 ──► PostgreSQL (Docker)
                                                                        │
                                                        navegador ◄─────┘  site + API :8000 (login)
```

- **Backend** (`backend/`): Python 3.14, FastAPI, SQLAlchemy async, Alembic, gerenciado com **uv**. É um processo só, que recebe os dados dos APs e serve o site.
- **Frontend** (`frontend/`): React, TypeScript, Vite, Mantine e uPlot. O build vira arquivos estáticos servidos pelo próprio backend e funciona **offline**, sem CDN.
- **Banco**: PostgreSQL 17 no Docker. Só o banco roda no Docker.
- Interface, mensagens e log em português. Horários gravados em UTC e exibidos no fuso de São Paulo.

Validado com o hardware real: 2 APs AP-335 no mesmo cluster e 2 Polar Verity Sense.

## Funcionalidades

- **Pulseiras:** cadastradas pelo MAC. O servidor passa a aceitar os dados na hora, sem reiniciar.
- **Pesquisadores e vínculo:** quem está usando cada pulseira, com histórico de uso.
- **Experimentos:** organizados por laboratório, com período e participantes.
- **Dashboard ao vivo:**
  - um card por pulseira, com BPM, gráfico, zona, sinal e último contato;
  - filtro por zona.
- **Zonas:** com vários APs, cada pulseira é atribuída ao AP mais próximo, sem leituras duplicadas.
- **Alertas:**
  - **tipos:** BPM alto, BPM baixo, sem sinal e fora do braço;
  - **avisos:** banner em todas as páginas e card vermelho;
  - **reconhecimento** de alertas.
- **Usuários:**
  - papéis **admin** e **leitor**;
  - **auditoria** de quem fez o quê.
- **Retenção:** as leituras com mais de 2 dias são apagadas sozinhas.

## Pré-requisitos

- [uv](https://docs.astral.sh/uv/)
- Docker Desktop
- Node.js, só na máquina onde o frontend é compilado

## Instalação e primeira execução

```powershell
# 1. Configuração: copie e ajuste (senhas, TOKEN_AP, SEGREDO_SESSAO)
Copy-Item .env.example .env

# 2. Banco
docker compose up -d db

# 3. Backend: dependências e tabelas
cd backend
uv sync
uv run alembic upgrade head

# 4. Frontend: compila o site (gera frontend/dist)
cd ..\frontend
npm ci
npm run build

# 5. Primeiro usuário, admin (a senha é pedida sem aparecer na tela)
cd ..\backend
uv run redenb4 criar-usuario --admin --email seu.nome@cnpem.br --nome "Seu Nome"

# 6. Sobe tudo: APs na 8765, site em http://127.0.0.1:8000
uv run redenb4
```

**Para atualizar uma instalação existente:** pare o servidor e rode `uv sync`, `uv run alembic upgrade head` e `npm run build`. Depois suba o servidor de novo.

> A porta do banco no host é a **5434** (`DB_PORTA`), porque a 5432 é do PostgreSQL instalado no Windows e a 5433 é de outro projeto no Docker. Nas URLs, use `127.0.0.1`, não `localhost`: no Windows, o `localhost` pode ir para o IPv6 e cair em outro serviço.

> No Windows, o `uv run redenb4` em execução trava o `redenb4.exe`. Pare o servidor antes de rodar `uv sync`.

## Configuração

### `.env` (modelo: `.env.example`)

| variável | padrão | para que serve |
|---|---|---|
| `POSTGRES_*`, `DB_PORTA`, `DATABASE_URL`, `TEST_DATABASE_URL` | porta `5434` | banco da aplicação e banco dos testes |
| `PORTA_AP` / `PORTA_WEB` | `8765` / `8000` | onde os APs conectam e onde fica o site |
| `TOKEN_AP` | vazio | `endpointToken` esperado nos frames do AP. Vazio = aceita qualquer cliente |
| `SEGREDO_SESSAO` | — | assina o cookie de login. **Use um valor aleatório**; trocar desloga todo mundo |
| `DOMINIO_EMAIL` | `cnpem.br` | domínio exigido nos e-mails de pesquisadores e usuários (subdomínios valem) |
| `OFFLINE_APOS_S` | `15` | segundos sem contato até o card ficar cinza ("sem sinal") |
| `BPM_MIN`, `BPM_MAX`, `ALERTA_DURACAO_S`, `SEM_SINAL_ALERTA_S`, `FORA_DO_BRACO_ALERTA_S` | `50`, `150`, `10`, `30`, `60` | valores **iniciais** dos limites de alerta. Depois, eles são editados na tela Limites |
| `RETENCAO_LEITURAS_DIAS` | `2` | idade máxima das leituras de BPM. `0` = guarda tudo |
| `APS_ARQUIVO` | `aps.yaml` | arquivo com os APs e as zonas |
| `ZONA_HISTERESE_DB`, `ZONA_CONFIRMACAO_S`, `ZONA_PERDA_S` | `6`, `4`, `6` | regras de troca de zona (ver [Vários APs e zonas](#vários-aps-e-zonas)) |

Para gerar valores aleatórios: `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

### `aps.yaml`: APs e zonas

Cada AP cobre uma **zona**, uma área que pode abranger vários laboratórios:

```yaml
aps:
  - mac: "90:4c:81:ce:10:e6"   # MAC de rede do AP (etiqueta / "show ap")
    nome: AP-NB4-01
    zona: "Zona 1"
  - mac: "90:4c:81:ce:52:ee"
    nome: AP-NB4-02
    zona: "Zona 2"
```

Depois de mudar o arquivo, reinicie o servidor.

### AP Aruba (perfil IoT)

Todos os APs do cluster usam o mesmo perfil de IoT, e cada AP abre a própria conexão com o servidor:
- **endpoint:** `endpointURL ws://192.168.50.10:8765/telemetry`, com `transportInterval 2`;
- **filtro da Polar:** `companyIdentifierFilter 006B` e `perFrameFiltering`. O AP só encaminha advertisements da Polar;
- **token:** `endpointToken` igual ao `TOKEN_AP` do `.env`. Para trocar: `iot transportProfile <perfil>` → `endpointToken <valor>`;
- **comandos:** o servidor nunca manda nada ao AP. Cadastrar a pulseira no site é o que basta.

## Usuários e login

Ninguém entra no site sem login, e isso vale para as páginas, para a API e para o WebSocket. O login é o **e-mail CNPEM** e a senha (mínimo de 8 caracteres).

| papel | pode |
|---|---|
| **admin** | tudo: cadastrar, editar, vincular pulseiras, alterar limites, gerenciar usuários e ver a auditoria |
| **leitor** | ver tudo (Dashboard, Pulseiras, Pesquisadores, Experimentos, Alertas, Limites) e **reconhecer alertas**, sem editar nada |

**A sessão não expira.** Depois de entrar, a pessoa fica logada até clicar em **Sair**, mesmo que o servidor ou o navegador sejam reiniciados. O monitor da sala não cai sozinho. Para cortar o acesso de alguém, use a tela **Usuários**:
- **desative** o usuário; os navegadores dessa pessoa voltam para o login em até 1 minuto;
- **redefina a senha**;
- ou use **Sair de todos os dispositivos**.

```powershell
cd backend
uv run redenb4 criar-usuario --admin --email fulano@cnpem.br --nome "Fulano"   # sem --admin = leitor
uv run redenb4 redefinir-senha --email fulano@cnpem.br                        # esqueceu a senha
```

Cada pessoa troca a própria senha pelo menu com o nome dela, no topo. Há também algumas proteções:
- o último admin ativo não pode ser desativado nem rebaixado;
- ninguém desativa a si mesmo;
- depois de 5 senhas erradas seguidas, o login daquele e-mail fica bloqueado por 1 minuto.

A tela **Auditoria** (só admin) registra quem fez o quê:
- logins, inclusive as tentativas com senha errada;
- cadastros, edições e remoções;
- vínculos;
- alterações de limites;
- reconhecimento de alertas;
- gestão de usuários.

Os registros nunca são apagados, e senhas nunca aparecem neles.

## Uso

### Pulseiras

1. Entre como admin, abra **Pulseiras** e clique em **Cadastrar pulseira**.
2. Informe o MAC. São aceitos `AA:BB:CC:DD:EE:FF`, `aa-bb-…`, `aabb.ccdd.eeff` e `aabbccddeeff`, e tudo é salvo como `AA:BB:CC:DD:EE:FF`. O apelido é opcional.
3. A partir desse momento, o servidor aceita os dados dela, sem reiniciar.

Desativar ou remover a pulseira faz o servidor parar de aceitar os dados dela. Se a pulseira tiver histórico, a remoção só a arquiva. Cadastrar o mesmo MAC de novo restaura o registro.

Se uma Polar não cadastrada estiver ao alcance, o log mostra `Pulseira Polar NÃO cadastrada detectada: <MAC>`. Para importar um `device_macs.json` antigo, use `uv run redenb4 importar-macs`.

### Pesquisadores e vínculo

1. Em **Pesquisadores**, cadastre quem vai usar as pulseiras. Nome e e-mail CNPEM (único) são obrigatórios; nascimento e observações são opcionais.
2. Em **Pulseiras**, clique em **Vincular** (ícone de pessoa) e escolha quem está com a pulseira. O vínculo começa no clique, e cada leitura de BPM passa a ser gravada com ele.
3. **Desvincular** encerra o uso. O ícone de relógio mostra quem já usou cada pulseira e quando.

Regras:
- uma pulseira fica com no máximo uma pessoa por vez, e uma pessoa com no máximo uma pulseira. O banco garante isso, inclusive no histórico;
- desativar ou remover a pulseira, ou desativar a pessoa, **encerra o vínculo automaticamente**;
- quem já usou pulseira ou participa de experimento não pode ser excluído, só desativado;
- os vínculos nunca são apagados; eles só recebem o horário de fim.

### Laboratórios e experimentos

Na aba **Experimentos**, cadastre os laboratórios (botão **Laboratórios**) e os experimentos de cada um. Cada experimento tem nome, descrição, início, fim opcional e as pessoas envolvidas.
- A situação é calculada pelas datas: *agendado*, *em andamento* ou *encerrado*. **Encerrar** grava o fim como agora.
- A lista sai agrupada por laboratório e tem filtros por laboratório e por situação.
- O experimento **não se liga à pulseira**: uma pessoa pode estar em vários experimentos e zonas ao mesmo tempo.
- Excluir um experimento apaga só a lista de participantes. Um laboratório com experimentos não pode ser excluído.

### Dashboard (tempo real)

A página inicial mostra um card para cada pulseira ativa e se atualiza sozinha, sem recarregar a página. Cada card mostra:
- quem está usando a pulseira, ou "Não vinculada";
- o BPM em destaque e um gráfico de 1, 5 ou 15 minutos;
- a **zona** (com o nome do AP no tooltip), o RSSI, a distância estimada e o último contato.

O card muda de aparência conforme o estado:

| aparência | estado |
|---|---|
| **vermelho** | há um alerta aberto |
| **cinza** ("sem sinal") | nenhum contato há mais de `OFFLINE_APOS_S` segundos |
| **amarelo** | fora do braço (BPM 0) |
| "sem dados" | a pulseira ainda não mandou nada desde que o servidor subiu |

No topo ficam:
- o selo **Ao vivo** / **Reconectando…**;
- os contadores de pulseiras;
- a janela do gráfico;
- quando há mais de uma zona, os botões de filtro **Todas / Zona 1 / Zona 2 / Sem zona**.

Se o servidor cair, o site reconecta sozinho e completa os gráficos com o que está no banco.

Clicando em um card, abre o **detalhe da pulseira**, que mostra:
- o gráfico ao vivo dos últimos 15 minutos;
- o histórico de 1 h ou 24 h (média, com uma faixa de mínimo e máximo);
- quem já usou a pulseira.

O botão no canto superior direito alterna entre o tema claro e o escuro.

### Alertas

Os alertas valem só para **pulseiras vinculadas a alguém**.

| alerta | dispara quando | termina quando |
|---|---|---|
| **BPM alto** | o BPM fica acima do máximo por *tempo fora da faixa* segundos seguidos | chega uma leitura dentro da faixa |
| **BPM baixo** | o BPM fica abaixo do mínimo pelo mesmo tempo (BPM 0 não conta) | chega uma leitura dentro da faixa |
| **Sem sinal** | a pulseira passa *sem sinal* segundos sem enviar nada | a pulseira volta a enviar |
| **Fora do braço** | a pulseira marca BPM 0 por *fora do braço* segundos | chega um BPM maior que zero |

Detalhes:
- Uma leitura de volta à faixa zera a contagem. O alerta guarda o pico (ou o vale) atingido.
- O alerta aparece num **banner no topo de todas as páginas**, e o card da pulseira fica vermelho.
- **Reconhecer** tira o alerta do destaque e registra quem reconheceu. O alerta continua aberto até a condição acabar.
- Desvincular a pulseira encerra os alertas dela.
- Os limites são globais e ficam na tela **Limites**. As mudanças valem na hora.
- A tela **Alertas** lista os alertas em andamento ou todos. Cada alerta também vai para o log.
- Se o servidor reiniciar, os alertas abertos são encerrados. Os que continuarem valendo reabrem quando a pulseira voltar a mandar dados.

### Vários APs e zonas

Quando dois APs ouvem a mesma pulseira, o mesmo advertisement chega duas vezes. O servidor escolhe um AP "dono" para cada pulseira: o mais próximo, pelo sinal suavizado (RSSI). **Só as leituras desse AP são usadas**, então não há leitura duplicada no banco, nos gráficos nem nos alertas. A zona da pulseira é a zona desse AP.

A pulseira troca de zona quando:
- outro AP passa a ouvi-la pelo menos `ZONA_HISTERESE_DB` dB melhor, sem parar, por `ZONA_CONFIRMACAO_S` segundos;
- ou o AP atual deixa de ouvi-la por `ZONA_PERDA_S` segundos.

Essa margem evita que a zona fique pulando quando a pessoa está parada na fronteira entre dois APs. Se a troca demorar, diminua os valores; se a zona oscilar, aumente. Quando a pulseira acaba de aparecer, o AP claramente mais próximo assume na hora.

O log mostra:
- cada AP que conecta, por exemplo `AP 90:4C:81:CE:10:E6 em 192.168.50.2 identificado: AP-NB4-01 (Zona 1)`;
- cada troca de zona, por exemplo `mudou de zona: Zona 1 → Zona 2`.

Um AP que não estiver no `aps.yaml` funciona normalmente, mas as pulseiras que ele ouvir aparecem como "sem zona", e o log avisa. Se um AP do cluster não aparecer no log, confira se o rádio BLE dele está ligado e se ele alcança `192.168.50.10:8765`.

## Retenção das leituras

As leituras de BPM com mais de `RETENCAO_LEITURAS_DIAS` dias (padrão **2**) são apagadas quando o servidor sobe e depois a cada hora. A limpeza é feita em lotes, sem atrapalhar a gravação.

Só as leituras saem. Pulseiras, pessoas, vínculos, experimentos, alertas e auditoria ficam. Por isso, os gráficos de histórico alcançam no máximo esse período.

O Postgres reaproveita o espaço liberado, então a tabela para de crescer, mas não encolhe no disco. Para devolver o espaço ao sistema, rode `VACUUM FULL leituras_bpm` com o servidor parado.

## Backup

```powershell
docker compose exec -T db pg_dump -U redenb4 -Fc redenb4 > backup_redenb4.dump
# restaurar:
docker compose exec -T db pg_restore -U redenb4 -d redenb4 --clean < backup_redenb4.dump
```

Não há rotina automática. Agende o comando acima, por exemplo no Agendador de Tarefas do Windows, se precisar.

## Relógio

Os horários das leituras são os do servidor: o relógio do AP está atrasado e não é usado. Numa rede isolada, sem NTP, o relógio do Windows deriva com o tempo. Configure um servidor NTP local ou ajuste a hora periodicamente.

## Testar sem hardware: simulador

O simulador gera frames no mesmo formato do AP e os envia para a porta 8765, passando pelo parser real:

```powershell
cd backend
uv run redenb4 simular --n 5 --cadastrar                     # 5 pulseiras fake, cadastradas direto no banco
uv run redenb4 simular --n 4 --cadastrar --alto 1 --baixo 2 --fora 3 --sumir 4 --sumir-apos 30   # alertas
uv run redenb4 simular --n 3 --cadastrar --aps 2 --andar 1   # 2 APs; a pulseira 1 muda de zona a cada ~30 s
```

| opção | efeito |
|---|---|
| `--n N` | quantidade de pulseiras |
| `--cadastrar` | cadastra os MACs simulados no banco |
| `--alto N…` / `--baixo N…` | o BPM vai para ~170 / ~40 |
| `--fora N…` | BPM 0 (fora do braço) |
| `--sumir N…` | não envia nada; com `--sumir-apos S`, envia por S segundos e depois para |
| `--aps N` | simula N APs, com os MACs do `aps.yaml`, na ordem, e uma conexão cada |
| `--andar N…` | pulseiras que vão e voltam entre os APs |
| `--intervalo S` | segundos entre frames (padrão 1) |

Lembre que só pulseiras **vinculadas** geram alerta.

## Desenvolvimento

```powershell
# Backend
cd backend
uv run pytest                          # testes; os de banco precisam do docker compose up -d db
uv run ruff check src tests alembic

# Frontend com recarga automática em http://127.0.0.1:5173
# (o Vite repassa /api e /ws para o backend na 8000, que precisa estar rodando)
cd frontend
npm run dev
npm run gerar-api                      # depois de mudar a API: regera os tipos TypeScript
npm run build
```

Diagnóstico com o AP real:

```powershell
uv run redenb4 servidor --dump   # cabeçalho do 1º frame de cada AP + árvore protobuf das 3 primeiras entradas Polar
uv run redenb4 servidor --raw    # grava os frames em raw_frames.bin
```

O servidor original `App/servidor_ws.py` continua como teste básico, sem banco: imprime o BPM e grava um CSV. Ele usa a porta 8765, então pare o `redenb4` antes:

```powershell
cd backend
uv run --no-sync python ..\App\servidor_ws.py          # ou --dump / --raw
```

Os scripts antigos de experimentação estão em `scripts/diagnostico/`. Os que falam BLE direto com a pulseira precisam do `bleak`, que o uv instala só para aquela execução:

```powershell
cd backend
uv run --no-sync --with bleak python ..\scripts\diagnostico\discover_polar.py
```

## Estrutura

```
aps.yaml                APs e zonas
.env.example            modelo de configuração
docker-compose.yml      só o PostgreSQL (porta 5434)
deploy/initdb/          scripts da criação do volume (cria o banco de testes)
backend/
  alembic/versions/     migrações 0001–0007
  src/redenb4/
    dominio/            regras puras: MAC, leitura, sinal, seletor de zona, alertas, APs, senhas
    ingestao/           parser do protobuf do Aruba, servidor WS dos APs, allowlist dinâmica
    servicos/           pipeline, gravação em lote, vigia, broadcaster, alertas, limpeza
    db/                 modelos SQLAlchemy e repositórios
    api/                FastAPI: rotas REST, WebSocket ao vivo, login, serve o frontend
    simulador.py        simulador de pulseiras e APs
  tests/                pytest (unitários + integração com o banco de testes)
frontend/src/
  aoVivo/               conexão WebSocket e estado ao vivo
  sessao/               login e rotas protegidas
  api/                  cliente e hooks da API (tipos gerados do OpenAPI)
  componentes/, paginas/, util/
App/servidor_ws.py      servidor antigo (CSV), mantido como teste básico
scripts/diagnostico/    scripts antigos de experimentação BLE
```
