# Agendador de posts Meta — specs.md

Projeto open source para agendar e publicar automaticamente vídeos curtos
(Reels) no Instagram, para rodar o canal de cortes / vídeos curtos de IA
sem pagar ferramenta de agendamento. Uso próprio primeiro; depois, uso
por qualquer pessoa que crie o próprio app na Meta.

> Status: especificação pronta para construir depois. Nenhum código foi
> escrito e nenhum app na Meta foi criado. Decisão do Banestes vem antes;
> este projeto fica guardado para depois.

## 1. Problema

Gerar cortes com IA e postar um por um no aplicativo custa tempo e
impede agendar uma semana de vídeos de uma vez. Ferramentas como Postop,
Buffer e Later cobram assinatura para fazer isso.

## 2. Objetivo

Um serviço próprio, open source, em que o usuário:

1. conecta a conta do Instagram por OAuth;
2. sobe o vídeo, escreve a legenda e escolhe data e hora;
3. deixa o worker publicar o Reel sozinho no horário, sem abrir o app.

Custo de ferramenta: zero. Só hospedagem e armazenamento.

## 3. Escopo do MVP

### Inclui

- Login com Instagram (Instagram Login, não Facebook Login).
- Conectar uma conta Business ou Creator do Instagram.
- Agendar Reel com vídeo, legenda e horário.
- Publicar automaticamente no horário agendado.
- Ver lista de posts agendados, publicados e com falha, com o link do
  post publicado.
- Publicar agora, fora do agendamento, para teste.
- Renovar o token de longa duração antes de expirar.
- README com o passo a passo completo de setup.

### Não inclui (MVP)

- Facebook (páginas): fase posterior, não MVP.
- TikTok, YouTube, LinkedIn, X: fases posteriores.
- Conta pessoal do Instagram com publicação automática: não existe
  pela API oficial. Fallback fica para a v2 (ver seção 9).
- Música, figurinhas, filtros, tags de produto e selo de parceria
  paga: a API não permite adicionar automaticamente.
- Geração do vídeo por IA: o vídeo chega pronto. O agendador só
  recebe, agenda e publica.
- Multi-usuário / SaaS multi-conta: o MVP é single-tenant
  (auto-hospedado, cada um com o próprio app na Meta).

## 4. Regras da Meta (não negociáveis)

- **Só conta Business ou Creator publica pela API oficial.** Conta
  pessoal não publica automaticamente, em nenhum agendador.
- **Pelo Instagram Login, não é preciso Página do Facebook.** A
  exigência de Página vale para o caminho do Facebook Login.
  Permissões: `instagram_business_basic` e
  `instagram_business_content_publish`, host `graph.instagram.com`.
- **Para publicar na própria conta, não precisa de App Review para
  começar.** O acesso padrão (Standard Access) cobre quem tem cargo
  no app da Meta. App Review e verificação de empresa só entram
  para publicar em contas de terceiros.
- **Fluxo de publicação em dois passos:** criar um contêiner de
  mídia com `POST /{ig-user-id}/media`, consultar o status até
  `FINISHED` e publicar com `POST /{ig-user-id}/media_publish`.
- **O contêiner expira em 24 horas.** Não criar o contêiner dias
  antes: guardar o post agendado no banco e criar o contêiner só
  na hora de publicar.
- **A mídia precisa estar numa URL pública na hora de publicar.**
  Link de Drive, Dropbox ou WeTransfer não funciona.
- **Não consultar a cota por número fixo no código.** Consultar a
  cota ao vivo em `GET /{ig-id}/content_publishing_limit`. A
  documentação da Meta cita 100 posts por API a cada 24h por
  conta, mas há referências a valores menores por endpoint.
- **Nunca usar login e senha, automação de navegador ou biblioteca
  que imita o aplicativo.** Isso viola os termos, toma bloqueio e
  suspensão, e num projeto open source faria os usuários perderem
  a conta.

## 5. Stack

Escolhida para cobrir as lacunas de prova pública do autor
(API em FastAPI + PostgreSQL + Docker) usando só tecnologias que
já estão no perfil dele. **Não adicionar ORM nem tecnologia nova
sem necessidade.**

| Camada | Tecnologia |
| --- | --- |
| API | FastAPI (Python) |
| Banco | PostgreSQL, SQL puro com psycopg (async), migrations em SQL |
| Fila / worker | Celery + Redis, ou cron de 1 minuto (escolher um só na implementação) |
| Armazenamento | S3-compatível, com URL pública |
| Deploy | Docker Compose (api + worker + Postgres + Redis) |
| Testes | pytest |
| CI | GitHub Actions |

**SQLAlchemy: fora do projeto.** Não está no perfil do autor e não
há necessidade dele aqui. SQL puro com psycopg cobre tudo o que o
MVP precisa, sem camada extra.

## 6. Arquitetura

```
corte gerado (fora do sistema)
        │
        ▼
upload do vídeo ──► armazenamento público (URL)
        │
        ▼
API FastAPI ──► PostgreSQL (contas, posts, tentativas)
        │
        ▼
worker (Celery/cron) ──► Instagram Graph API ──► Reel publicado
```

