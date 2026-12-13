# AGENTS.md — Agendador de posts Meta

Instruções de operação para quem (ou o que) for construir este
projeto. Ler junto com `specs.md`. Se houver conflito entre os
dois, `specs.md` manda.

## O que é

Agendador open source de Reels no Instagram, FastAPI + PostgreSQL,
para o canal de cortes / vídeos curtos de IA do autor. Uso próprio
primeiro. O objetivo é cortar o custo de ferramenta de agendamento
e, ao mesmo tempo, servir como prova pública de backend
(FastAPI, PostgreSQL, Docker).

## Stack — não inventar

- FastAPI, PostgreSQL com SQL puro via psycopg (async), migrations
  em SQL, Celery + Redis ou cron de 1 minuto, Docker Compose,
  pytest, GitHub Actions.
- **SQLAlchemy: não usar.** Não está no perfil do autor e não há
  necessidade dele neste projeto. Se algum gerador ou template
  sugerir ORM, ignorar e usar SQL puro.
- Não adicionar framework, ORM, biblioteca de ML, mensageria
  extra ou serviço pago sem o autor pedir.
- Não trocar a stack por outra (ex.: Node, Django, Prisma)
  sem o autor pedir.

## Regras da Meta — verificar antes de afirmar

- Só conta Business ou Creator publica pela API oficial.
- Instagram Login não exige Página do Facebook. A exigência de
  Página vale para o Facebook Login.
- Para a própria conta, não precisa de App Review para começar.
- Contêiner expira em 24h: criar só na hora de publicar.
- Mídia precisa de URL pública na hora de publicar.
- Consultar a cota ao vivo (`content_publishing_limit`), não
  fixar número no código.
- **Proibido:** login e senha, automação de navegador, biblioteca
  que imita o aplicativo, e qualquer atalho não oficial. Se a
  documentação oficial disser que algo não é permitido, não
  fazer, mesmo que funcione na prática.

## Convenções

- Código e comentários em inglês; documentação do repositório
  (README, specs) em português.
- Nunca commitar segredo: token, app secret, senha, `.env`.
  Usar `.env.example` com placeholders.
- Tokens de acesso sempre criptografados no banco.
- Logs sem token, sem segredo e sem dado pessoal.
- Publicação idempotente: um post publicado nunca é republicado.
- Erros de publicação sempre visíveis: guardar `status_code` e
  erro em `publish_attempts` e mostrar na listagem.
- Commits pequenos, com mensagem clara do que mudou e por quê.

## Comandos

```bash
docker compose up --build   # sobe api, worker, Postgres e Redis
docker compose down
pytest                      # testes
```

## Antes de dizer que está pronto

- Rodar os testes e o `docker compose up` do zero.
- Agendar um Reel e confirmar a publicação no horário, com o
  permalink guardado no banco.
- Confirmar que um post publicado não republica ao rodar o
  worker de novo.
- Conferir que nenhum segredo entrou no repositório
  (`git log -p` e busca por token/secret).
- Revisar o README seguindo-o do zero, como se fosse um
  usuário novo.

## Fora de escopo

- Facebook, TikTok, YouTube, LinkedIn, X.
- Geração do vídeo por IA.
- Conta pessoal com publicação automática.
- SaaS multi-usuário.
- Qualquer coisa que exija App Review de terceiros: o MVP é
  para a própria conta do autor.
