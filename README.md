# Monitor de Injetoras

Painel web para acompanhar injetoras Chen Hsong em tempo real, lendo os dados
do servidor **OPC-UA do gateway Mega (CHL3200)**. Mostra estado da máquina,
produção, tempo de ciclo, temperaturas do canhão e alarmes, e guarda histórico
local. A ideia é ter dashboards no estilo do Things OS (Tomorrow Things), sem
depender de uma plataforma paga.

![Visão geral](docs/visao-geral.png)

> **Somente leitura.** O monitor só lê variáveis OPC-UA. Não existe nenhuma
> chamada de escrita no código, e um teste automático
> (`test_codigo_nao_escreve_na_maquina`) falha se alguém incluir uma.

## Telas

| Tela | O que mostra |
|---|---|
| Painel da máquina | Réplica das telas da IHM CHY (Início, Molde, Extrator, Macho, Injeção, Plast., Temp., Set rápido) com os valores reais do gateway |
| Visão geral | Peças em 8 h, último ciclo, refugo, alarmes ativos, canhão (zona 5 → bico), ciclo e peças por hora |
| Temperaturas | Real × programado por zona, com a faixa de tolerância da máquina; óleo hidráulico |
| Produção | Peças por intervalo, refugo, ciclo médio, meta da ordem, fases do último ciclo, pressão e colchão |
| Alarmes | Ativos agora, ranking por tempo parado, histórico com início e duração |
| Variáveis | As ~1000 variáveis do gateway, com busca |

Períodos: 1 h, 8 h, 24 h e 7 dias. Tema claro/escuro. Funciona no celular.

## Painel da máquina

![Réplica da tela Molde](docs/painel-molde.png)

Recria as principais telas do painel CHY (layout baseado nas fotos do painel e no
manual *Multifunctional Injection Molding Computer Operating Instructions*). Os
valores vêm do OPC-UA e atualizam a cada poucos segundos: a tela aberta pede as
suas variáveis em `GET /api/machines/{id}/values`, que as inclui na leitura rápida.

- Trocar de tela aqui **não** muda a tela do painel físico; nenhum valor é editável.
- Campos com **—** existem no painel, mas o gateway não publica o dado (posições
  em tempo real, delays, nível de acesso). Passe o mouse sobre um valor para ver
  a variável OPC-UA de origem.
- O número de estágios vem do byte baixo das variáveis `*StageSelect`
  (ex.: `HoldPresStageSelect = 131074` → 2 estágios).
- Modos com texto (ex.: `PlastMode 1 = Pos.`, `ColdMode 2 = Durant. Plast.`,
  `EjectMode 3 = Avanç.`) foram conferidos com as fotos; outros códigos aparecem como "modo N".

## Painel B&R (Euromap 63)

Máquinas com painel B&R (ex.: JM228) têm servidor OPC-UA próprio e publicam os
dados no padrão **Euromap 63** (`ns=6;s=::EM63Mapp:pEm63a.*` e `pEm63m.*`). Para
lê-las, use no `.env`:

```
MACHINE_PROFILE=em63
OPCUA_URL=opc.tcp://10.86.20.253:4840
```

O Monitor traduz os campos para os mesmos indicadores da CHY (ciclos, refugo,
tempo de ciclo, fases do ciclo, colchão, pressão, zonas do canhão com tolerância
e óleo). Diferenças: só aparecem as zonas ligadas no painel, não há bico separado,
o contador é de **ciclos** (`ActCntCyc`) e os alarmes vêm só do estado geral da
máquina (`ActStsMach = Error` vira o alarme "Máquina em erro"). A tela *Painel da
máquina* (réplica da IHM CHY) fica oculta nesse modo; os campos brutos aparecem em
*Variáveis* como `EM63.pEm63a.*`.

No lugar dela aparece a **Tela ao vivo**: a IHM real, pelo VNC do painel (porta
5900), dentro do navegador.

### Tela ao vivo: várias pessoas assistindo, um operador por vez

O painel B&R aceita **um cliente VNC só**. Por isso o Monitor é esse cliente (o
*hub*, `backend/app/vnc_hub.py`): ele mantém uma conexão com o painel, guarda a
imagem e a repassa para quantas pessoas quiserem assistir, pelo navegador (só com
login; a antiga porta VNC comum 5901, usada pelo Espelho IHM, não existe mais).