- A API nunca publica direto: ela só agenda. Quem publica é o
  worker, no horário.
- O worker nunca republica um post já publicado. Publicação é
  idempotente por `scheduled_post.id`.
- Falha de contêiner: retry com backoff, sem criar contêiner novo
  em cima de um já publicado.

## 7. Banco de dados

### accounts

| Coluna | Tipo / notas |
| --- | --- |
| id | uuid, PK |
| ig_user_id | text, único |
| username | text |
| account_type | text: `business` ou `creator` |
| access_token_enc | text, token de longa duração criptografado |
| token_expires_at | timestamptz |
| created_at | timestamptz |

### scheduled_posts

| Coluna | Tipo / notas |
| --- | --- |
| id | uuid, PK |
| account_id | uuid, FK accounts |
| media_url | text, URL pública do vídeo |
| caption | text, até 2.200 caracteres |
| scheduled_at | timestamptz |
| status | text: `scheduled`, `processing`, `published`, `failed` |
| published_media_id | text, nulo até publicar |
| permalink | text, nulo até publicar |
| created_at | timestamptz |

### publish_attempts

| Coluna | Tipo / notas |
| --- | --- |
| id | uuid, PK |
| post_id | uuid, FK scheduled_posts |
| container_id | text, nulo se falhar antes de criar |
| status_code | text: `IN_PROGRESS`, `FINISHED`, `ERROR`, `EXPIRED`, `PUBLISHED` |
| error | text, nulo se não houver |
| tried_at | timestamptz |

## 8. API (FastAPI)

| Método e rota | O que faz |
| --- | --- |
| `GET /auth/instagram/login` | Inicia o OAuth do Instagram Login |
| `GET /auth/instagram/callback` | Recebe o código, troca por token curto, troca por token de longa duração (~60 dias) e salva a conta |
| `POST /posts` | Cria um post agendado (media_url, caption, scheduled_at, account_id) |
| `GET /posts` | Lista posts com filtro por status |
| `GET /posts/{id}` | Detalhe de um post, com tentativas |
| `POST /posts/{id}/publish-now` | Publica agora, para teste |
| `POST /posts/{id}/cancel` | Cancela um post agendado |
| `GET /health` | Saúde da API e do banco |

### Fluxo de publicação (worker)

1. Buscar posts com `status = scheduled` e `scheduled_at <= agora`.
2. Marcar como `processing`.
3. `POST /{ig-user-id}/media` com `media_type=REELS`,
   `video_url` e `caption`. Guardar o `container_id`.
4. Consultar `GET /{container-id}?fields=status_code` até
   `FINISHED` (máx. 5 minutos, uma consulta por minuto).
5. `POST /{ig-user-id}/media_publish` com o `creation_id`.
6. Guardar `published_media_id` e `permalink`, marcar
   `published`. Em erro, marcar `failed` e guardar o erro.

### Formato do Reel

- MP4 ou MOV, H.264, AAC, 3s a 15min, até 300MB, 9:16
  recomendado.
- Legenda até 2.200 caracteres.

## 9. Conta pessoal — fallback (v2, não MVP)

- Agendador nativo do Instagram: até 75 dias na frente, 25 por
  dia, manual, um por um.
- Fluxo de lembrete: o app guarda o post e, na hora, manda
  notificação no celular; o usuário toca e termina de postar
  dentro do Instagram.
- Nada de automação não oficial, em nenhuma versão.

## 10. Segurança

- Tokens criptografados no banco, nunca em texto claro.
- Nenhum segredo no repositório: `.env.example` com placeholders,
  segredos só em `.env` local ou no ambiente do servidor.
- Refresh do token de longa duração antes dos 60 dias.
- Upload só aceita MP4/MOV dentro do tamanho limite.
- Logs sem token, sem segredo e sem dado pessoal.

## 11. Testes

- Teste do fluxo de agendamento com a API da Meta mockada
  (contêiner `FINISHED` e publicação com sucesso).
- Teste de contêiner com erro e de contêiner expirado.
- Teste de que um post publicado nunca é republicado.
- Teste de validação: legenda acima de 2.200 caracteres,
  horário no passado, URL inválida.

## 12. Estrutura do repositório

```
.
├── AGENTS.md
├── specs.md
├── README.md
├── docker-compose.yml
├── .env.example
├── app/
│   ├── main.py
│   ├── auth.py
│   ├── posts.py
│   ├── db.py
│   └── meta.py
├── worker/
│   └── publish.py
├── migrations/
│   └── 001_init.sql
└── tests/
    └── test_publish.py
```

## 13. Definition of done

- [ ] Conta de Criador conectada por Instagram Login, sem
      Página do Facebook.
- [ ] Um Reel agendado publica sozinho no horário, com link
      permanente guardado no banco.
- [ ] Um post publicado nunca é republicado.
- [ ] Token renovado automaticamente antes de expirar.
- [ ] Falha de publicação aparece na lista, com o erro legível.
- [ ] `docker compose up` sobe api, worker, Postgres e Redis.
- [ ] Testes passando em CI.
- [ ] README com setup completo, incluindo criar o app na Meta.
- [ ] Nenhum segredo no repositório.
