# WhatsApp Business do Estúdio Miriápolis — deploy de produção

> **Status: ainda NÃO está ligado.** Nada aqui conectou o número real
> (15) 99236-9261. Este pacote deixa tudo pronto para implantar; a
> conexão real só acontece no passo 12, quando a Pri escanear o QR
> no celular dela. Não prometa atendimento automático até o passo 13
> mostrar `state: "open"`.

## O que é isto

A Muse responde as clientes do estúdio no WhatsApp Business
(15) 99236-9261, sem tirar o número do celular da Pri.

- **Evolution API 2.3.8** — servidor que funciona como um aparelho
  vinculado (igual ao WhatsApp Web no computador). Instância
  `miriapolis`. Versão fixada em `2.3.8`, não `:latest`:
  versões ≤ 2.3.7 têm a falha CVE-2026-91997.
- **PostgreSQL** — banco da Evolution (sessão, mensagens, contatos).
- **Bridge (`miriapolis_bridge.py`)** — recebe os webhooks da
  Evolution (mensagem nova, estado da conexão, QR renovado), guarda
  as mensagens em `messages.jsonl` e envia as respostas pela API
  da Evolution. Só Python padrão, sem dependências.
- **Redis: não usado.** A Evolution usa o cache local
  (`CACHE_LOCAL_ENABLED=true`), para manter o deploy menor e mais
  barato. É suficiente para um único número com pouco volume.

```
Cliente no WhatsApp
      │  (escreve primeiro)
      ▼
WhatsApp Business (15) 99236-9261 — continua no celular da Pri
      │  aparelho vinculado
      ▼
Evolution API 2.3.8  ── PostgreSQL
      │  webhook MESSAGES_UPSERT / CONNECTION_UPDATE / QRCODE_UPDATED
      ▼
Bridge (porta 8090, /webhook)  ── guarda messages.jsonl
      │
      ▼
Muse responde pela Evolution (POST /message/sendText/miriapolis)
```

Na Railway, Evolution e bridge são **serviços separados** (não
`localhost` um do outro). Por isso o webhook da instância aponta
para a URL pública da bridge, e a bridge aponta para a URL pública
da Evolution — nunca `http://localhost:8080` na Railway.
No VPS (docker-compose), os dois estão no mesmo host e o webhook
é `http://localhost:8090/webhook`, como no `CONNECTOR.md` original.

## O que a Pri precisa ter / clicar

| Item | Para quê | Quem faz |
| --- | --- | --- |
| Conta na Railway (e-mail ou GitHub) | Hospedar Evolution + Postgres + bridge, sempre ligados | Pri (cria a conta) |
| Cartão na Railway | Plano Hobby, cerca de US$ 5/mês + uso. **Confirme o preço no site da Railway no dia** — o valor pode mudar. Estimativa total para este deploy: US$ 5–10/mês | Pri |
| Conta no GitHub | A Railway implanta a bridge (e a Evolution, se não usar a imagem Docker) a partir de um repositório | Pri (cria a conta; a Muse pode subir os arquivos depois, com a permissão dela) |
| Celular com o WhatsApp Business do estúdio | Escanear o QR de vínculo (passo 12) e abrir o WhatsApp ao menos 1 vez a cada 14 dias, senão o WhatsApp desvincula os aparelhos | Pri |
| ~30 minutos | Criar conta, clicar nos passos abaixo e escanear o QR | Pri + Muse |

A Muse **não** pode criar a conta da Railway nem o cartão por ela,
e **não** pode escanear o QR — só a Pri, no celular dela.

## Segredos — leia antes de qualquer coisa

- **Nunca escreva uma senha ou chave em arquivo, e nunca mande
  senha ou chave no chat, por e-mail ou por print.**
- As duas chaves abaixo são geradas com `./scripts/generate-secrets.sh`
  (só mostra na tela, não grava nada) e coladas **somente** na tela
  de Variables da Railway (Project > Variables = variáveis
  compartilhadas; Project > serviço > Variables = variáveis do
  serviço). A Railway criptografa as variáveis.
- Se uma chave vazar, gere outra e troque na Railway; depois pode
  ser preciso parear a instância de novo.
