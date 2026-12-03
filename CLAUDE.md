# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Real-time heart-rate (BPM) monitoring for **Polar Verity Sense** armbands, using a cluster of **Aruba APs** (InstantOS 8.10, AP-335) as BLE receivers. Each AP streams BLE telemetry over WebSocket to the backend, which decodes it, picks the closest AP per armband (zone), stores readings in PostgreSQL and serves a React site with login, live dashboard, alerts and audit log.

**Status: finished and validated on real hardware**: 2 APs in one cluster plus 2 Polar armbands, on 2026-11-26 and 2026-12-03. Changes from here on are maintenance or new requests.

Conventions:
- Code, comments, UI and console/log output are in **Portuguese**. Keep that convention.
- In the UI, an AP's area is a **"zona"**, never a "sala": one AP may cover several labs.

The AP filters on its side (IoT profile: `companyIdentifierFilter 006B` + `perFrameFiltering`), so it forwards only Polar advertisements. The server never sends commands to the AP (no GATT / bleConnect). Registering a MAC in the database is all it takes for the server to accept an armband. `manual AP aruba.pdf` is only the 330-series install guide.

## Commands

The project runs on Windows.
- **Backend:** use **uv** (never pip or venv directly).
- **Docker:** only the database runs there. Host port is **5434**: a native Windows Postgres holds 5432 and another project's container holds 5433. Use `127.0.0.1`, not `localhost`.
- **Config:** `.env` at the repo root (template: `.env.example`) plus `aps.yaml` (APs and zones).

```powershell
docker compose up -d db
cd backend
uv sync
uv run alembic upgrade head            # migrations 0001–0007
uv run redenb4                         # AP ingest ws :8765 + site/API http :8000 (one process)
uv run redenb4 servidor --dump|--raw   # header of 1st frame per AP + protobuf of 3 Polar entries / save frames
uv run redenb4 criar-usuario --admin --email E --nome N   # password via getpass; without --admin = leitor
uv run redenb4 redefinir-senha --email E
uv run redenb4 simular --n 3 --cadastrar [--alto N..] [--baixo N..] [--fora N..] [--sumir N.. --sumir-apos S] [--aps 2 --andar N..]
uv run redenb4 importar-macs           # legacy device_macs.json -> DB
uv run pytest                          # DB tests use TEST_DATABASE_URL (redenb4_test, created by deploy/initdb); skipped if DB down
uv run pytest tests/test_seletor.py::test_troca_so_depois_da_confirmacao
uv run ruff check src tests alembic

cd frontend
npm run build                          # tsc + vite -> frontend/dist (served by FastAPI)
npm run dev                            # :5173, proxies /api and /ws to :8000
npm run gerar-api                      # regenerate src/api/schema.d.ts from the FastAPI OpenAPI
```

Gotchas:
- **TypeScript is pinned to 6.x:** openapi-typescript needs the JS compiler API that TS 7 dropped. `frontend/.npmrc` sets `legacy-peer-deps`, because openapi-typescript's peer is TS 5.
- **Locked `redenb4.exe`:** on Windows a running `uv run redenb4` locks it. Stop the server before `uv sync` or a pyproject change, or use `uv run --no-sync`. `npm run gerar-api` calls `uv run` too.
- **Logged-in API calls:** the whole API requires login. Tests log in via `tests/ajudantes.py` (`criar_usuario_teste`, `entrar`). For manual checks against a running server, create a temporary user with `criar-usuario --senha ...` and delete it afterwards.
- **No sharing the real ports:** when the user's server holds 8000/8765, test on `PORTA_WEB=8001`/`PORTA_AP=8766`. Clean up any test data you create in the main DB.

## Architecture

Single process: `api/app.py` lifespan wires everything. The layers are separate modules, so ingest could become its own process later.

### Ingest (`ingestao/`)

- **`aruba_parser.py`**: schema-less protobuf parser.
  - **Frame top level:** [1] meta (`endpointToken` at [1]→[2]); [2] AP info ([1] MAC text, [2] MAC bytes, [3] IP, [5] model, [6] firmware); [6] one entry per device.
  - **Entry:** [1] MAC, [2] 0, [3] advertisement, [4] RSSI (sint32 ZigZag), [5] 0, [6] the AP's BLE radio MAC.
  - **BPM:** manufacturer data AD `0xFF`, company `0x006B`, payload byte 15.
  - **Functions:** `achar_nos_com_macs()` walks the frame once; `extrair_ap()` reads the header; `extrair_token()`.
  - Non-strict parsing tolerates frames the AP truncates at ~4096 bytes. `tests/test_parser.py` holds real captures.
- **`servidor_ap.py`**: `websockets` server, one connection per AP.
  - **Token:** `endpointToken` is checked against `TOKEN_AP` (empty = disabled); a mismatch closes with 1008.
  - **AP identity:** the AP is identified by its **network MAC from header [2]**, the same MAC as in `aps.yaml`. Unknown APs get an auto-row "sem zona" plus a log warning. The BLE radio MAC is stored only in `aps.radio_ble`.
  - **Time:** server time is used, because the AP clock is ~6 months off.
  - **Unregistered Polars** are logged.