O papel vem do **login** (ninguém digita senha VNC no navegador). As senhas VNC do
cadastro ficam só entre o servidor e o painel:

| Senha do painel (cadastro) | Para quê |
| --- | --- |
| `vnc_view_password` (visualização) | O hub assiste quando ninguém opera |
| `vnc_control_password` (operação) | O hub troca para ela quando um técnico assume o controle |

Regras de segurança:

- **Enquanto ninguém opera, o hub fica ligado ao painel com a senha de
  visualização**: o próprio painel recusa qualquer toque.
- **Papel pelo login.** O navegador não digita senha VNC: o cliente (ou "ver como o
  cliente") só assiste; conta mãe e técnico podem pedir o controle.
- **Controle só com autorização.** Em máquina de cliente, o técnico só assume depois que o
  cliente clicar em *Autorizar suporte* (30 min). A conta mãe pode autorizar em nome do
  cliente, com motivo (fica destacado no registro e o cliente vê). Máquina em preparação
  (sem cliente) não precisa. Quando a autorização vence ou o cliente encerra, o controle
  volta para visualização em até 5 s.
- **Um operador por vez, com senha a cada vez.** O técnico clica em *Assumir controle* e
  confirma com a própria senha do Monitor (e o código, se usar 2º fator). O hub reconecta no
  painel com a senha de operação (a tela congela 1 a 2 s) e só então repassa cliques e
  teclas, e **só dessa pessoa**.
- Teclas e cliques de quem só assiste são descartados no servidor. A área de
  transferência nunca vai para o painel.
- **O controle volta sozinho** para visualização depois de `VNC_CONTROL_TIMEOUT`
  segundos sem uso (padrão 300), ou quando o operador libera ou fecha a página.
- Entradas, saídas, autorizações e trocas de controle ficam nos **registros** (auditoria),
  com quem fez e quando.
- As senhas ficam só no servidor (cadastro da máquina, em `data/monitor_config.db`);
  o navegador nunca as recebe. Sem a senha de visualização, a Tela ao vivo fica desligada.
- Quando ninguém está assistindo, o hub solta o painel depois de alguns segundos.

Com o Monitor ligado, não conecte o Espelho IHM (nem outro cliente VNC) direto no painel: o
painel aceita um cliente só e derrubaria um dos dois. Use a Tela ao vivo do Monitor.

Os dados de produção (OPC-UA) continuam **só leitura**: o controle remoto vale só
para a tela, e só com a senha de operação.

## Tela da Beckhoff

O painel Windows CE da Beckhoff só fala o protocolo fechado do CERHost (porta 987). O próprio
servidor do Monitor roda o `CERHOST.exe` no Wine, numa tela virtual, e a serve por VNC só em
`127.0.0.1`; o hub VNC consome essa tela como a de um painel B&R, com as mesmas regras (senha de
visualização, senha de operação, um operador por vez, registro):

```
Beckhoff :987 ── CERHOST.exe (Wine 32) em Xvfb + Openbox ── x11vnc (127.0.0.1) ── hub VNC ── navegador
```

No servidor (Debian/Ubuntu):

```bash
sudo dpkg --add-architecture i386 && sudo apt-get update   # Wine 32 bits
sudo apt-get install -y wine wine32:i386 xvfb openbox xdotool wmctrl x11vnc
```

No `.env`:

- `CERHOST_EXE=` caminho do `CERHOST.exe` (sem padrão; vazio = tela da Beckhoff desligada, com aviso).
- `CERHOST_DISPLAY=99` número da primeira tela virtual (Xvfb `:99`). Cada tela da Beckhoff
  aberta usa a sua, a menor livre a partir daí (`:99`, `:100`, ...).
- `CERHOST_MAX_SCREENS=2` quantas telas da Beckhoff podem estar abertas ao mesmo tempo (cada uma
  é um Wine + Xvfb + x11vnc no servidor). Acima disso, quem abrir vê "Limite de telas da Beckhoff
  abertas ao mesmo tempo. Tente de novo em alguns minutos." (WebSocket fechado com código 1013).
- `SCREEN_IDLE_SECONDS=120` tela ao vivo sem ninguém assistindo por esse tempo é fechada (na
  Beckhoff, a ponte é encerrada e a tela virtual liberada); abre de novo quando alguém voltar.
- `CERHOST_SCREEN=1920x1920x24` tamanho da tela virtual. O CERHost se ajusta sozinho ao tamanho do painel
  e só a janela dele é transmitida. Modo antigo (tela justa e janela maximizada): `CERHOST_SCREEN=800x1000x24`
  e `CERHOST_MAXIMIZE=1`.
- `CERHOST_WINEPREFIX=` prefixo Wine dedicado ao CERHost (opcional). Com ele, ao encerrar a
  ponte roda `wineserver -k` só nesse prefixo; vazio = usa o prefixo herdado e nunca roda
  `wineserver -k`.
- `CERHOST_PIDFILE=data/cerhost.pids` define a pasta onde cada ponte anota os pids dos processos
  que abriu, um arquivo por tela virtual (`data/cerhost_99.pids`, `data/cerhost_100.pids`...), para
  limpar as sobras se o Monitor cair sem desligar a ponte.

No cadastro da máquina `ads` (página **Máquinas**), **ligue a Tela ao vivo** (vem desligada na
Beckhoff). As senhas VNC do cadastro são opcionais: sem elas, a ponte gera as suas (8 caracteres
aleatórios, nunca na linha de comando nem no log). Elas valem só entre o Monitor e o x11vnc local.
A porta VNC do cadastro não é usada na Beckhoff: o servidor escolhe a porta local.

A ponte só existe enquanto alguém tem a tela da Beckhoff aberta (fecha `SCREEN_IDLE_SECONDS`
depois que o último sai). Ela sobe em segundo plano (a tela aparece quando o CERHost conectar;
os dados ADS são coletados o tempo todo, com ou sem tela) e reconecta
sozinha se o CERHost cair. O robô de teclado (xdotool) só digita o IP no diálogo de conexão,
**antes** de conectar, com o VNC desligado; depois disso nada é enviado à tela além do que o
operador fizer. Faltando alguma ferramenta ou o `CERHOST.exe`, o Monitor sobe normal, os dados
ADS seguem e a Tela ao vivo diz o que falta (`GET /api/vnc/status` traz `bridge.state` e
`bridge.error`). Operar só em contingência, com alguém no local.

Se o CERHost, o Xvfb, o Openbox ou o x11vnc morrer sozinho, o log do Monitor mostra qual foi, o
código de saída e as últimas linhas do que ele escreveu. Os processos da ponte morrem junto com o
Monitor e ficam anotados em `data/cerhost_<tela>.pids` (pasta do `CERHOST_PIDFILE`): se o Monitor cair feio
(`kill -9`, falta de memória), a próxima subida encerra as sobras dele antes de abrir a tela.
Se mesmo assim sobrar algo (a Tela ao vivo diz "a tela virtual :99 já está em uso"), com o
Monitor parado:

```bash
pkill -f 'x11vnc -display :99'; pkill -if 'cerhost\.exe'; pkill -f 'Xvfb :99'; rm -f data/cerhost_99.pids
```

(troque `:99` pela tela da mensagem; o Openbox da tela virtual sai sozinho quando o Xvfb sai.
Com `CERHOST_WINEPREFIX`, rode também `WINEPREFIX=<prefixo> wineserver -k`.)

## Máquinas

As máquinas são cadastradas na página **Máquinas** do Monitor (nome, tipo `chy`,
`em63`, `ads` ou `demo`, IP, portas, VNC e senhas), e a troca da máquina aberta
é feita ali, sem editar o `.env` nem reiniciar. Cada máquina tem seu próprio
histórico em `data/machines/<id>.db`.

Na **primeira subida**, com o cadastro vazio, o Monitor importa a máquina do
`.env` antigo (`OPCUA_URL`, `MACHINE_PROFILE`, `VNC_*` etc., ou uma `demo` com
`SIMULATE=1`) e copia o histórico existente. Variáveis novas no servidor:
`CONFIG_DB_PATH` (`data/monitor_config.db`), `MACHINES_DIR` (`data/machines`) e
`ADS_LOCAL_NET_ID` (AMS Net ID do servidor, para máquinas `ads`).
As senhas VNC nunca saem do servidor: a API só informa se existem.

## Como funciona

```
Injetora ──(porta 23)── Gateway Mega ──OPC-UA :4840── Backend (Python) ──WebSocket/REST── Navegador
                                                          │
                                                       SQLite (histórico)
```

- **Backend** (`backend/`, Python + FastAPI + asyncua): conecta no gateway, lê
  KPIs e alarmes a cada 5 s e todas as variáveis a cada 60 s, grava o histórico
  em SQLite, transforma cada alarme em evento (início/fim) e empurra os valores
  ao vivo por WebSocket. Reconecta sozinho se o Wi-Fi/4G cair.
- **Frontend** (`frontend/`, React + Vite + TypeScript + Recharts): os dashboards.
  Em produção, é compilado e servido pelo próprio backend (uma porta só).

O estado da máquina é estimado: **Em alarme** se houver alarme ativo,
**Produzindo** se o contador de peças subiu recentemente, **Parada** caso
contrário, e **Sem conexão** se o gateway não responder.

## Rodar

Pré-requisitos: Python 3.11+ e Node.js 20+. O PC precisa alcançar o gateway
(mesma rede, ou rota/túnel até ele).

```bash
git clone <este repositório>
cd monitor-injetoras
cp .env.example .env      # ajuste OPCUA_URL e MACHINE_NAME
./run.sh                  # abre em https://localhost:8000
```

Sem gateway por perto? Rode com dados simulados e 8 h de histórico fictício:

```bash
./run.sh --demo
```

A demo usa um cadastro e um histórico só dela (`data/demo_config.db`,
`data/demo_machines/`, `data/demo.db`), recriados a cada `--demo`; o cadastro
real (`data/monitor_config.db`) não é tocado. Ela cria uma conta mãe `demo` com
senha e 2º fator aleatórios, mostrados **só no terminal** (valem só para aquela demo).

### HTTPS

O `run.sh` sobe o Monitor só em HTTPS. Na primeira vez ele gera um certificado
próprio em `data/tls/` (fora do git), válido para `localhost`, `127.0.0.1` e os IPs da
máquina. O navegador avisa que o certificado não é de uma autoridade: aceite uma vez
por aparelho. Para gerar de novo (ex.: o IP do servidor mudou):

```bash
scripts/gerar_certificado.sh --forcar 10.210.0.50
```

### Link público para apresentação (Cloudflare Tunnel)

```bash
./run.sh --demo
cloudflared tunnel --url https://localhost:8000 --no-tls-verify
```

O túnel fica na mesma máquina, então o Monitor confia no IP real que ele envia
(`X-Forwarded-For`, só de `127.0.0.1`; ajuste em `FORWARDED_ALLOW_IPS`). Assim o
bloqueio de login conta as tentativas de quem tenta de verdade, e os registros
mostram o IP real. Use o link público só com a demo até o servidor definitivo.

### Desenvolvimento

```bash
# backend
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
# dados simulados com cadastro e histórico separados (não mexe no data/monitor_config.db)
SIMULATE=1 CONFIG_DB_PATH=data/dev_config.db MACHINES_DIR=data/dev_machines DB_PATH=data/dev.db \
  .venv/bin/uvicorn app.main:app --reload --port 8000

# frontend (outro terminal) — abre em http://localhost:5173
cd frontend && npm install && npm run dev
```

Testes (incluem um servidor OPC-UA falso que imita o gateway):

```bash
cd backend && .venv/bin/python -m pytest -q
```

## Primeiro acesso

A conta mãe (super-admin) só é criada por este comando, no servidor. Ele pede a
senha (mínimo 12 caracteres) e mostra um segredo para cadastrar no app
autenticador do celular; a conta só é gravada depois de você digitar o código.

```bash
cd backend && .venv/bin/python -m app.admin criar-mae --usuario higor --nome "Higor"
```

Esqueceu a senha ou perdeu o celular? Use `resetar-senha --usuario LOGIN` ou
`resetar-2fa --usuario LOGIN` (qualquer perfil; derrubam as sessões abertas).
Enquanto não houver conta mãe, o `run.sh` mostra esse comando ao subir.

## Acesso e perfis

| Perfil | Vê | Pode |
| --- | --- | --- |
| **Conta mãe** (só uma, com 2º fator obrigatório) | Todas as máquinas, com IP e portas | Tudo: clientes, usuários, cadastro de máquinas, registros; autorizar suporte em nome do cliente (com motivo) |
| **Técnico** | Máquinas de todos os clientes (filtro por cliente) e as em preparação | Testar máquinas; pedir o controle da tela quando o cliente autorizar, confirmando a própria senha |
| **Cliente** | Só as máquinas do cliente dele, sem IP, portas ou notas | Ver; autorizar o suporte remoto (30 min) e encerrar quando quiser |

- Máquina de outro cliente responde "Máquina não encontrada" (404), nunca "proibido".
- Sessão expira com 8 h sem uso e dura no máximo 24 h. Depois de 5 senhas erradas,
  espera de 30 s que dobra a cada erro (até 15 min).
- Desativar um usuário (ou o cliente dele) derruba as sessões e as telas abertas em até 10 s.
- Tudo fica nos **registros**: entrar, sair, cadastro, autorizações, quem abriu a tela,
  assumiu e devolveu o controle.
- A porta VNC direta para o Espelho IHM não existe mais: a tela ao vivo é só pelo navegador,
  com login.

### Instalação na fábrica do cliente (RUT / ZeroTier)

1. Firewall do ZeroTier no RUT: só o servidor do Monitor chega nas portas do painel
   (5900 VNC, 987 CERHost, 48898 ADS, 4840 OPC-UA). Nenhuma outra origem.
2. Senha VNC única por máquina (as B&R novas já saem da fábrica assim). Máquina sem senha
   aparece com o aviso "Painel sem senha VNC"; a senha é posta na visita de instalação.
3. Cadastrar a máquina "em preparação", testar, e só então vincular ao cliente.

## Configuração (`.env`)

| Variável | Padrão | Para quê |
|---|---|---|
| `OPCUA_URL` | `opc.tcp://10.202.148.102:4840` | Endereço do OPC-UA do gateway |
| `MACHINE_NAME` | `Injetora Chen Hsong (bancada)` | Nome no topo do painel |
| `POLL_SECONDS` | `2` | Intervalo de leitura enquanto alguém olha a máquina |
| `IDLE_POLL_SECONDS` | `10` | Intervalo de leitura sem ninguém olhando (economiza o 4G) |
| `VIEWER_LINGER_SECONDS` | `60` | Depois que o último sai, segundos até voltar ao intervalo ocioso |
| `FULL_POLL_SECONDS` | `60` | Intervalo de leitura completa |
| `SIMULATE` | `0` | `1` usa o simulador no lugar do gateway |
| `DB_PATH` | `data/monitor.db` | Arquivo do histórico |
| `RETENTION_DAYS` | `7` | Dias de histórico guardados |
| `MACHINE_PROFILE` | `chy` | `chy` (gateway CHL3200) ou `em63` (painel B&R Euromap 63) |
| `VNC_ENABLED` | `1` no `em63` | Mostra a Tela ao vivo (VNC do painel) |
| `VNC_HOST` / `VNC_PORT` | IP do OPC-UA / `5900` | Onde está o VNC do painel |
| `VNC_VIEW_PASSWORD` | vazio | Só na importação inicial; depois a senha fica no cadastro da máquina |
| `VNC_CONTROL_PASSWORD` | vazio | Senha VNC de operação (vazia = ninguém opera) |
| `VNC_CONTROL_TIMEOUT` | `300` | Segundos sem uso até o controle voltar a só visualização |
| `CONFIG_DB_PATH` | `data/monitor_config.db` | Cadastro de máquinas (SQLite) |
| `MACHINES_DIR` | `data/machines` | Histórico e cache de tags de cada máquina |
| `ADS_LOCAL_NET_ID` | vazio | AMS Net ID deste servidor (máquinas `ads`) |
| `CERHOST_EXE` | vazio | Caminho do `CERHOST.exe` (tela da Beckhoff; vazio = desligada) |
| `CERHOST_DISPLAY` | `99` | Primeira tela virtual (Xvfb) das pontes CERHost (uma por tela aberta) |
| `CERHOST_MAX_SCREENS` | `2` | Telas da Beckhoff abertas ao mesmo tempo |
| `SCREEN_IDLE_SECONDS` | `120` | Segundos sem ninguém até a tela ao vivo fechar (e a ponte sair) |
| `CERHOST_WINEPREFIX` | vazio | Prefixo Wine dedicado ao CERHost (opcional) |
| `CERHOST_PIDFILE` | `data/cerhost.pids` | Pasta dos pids das pontes (`cerhost_<tela>.pids`; limpa as sobras se o Monitor cair) |
| `COOKIE_SECURE` | `1` | Cookie de sessão só por HTTPS (desligue só em teste local sem HTTPS) |
| `SESSION_IDLE_HOURS` / `SESSION_MAX_HOURS` | `8` / `24` | Sessão expira sem uso / validade máxima |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | De onde aceitar o IP real (`X-Forwarded-For`): o túnel ou proxy local |
| `PORT` | `8000` | Porta do HTTPS (`run.sh`) |

## API

| Rota | Retorno |
|---|---|
| `GET /api/machines?client_id=` | Máquinas que o usuário pode ver, com status (`client_id=0` = em preparação) |
| `POST /api/machines`, `PUT/DELETE /api/machines/{id}` | Cadastro (só conta mãe; sem as senhas VNC) |
| `POST /api/machines/{id}/test` | Testa se a máquina responde na rede (conta mãe e técnico) |
| `GET /api/machines/{id}/info?as=cliente` | Nome, tipo, zonas do canhão, rótulos (`as=cliente`: como o cliente vê) |
| `GET /api/machines/{id}/live` | Estado + valores atuais dos KPIs |
| `GET /api/machines/{id}/history?tags=A,B&minutes=60` | Séries no tempo (reduzidas para ~300 pontos) |
| `GET /api/machines/{id}/production?hours=8` | Peças e refugo por intervalo, ciclo médio |
| `GET /api/machines/{id}/alarms?hours=24` | Alarmes ativos e eventos |
| `GET /api/machines/{id}/values?tags=A,B` | Valores atuais de tags específicas (usado pelo Painel da máquina) |
| `GET /api/machines/{id}/tags?q=temp` | Todas as variáveis com valor atual |
| `GET /api/machines/{id}/vnc/status?sid=…` | Papel da sessão, quem está operando, tempo restante, autorização de suporte; na Beckhoff, `bridge: {state, error}` |
| `POST /api/machines/{id}/vnc/control` | `{"sid", "action": "take" \| "release", "password", "code"}`: assumir (pede a própria senha a cada vez) ou liberar |
| `POST /api/machines/{id}/support` | Cliente autoriza o suporte (`{"minutes": 30}`); conta mãe só com `{"on_behalf": true, "reason": "…"}` |
| `DELETE /api/machines/{id}/support` | Encerra a autorização (cliente ou conta mãe); o controle volta na hora |
| `WS /ws/machines/{id}` | Valores ao vivo a cada leitura (enquanto aberto, a máquina lê no intervalo rápido) |
| `WS /ws/machines/{id}/vnc?sid=…` | Tela do painel (VNC, sem senha: o papel vem do login) |
| `POST /api/login`, `POST /api/login/code`, `POST /api/logout`, `GET /api/me` | Login (com o código do 2º fator, se houver) e sessão |
| `POST /api/me/password` | `{"current", "new"}`: trocar a própria senha (os outros navegadores saem) |
| `GET /api/clients`; `POST/PUT /api/clients[/{id}]` | Clientes (técnico só lista; criar e mudar só a conta mãe) |
| `GET/POST /api/users`, `PUT /api/users/{id}`, `POST /api/users/{id}/password` | Usuários (só conta mãe; sem senhas nem segredos na resposta) |
| `GET /api/audit?user_id=&client_id=&machine_id=&since=&until=&limit=` | Registros (só conta mãe) |

Máquina inexistente ou de outro cliente responde 404 em todas as rotas.

## Observações sobre os dados

- As variáveis ficam em `ns=1;s=<Nome>` no gateway (ex.: `ns=1;s=TempZ1Now`).
- Unidades e significados (s, bar, mm, °C) foram deduzidos pelos nomes.
  Confirme com a Chen Hsong antes de usar para decisões.
- `Temp*Now` é a temperatura real, `TempZ*` o setpoint e `MinTemp*`/`MaxTemp*`
  a tolerância abaixo/acima.
- Na bancada, sem a máquina produzindo, os valores reais ficam em zero. É
  normal: os gráficos se preenchem quando a injetora roda.
- A primeira conexão mapeia todas as variáveis e guarda a lista em
  `data/tags_cache.json`; apague esse arquivo se o gateway mudar.

## Próximos passos

- Várias máquinas (um coletor por gateway) e tela de frota.
- Acesso remoto pelo túnel (WireGuard/Teltonika) até o gateway.
- Exportar CSV/Excel por turno.