- `.env` só existe no VPS. Nunca faça commit de `.env`, `qr.png`
  ou da pasta `data/` — o `.gitignore` deste pacote já bloqueia isso.

| Segredo | Onde nasce | Onde vive |
| --- | --- | --- |
| `EVOLUTION_API_KEY` | `generate-secrets.sh` (32 bytes hex) | Variável compartilhada da Railway; usada pela Evolution e pela bridge |
| `WEBHOOK_SECRET` | `generate-secrets.sh` (outro valor, diferente) | Variável compartilhada da Railway; a bridge só aceita webhooks com `Authorization: Bearer <essa chave>` |
| `POSTGRES_PASSWORD` | `generate-secrets.sh` (VPS) ou gerada pela Railway (template do Postgres) | Só no serviço do Postgres / no `.env` do VPS |

## Deploy na Railway — passo a passo

### 1. Preparar o repositório

1. Criar um repositório no GitHub (pode ser privado), por exemplo
   `miriapolis-whatsapp`.
2. Subir **esta pasta `deploy/` inteira** para ele (a raiz do repo
   pode ser a pasta `deploy/`; os caminhos abaixo assumem isso).
   Não suba `.env`, `qr.png` nem `data/`.

### 2. Criar o projeto na Railway

1. Entrar em https://railway.app e criar a conta (ou entrar com GitHub).
2. **New Project > Empty Project**, nome: `miriapolis-whatsapp`.
3. Adicionar o banco: **+ New > Database > PostgreSQL**.
   Anote o nome do serviço (o exemplo abaixo usa `Postgres`).
   A Railway gera a senha dele sozinha.

### 3. Serviço Evolution

1. **+ New > GitHub Repo** > escolher o repositório do passo 1.
2. Em **Settings > Source**, definir **Root Directory** como
   `services/evolution` (ou a pasta equivalente, se a raiz do repo
   for outra).
3. O `Dockerfile` dessa pasta usa a imagem fixada
   `evoapicloud/evolution-api:v2.3.8`. Não troque por `:latest`.
4. **Settings > Networking > Generate Domain** — anotar a URL
   pública, por exemplo `https://evolution-production-xxxx.up.railway.app`.
   Ela é o `EVOLUTION_URL`.
5. **Settings > Volumes > Add Volume**, caminho
   `/evolution/instances` — é onde a sessão do WhatsApp fica salva.
   Sem volume, um redeploy apaga o vínculo e é preciso escanear
   o QR de novo.
6. **Variables** do serviço (valores em `services/evolution`):

| Variável | Valor |
| --- | --- |
| `SERVER_TYPE` | `http` |
| `SERVER_PORT` | `8080` |
| `PORT` | `8080` |
| `DATABASE_PROVIDER` | `postgresql` |
| `DATABASE_CONNECTION_URI` | `${{Postgres.DATABASE_URL}}` (troque `Postgres` pelo nome real do serviço do banco) |
| `DATABASE_CONNECTION_CLIENT_NAME` | `evolution` |
| `DATABASE_SAVE_DATA_INSTANCE` | `true` |
| `DATABASE_SAVE_DATA_NEW_MESSAGE` | `true` |
| `DATABASE_SAVE_DATA_CONTACTS` | `true` |
| `DATABASE_SAVE_DATA_CHATS` | `true` |
| `CACHE_REDIS_ENABLED` | `false` |
| `CACHE_LOCAL_ENABLED` | `true` |
| `AUTHENTICATION_API_KEY` | `${{shared.EVOLUTION_API_KEY}}` |
| `AUTHENTICATION_EXPOSE_IN_FETCH_INSTANCES` | `false` |
| `TELEMETRY_ENABLED` | `false` |
| `DEL_INSTANCE` | `false` |
| `CONFIG_SESSION_PHONE_CLIENT` | `Evolution API` |
| `CONFIG_SESSION_PHONE_NAME` | `Chrome` |
| `QRCODE_LIMIT` | `30` |
| `SERVER_URL` | a URL pública do passo 4 (preencher depois do primeiro deploy e fazer redeploy) |