- **`allowlist.py`**: in-memory MAC → `PulseiraAceita` (pulseira + active `atribuicao_id` + pesquisador name), loaded by `repos/pulseiras.listar_ativas()`.
  - DB triggers `NOTIFY` `pulseiras_alteradas` and `atribuicoes_alteradas`. `escutar()` holds a `LISTEN` connection with auto-reconnect, plus a 60 s safety reload.
  - Listeners (`ao_mudar`) are only called when the content actually changed.

### Processing (`dominio/` is pure; `servicos/` has I/O)

- **`dominio/seletor.py` `Seletor`** (zones): each pulseira has an **owner AP**, chosen by an EMA RSSI per AP.
  - **Only the owner's readings pass.** The same advertisement heard by two APs is stored once, and an identical payload is also dropped at a handover.
  - **Switch** when another AP is better by `ZONA_HISTERESE_DB` (6) for `ZONA_CONFIRMACAO_S` (4 s), or when the owner hasn't heard the pulseira for `ZONA_PERDA_S` (6 s).
  - **First sight:** in the first `confirmacao_s`, a clearly better AP takes over at once, without counting as a zone change.
  - Emits `MudancaZona`. With one AP, everything passes.
- **`dominio/aps.py`**: `ler_config_aps`/`carregar_arquivo_aps` validate `aps.yaml` (raises `ConfigApsInvalida`) and define `InfoAp(nome, zona)`.
  - On startup the file is synced into `aps` (`repos/aps.sincronizar_com_arquivo`; the file wins).
  - `pipeline.aps: dict[ap_id, InfoAp]` feeds the UI.
- **`servicos/pipeline.py`**: Seletor → in-memory `StatusPulseira` → `GravadorLote`.
  - Every advertisement updates the last contact; only identical payloads skip storage.
  - **BPM 0 = "fora do braço":** status only, not stored.
  - Each stored reading carries the current `atribuicao_id` and the owner `ap_id`.
  - A zone change is logged and emits `status`. Events go to listeners via `ao_evento`.
- **`servicos/gravador.py`**: buffered `COPY` into `leituras_bpm` through a dedicated asyncpg connection.
- **`servicos/limpeza.py`**: deletes `leituras_bpm` rows older than `RETENCAO_LEITURAS_DIAS` (default 2; 0 = keep all) on startup and hourly. It works in `ctid` batches over the BRIN index on `ts`. Only readings are deleted.
- **Live updates:**
  - **`servicos/broadcaster.py`:** one bounded queue per browser. A full queue → `DESCONECTAR`; the client reconnects and gets a snapshot.
  - **`servicos/vigia.py`:** ticks every 1 s, publishes only online↔offline transitions (`OFFLINE_APOS_S`) and drives the time-based alerts.
