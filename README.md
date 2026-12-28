# verificaDaBase

Sistema real de auditoria factual baseado exclusivamente em **bases públicas oficiais do Estado Brasileiro**, estruturado com **FastAPI**, **SQLite (modo WAL)**, **DuckDB (Parquet)** e **Frontend Web conectado à API**.

## Arquitetura Implementada

```
Frontend Web (HTML/CSS/JS puro, sem innerHTML inseguro)
        │  fetch("/api/v1/check", "/api/v1/history", "/api/v1/budget/audit")
        ▼
Backend FastAPI (app/main.py, app/api/routes.py)
        │
        ▼
FactCheckOrchestrator (app/services/orchestrator.py)
 ├── ClaimParser determinístico (app/services/claim_parser.py)
 ├── ResilientFetcher (Cache L1 TTL + Circuit Breaker Closed/Open/Half-Open + Snapshot D-1)
 │     └── SQLiteStore WAL (data/verificadabase.db)
 │           ├── cache_entries
 │           ├── official_snapshots
 │           └── audit_trail (append-only com bytes brutos + SHA-256)
 ├── Conectores HTTPX reais (app/connectors/official.py)
 │     ├── Banco Central (SGS: Selic 432, IPCA 12m 13522, Dólar 1, Dívida/PIB 4505)
 │     ├── IBGE / SIDRA (PNAD Contínua tabela 4099 com campo D3N corrigido)
 │     ├── Querido Diário / OKBR (api.queridodiario.ok.org.br/gazettes)
 │     ├── Portal da Transparência / CGU (paginado, requer TRANSPARENCIA_API_KEY)
 │     ├── Tesouro Nacional (SICONFI), PNCP, Câmara (CEAP), Ipeadata (HTTPS), TSE
 ├── DuckDBCensoEscolarEngine (app/db/duckdb_engine.py)
 │     └── Leitura Parquet particionado (`ano=YYYY/sg_uf=XX/*.parquet`) com prepared statements e allowlist
 └── TradutorOrcamentario (Lei nº 4.320/1964: Dotação, Empenhado, Liquidado, Pago)
```

## Como Executar Localmente

### 1. Instalar dependências com `uv` (Python 3.12+)

```bash
cd verificadabase
uv sync
```

### 2. Configurar variáveis de ambiente (CGU + Transcrição Gemini/Whisper)

```bash
cp .env.example .env
# Opcional — Consulta SIAFI/CGU:
#   TRANSPARENCIA_API_KEY=... (https://portaldatransparencia.gov.br/api-de-dados/cadastrar-email)
# Opcional — Transcrição real de arquivos de áudio (POST /api/v1/transcribe):
#   GEMINI_API_KEY=...        (Google Gemini Transcribe 1 via google-genai SDK)
#   OPENAI_API_KEY=...        (OpenAI Whisper API ou servidor compatível via WHISPER_API_BASE_URL)
#   TRANSCRIPTION_PROVIDER=auto  # auto | gemini | whisper
```

### 3. Iniciar o servidor FastAPI + Frontend

```bash
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Acesse:
- **Aplicação Web:** `http://127.0.0.1:8000/`
- **Documentação Swagger (OpenAPI):** `http://127.0.0.1:8000/docs`
- **Health Check:** `http://127.0.0.1:8000/api/v1/health`

### 4. Ingerir Microdados do Censo Escolar (INEP → Parquet)

```bash
uv run python -m app.etl.inep_censo_to_parquet \
  --csv caminho/para/microdados_ed_basica_2024.csv \
  --ano 2024 \
  --output data/parquet/censo_escolar
```

### 5. Executar a suíte de testes automatizados

```bash
uv run pytest -v
```

## Deploy em Produção

Como o **verificaDaBase** executa um backend real (**FastAPI + SQLite WAL + DuckDB**), ele precisa de um provedor com suporte a Python/Docker (GitHub Pages serve apenas arquivos estáticos e não executa o backend).

### Opção 1: Deploy em 1 clique no Render (Gratuito via `render.yaml`)
Acesse: **[Deploy no Render](https://render.com/deploy?repo=https://github.com/jornalistadiogenesluna/verificadordabase)**

Configure no painel do Render as variáveis secretas opcionais:
- `TRANSPARENCIA_API_KEY` (Portal da Transparência / CGU)
- `GEMINI_API_KEY` (Transcrição via `gemini-transcribe-1`)
- `OPENAI_API_KEY` (Transcrição via Whisper)

### Opção 2: Docker / Google Cloud Run / Railway
```bash
docker build -t verificadordabase .
docker run -p 8000:8000 --env-file .env verificadordabase
```

Para Google Cloud Run:
```bash
gcloud run deploy verificadordabase \
  --source . \
  --region southamerica-east1 \
  --allow-unauthenticated
```

## Garantias de Engenharia e Governança
- **Zero mocks em produção:** Quando uma credencial (`TRANSPARENCIA_API_KEY`) ou partição Parquet não está presente, o sistema informa explicitamente e classifica como `Não Verificável por Fonte Oficial` — jamais fabrica números ou converte erro em `0`.
- **Trilha Criptográfica Persistida:** O SHA-256 é calculado sobre os bytes HTTP brutos recebidos dos servidores oficiais e salvo em tabela `audit_trail` (*append-only*) no SQLite.
- **Segurança:** Queries DuckDB e SQLite 100% parametrizadas + allowlist de colunas; front-end construído via `createElement`/`textContent` sem `innerHTML` sobre dados externos.
