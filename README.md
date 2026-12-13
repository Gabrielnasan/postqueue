# Postqueue

Agendador open source para programar e publicar automaticamente Reels no Instagram usando a API oficial da Meta (**Instagram Login** em `graph.instagram.com`), sem custo de ferramentas de terceiros.

## Stack

- **API:** FastAPI (Python 3.12+)
- **Banco de dados:** PostgreSQL 16 com SQL puro via `psycopg` (async) e migrations em `.sql` (**sem SQLAlchemy e sem Alembic**)
- **Fila e agendamento:** Celery + Redis (com Celery Beat)
- **Armazenamento de mídia:** S3-compatível (MinIO incluído no Docker Compose para desenvolvimento local)
- **Testes e CI:** `pytest`, `ruff` e GitHub Actions

## Estrutura atual (Base)

```text
.
├── AGENTS.md
├── specs.md
├── README.md
├── pyproject.toml
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── .gitignore
├── .github/workflows/ci.yml
├── app/
│   ├── __init__.py
│   ├── config.py
│   ├── db.py
│   ├── logging.py
│   ├── main.py
│   └── security.py
├── worker/
│   ├── __init__.py
│   ├── celery_app.py
│   └── publish.py
├── migrations/
│   └── 001_init.sql
└── tests/
    ├── __init__.py
    ├── conftest.py
    └── test_health.py
```

## Pré-requisitos

- Docker e Docker Compose
- Python 3.12+ (opcional, para rodar testes e lint fora do container)

## Quickstart local

1. Copie o arquivo de variáveis de ambiente:

```bash
cp .env.example .env
```

2. Gere uma chave Fernet para `TOKEN_ENCRYPTION_KEY` e atualize o `.env`:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

3. Suba a API, worker, Beat, PostgreSQL, Redis e MinIO:

```bash
docker compose up --build
```

4. Verifique o endpoint de saúde da API e do banco:

```bash
curl http://localhost:8000/health
```

Resposta esperada:

```json
{"status":"ok","database":"ok"}
```

> **Importante sobre mídia pública:** O serviço `minio` no `docker-compose.yml` é destinado apenas a desenvolvimento e testes locais. Para publicar Reels na API oficial da Meta em produção, os vídeos precisam estar acessíveis em uma URL pública HTTPS.

## Rodando testes e linter

```bash
pip install -e ".[dev]"
ruff check .
pytest -v
```

Para executar também o teste de integração contra um PostgreSQL real:

```bash
TEST_DATABASE_URL=postgresql://postqueue:postqueue@localhost:5432/postqueue pytest -v
```

Para rodar as migrations manualmente:

```bash
python -m app.db migrate
```

## Fluxo de desenvolvimento e próximas features

A base do projeto fica na branch `main`, e cada feature será desenvolvida em sua própria branch para abertura de Pull Request no GitHub:

1. **`main` (Base atual):** estrutura do projeto, Docker Compose, pool async com `psycopg`, runner de migrations SQL puro (`001_init.sql`), criptografia de tokens, redação de segredos nos logs, `GET /health`, esqueleto Celery e CI.
2. **`feat/oauth`:** fluxo OAuth via Instagram Login (`GET /auth/instagram/login`, `GET /auth/instagram/callback`), validação de conta Business/Creator, armazenamento criptografado e renovação automática do token de longa duração.
3. **`feat/posts`:** endpoints `POST /posts`, `GET /posts`, `GET /posts/{id}`, `POST /posts/{id}/cancel` e `POST /posts/{id}/publish-now`, com validações de legenda, URL e data futura.
4. **`feat/worker-publish`:** worker idempotente com claim atômico, checagem ao vivo de `content_publishing_limit`, fluxo de contêiner + polling + publicação e registro em `publish_attempts`.
5. **`feat/media-upload`:** endpoint `POST /media/upload` com validação de MP4/MOV até 300 MB e envio para armazenamento S3-compatível.
6. **`feat/tests-and-docs`:** suíte completa de testes com API da Meta mockada e guia completo de criação e configuração do app no painel da Meta.