### 4. Serviço bridge

1. **+ New > GitHub Repo** > mesmo repositório.
2. **Root Directory**: `services/bridge`.
3. **Networking > Generate Domain** — anotar a URL pública.
   Ela é o `BRIDGE_PUBLIC_URL`.
4. **Volumes > Add Volume**, caminho `/app/data` — é onde ficam
   `messages.jsonl`, `seen.json` e `qr.png`. Sem volume, o
   histórico de mensagens some a cada redeploy.
5. **Variables** do serviço:

| Variável | Valor |
| --- | --- |
| `EVOLUTION_URL` | a URL pública da Evolution (passo 3.4) |
| `EVOLUTION_API_KEY` | `${{shared.EVOLUTION_API_KEY}}` |
| `EVOLUTION_INSTANCE` | `miriapolis` |
| `BRIDGE_PORT` | `8090` |
| `PORT` | `8090` |
| `BIND_HOST` | `0.0.0.0` |
| `WEBHOOK_SECRET` | `${{shared.WEBHOOK_SECRET}}` |
| `DATA_DIR` | `/app/data` |

> Por que `BIND_HOST=0.0.0.0`? A bridge original só ouvia em
> `127.0.0.1` (certo no VPS, onde tudo é `localhost`). Na Railway
> ela é um serviço separado e precisa ouvir na rede do contêiner.
> A cópia em `services/bridge/miriapolis_bridge.py` é a única
> diferença em relação à original: ela aceita `BIND_HOST` e usa
> `$PORT` quando `BRIDGE_PORT` não está definido. O resto é
> idêntico e o teste `bin/test_bridge.py` continua passando.

### 5. Variáveis compartilhadas do projeto

Em **Project > Variables**, criar (valores gerados no terminal
com `./scripts/generate-secrets.sh`, colados só aqui):

| Variável | Valor |
| --- | --- |
| `EVOLUTION_API_KEY` | chave hex de 32 bytes |
| `WEBHOOK_SECRET` | outra chave hex de 32 bytes, diferente |

### 6. Ligar tudo e criar a instância

No terminal (na VM da Muse, ou em qualquer computador com
`curl` e `python3`), com as variáveis exportadas **só naquela
sessão do terminal** — nunca num arquivo:

```bash
export EVOLUTION_URL="https://evolution-production-xxxx.up.railway.app"
export EVOLUTION_API_KEY="cole-aqui-só-nesta-sessão"
export BRIDGE_PUBLIC_URL="https://bridge-production-xxxx.up.railway.app"

./scripts/create-instance.sh
```

A saída deve confirmar a criação da instância `miriapolis`
com o webhook apontando para `$BRIDGE_PUBLIC_URL/webhook`.

### 7. Escanear o QR (só a Pri)

```bash
./scripts/get-qr.sh   # grava qr.png na pasta atual
```

Mostrar o `qr.png` para a Pri. No celular dela, no **WhatsApp
Business**: **Configurações > Aparelhos vinculados > Vincular
aparelho** e escanear. O QR expira rápido — se falhar, rodar
`get-qr.sh` de novo para um QR novo. **Nunca mandar o QR para
ninguém além da Pri**: quem escanear vira um aparelho vinculado
ao número do estúdio.

### 8. Confirmar que ligou

```bash
./scripts/status.sh
```

Só está pronto quando mostrar estado **`open`**. Se mostrar
`close`, repetir o passo 7.

### 9. Teste de envio (só com permissão da Pri)

Enviar **uma** mensagem de teste para um número que a Pri
aprovar (o ideal é o próprio número dela):

```bash
./scripts/send-test.sh 5515992369261 "Oi, teste do Estúdio Miriápolis"
```

Nunca testar com clientes reais nem enviar em massa.

### 10. Depois de ligado

- A bridge só grava mensagens de clientes que escreveram
  primeiro; ignora mensagens próprias, grupos e status.
- Antes de responder sozinha, a Muse ainda precisa das regras
  de atendimento aprovadas pela Pri: o que pode responder
  sozinha, horário de funcionamento e quando chamar a Pri.
  Isso ainda **não** foi definido — é o próximo passo com ela,
  não está neste pacote.