- **Alerts:**
  - **`dominio/alertas.py` `MotorAlertas`** is pure; time comes from readings and from `verificar(agora, contatos)`. Rules:
    - bpm_alto / bpm_baixo after `duracao_s` of consecutive out-of-range readings; one in-range reading resets or ends it; the extreme value is tracked; BPM 0 is not "baixo";
    - sem_sinal is based on the status' last contact;
    - fora_do_braco after a prolonged BPM 0;
    - only pulseiras with an atribuição trigger alerts;
    - a vínculo change closes them.
  - **`servicos/alertas.py` `ServicoAlertas`:** persists in order (unique open alert per `(atribuicao_id, tipo)`), keeps open alerts in memory for the snapshot and publishes `{"tipo":"alerta","evento":inicio|atualizacao|fim|reconhecido}`.
  - **`limites`:** a single row, seeded from `.env`, edited via `PUT /api/limites`.
  - Open alerts are closed on startup. Alerts are never deleted. There is no sound (user's choice).

### API (`api/`)

- **`api/app.py`:**
  - loads `aps.yaml`; builds the allowlist, pipeline, broadcaster, vigia, alert motor/service and cleanup task;
  - serves `frontend/dist` with SPA fallback for non-`/api`, non-`/ws` paths;
  - rejects mutations whose `Origin` ≠ `Host`;
  - warns at startup if there are no users or `SEGREDO_SESSAO` is a default value.
- **Live data:**
  - **`api/ao_vivo.py`** builds `CartaoSaida`: one per active pulseira, with never-seen ones as `sem_dados`; it includes `ap` (AP name) and `zona`;
  - **`GET /api/status`** returns the same cards;
  - **`WS /ws/ao-vivo`** (`routers/ao_vivo.py`) sends a snapshot (cards + open alerts) on connect and on the client message `{"tipo":"snapshot"}`, then `leitura`/`status`/`cadastro`/`alerta`.
- **Charts:** `GET /api/leituras/recentes` (raw, ≤60 min) and `GET /api/leituras` (`date_bin` avg/min/max, auto step ≤ ~720 points).
- **Auth:**
  - **Model:** `usuarios` (login = CNPEM e-mail, argon2 via `dominio/senhas.py`, `papel` admin|leitor, `versao_sessao`).
  - **Session:** no sessions table and **no time expiry** (user's choice). `api/sessao.py` issues the signed cookie `redenb4_sessao` = `{uid, v}` (itsdangerous, `SEGREDO_SESSAO`, HttpOnly, SameSite=Lax, 10-year max-age).
  - **Validity:** a request is valid only if the user is active and `v == versao_sessao`. That version is bumped on deactivate, password change/reset and "sair de todos".
  - **`api/deps.py`:** `usuario_atual` (401) on every router; `exigir_admin` (403); `admin_auditado(acao, entidade, param_id)`, a yield dependency on each mutating route that requires admin and, only if the route succeeds, writes the `auditoria` row (path id + JSON body, passwords masked).
  - **Leitor** reads everything and acknowledges alerts (`reconhecido_por` = "Nome <email>").
  - **WebSocket:** the cookie is checked on connect and every 60 s; invalid sessions are closed with **4401**.
  - **Protections:** the last active admin can't be demoted or deactivated; nobody deactivates themselves; 5 wrong passwords block that e-mail for 1 min (in memory).
- **Routers** (`api/routers/`): auth, usuarios, auditoria, pulseiras, pesquisadores, atribuicoes, laboratorios, experimentos, limites, alertas, leituras, ao_vivo.

### Data model (`db/models.py`, migrations `backend/alembic/versions/0001`–`0007`)

`timestamptz` everywhere.

| table | notes |
|---|---|
| `pulseiras` | `macaddr UNIQUE`; removing one with history (readings or atribuições) soft-deletes it (`removida_em`); re-registering the MAC restores it |
| `pesquisadores` | e-mail unique, lowercase, domain checked against `DOMINIO_EMAIL` in `api/schemas.py`; anyone with an atribuição or experiment can't be deleted, only deactivated |
| `atribuicoes` | who wears which pulseira; `inicio = now()` (no backdating), `fim NULL` = active; `btree_gist` `EXCLUDE` on `tstzrange` per pulseira and per pesquisador; only INSERT and `UPDATE fim` (SQLSTATE 23P01 → 409); deactivating a pulseira or pesquisador closes its active atribuição in the same transaction |
| `laboratorios`, `experimentos`, `experimento_participantes` | `situacao` is computed; not linked to pulseiras; `participantes` in POST/PATCH replaces the whole list |
| `leituras_bpm` | PK `(id, ts)`, TimescaleDB-compatible; BRIN on `ts`; columns `atribuicao_id` and `ap_id` |
| `aps` | `identificador` = network MAC, `nome`, `zona`, `radio_ble`; older IP/radio-identified rows are history only |
| `limites`, `alertas` | see Alerts |
| `usuarios`, `auditoria` | `auditoria.detalhes` is jsonb; never deleted |

### Frontend (`frontend/src/`)

React Router + TanStack Query + Mantine + uPlot. Types come from `api/schema.d.ts`, which is generated.
- **`sessao/`:** `useSessao`, `usePodeEditar`, `RotaProtegida`, `SoAdmin`. `/login` is public; everything else is protected. Edit controls are hidden for the leitor.
- **`aoVivo/`:**
  - live state lives outside React in `armazenar.ts` (`useSyncExternalStore`: cards, open alerts, one `BufferCircular` per pulseira);
  - it is fed by `conexao.ts` (single WS, backoff reconnect, refill from `/api/leituras/recentes`, 4401 → login);
  - `AoVivoProvider` mounts only inside the protected route.
- **Charts:** `componentes/GraficoBpm.tsx` (uPlot) subscribes to buffer points and redraws via `requestAnimationFrame`, not React state. Dates are dd/mm in America/Sao_Paulo.
- **Pages:** Login, Dashboard (zone filter buttons, cards with Zona), DetalhePulseira, Pulseiras (Zona column), Pesquisadores, Experimentos, Alertas, Limites, Usuarios, Auditoria.
- **Layout:** `BannerAlertas` in `Layout`, user menu, light/dark toggle.

### Simulator (`simulador.py`)

- Builds AP-format frames, including header [2] with the AP MAC. The parser tests reuse its encoders.
- `--cadastrar` writes to the DB directly.
- `--aps N` opens one connection per AP, using the `aps.yaml` MACs in order.
- `--andar` moves a pulseira between APs.

## Kept on purpose

- `App/servidor_ws.py`: the old CSV server, kept as the user's basic no-DB sanity test. Run it from `backend/` with `uv run --no-sync python ..\App\servidor_ws.py`; it needs port 8765 free.
- `device_config.py`: used by `App/servidor_ws.py` and by `importar-macs`.
- `scripts/diagnostico/`: old BLE experiments; run them with `uv run --no-sync --with bleak ...`.
- There is no root `.venv`.

## Decisions and scope

- **History/CSV export** was cancelled by the user.
- **Readings are kept for 2 days:** about 73k readings per pulseira per day.
- **Limits are global only**, with no per-person limits.
- **Sessions never expire.**
- **Configuration is file-based:** APs and zones are configured in `aps.yaml`, not through the UI.