- Se o celular da Pri ficar mais de 14 dias sem abrir o
  WhatsApp, o WhatsApp desvincula os aparelhos e é preciso
  escanear o QR de novo (passo 7).

## Alternativa: VPS com docker-compose

Se preferir um VPS a Railway, no VPS (com Docker instalado):

```bash
# 1. Copiar esta pasta deploy/ para o VPS e entrar nela.
# 2. Criar o .env a partir do exemplo e preencher (nunca commitar):
cp .env.example .env
#    editar .env com os valores gerados por ./scripts/generate-secrets.sh
# 3. Subir tudo:
docker compose up -d
# 4. Criar a instância (o webhook já é localhost no mesmo host):
EVOLUTION_URL=http://localhost:8080 EVOLUTION_API_KEY="..." \
  ./scripts/create-instance.sh
# 5. QR e status, como nos passos 7 e 8 acima.
```

## Riscos desta rota (ler antes de ligar o número)

- **Não é oficial.** Os Termos do WhatsApp proíbem programas
  que funcionem como o próprio WhatsApp. O número pode ser
  limitado ou banido sem aviso e sem recurso garantido. É o
  número principal de agendamento do estúdio — se for banido,
  a Pri perde esse canal. Usar um segundo número só para o
  atendimento automático é uma decisão dela.
- Para reduzir o risco: responder só quem escreveu primeiro,
  ritmo humano, nunca disparos, listas de transmissão ou
  mensagens em massa.
- O WhatsApp muda o cliente Web com frequência; quando muda, a
  biblioteca (Baileys, por baixo da Evolution) pode parar de
  conectar até sair atualização. Alguém precisa perceber rápido
  se as respostas pararem.
- As conversas passam pelo servidor onde a Evolution roda. Por
  isso o servidor é próprio, com acesso restrito, e a Evolution
  nunca fica exposta na internet sem a chave `apikey`.

## Solução de problemas

| Sintoma | O que verificar |
| --- | --- |
| Evolution não sobe | Variáveis do passo 3, em especial `DATABASE_CONNECTION_URI` apontando para o Postgres; logs do serviço na Railway |
| Bridge não sobe / health falha | `BIND_HOST=0.0.0.0`, `PORT=8090`, `EVOLUTION_URL` com a URL pública correta |
| `status.sh` mostra `close` | Escanear o QR de novo (passo 7); QR expira rápido |
| Mensagem chega mas a bridge não grava | Webhook da instância aponta para `$BRIDGE_PUBLIC_URL/webhook`? `WEBHOOK_SECRET` é o mesmo nos dois lados? Ver `data/messages.jsonl` no volume da bridge |
| QR não aparece no `get-qr.sh` | A instância pode já estar conectada — rodar `status.sh` primeiro |

## Mapa dos arquivos

```
deploy/
├── README.md                  # este arquivo
├── VM_BLOCKERS.md             # por que a VM atual não serve como produção
├── .env.example               # placeholders — nunca colocar segredos aqui
├── .gitignore                 # bloqueia .env, qr.png e data/
├── docker-compose.yml         # alternativa VPS (Evolution + Postgres + bridge)
├── services/
│   ├── evolution/
│   │   ├── Dockerfile         # imagem fixada evoapicloud/evolution-api:v2.3.8
│   │   └── railway.toml       # config do serviço Evolution na Railway
│   └── bridge/
│       ├── Dockerfile         # Python 3.12-slim, só stdlib
│       ├── railway.toml       # config do serviço bridge na Railway
│       └── miriapolis_bridge.py  # cópia da bridge, + BIND_HOST / $PORT
└── scripts/
    ├── generate-secrets.sh    # só imprime segredos na tela, não grava nada
    ├── create-instance.sh     # cria a instância miriapolis (uma vez)
    ├── get-qr.sh              # baixa o QR de vínculo (qr.png)
    ├── status.sh              # mostra o estado da conexão
    └── send-test.sh           # envia UMA mensagem de teste (só com aprovação)
```

Documentação original (não alterada por este pacote):
`../CONNECTOR.md` e `../COMPARISON.md`.
