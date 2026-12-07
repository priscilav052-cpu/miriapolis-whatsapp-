# Por que a VM atual não serve como produção

Verificado em 2026-12-06 nesta VM (`htch-runtime`). Nada aqui é
opinião: são os resultados dos comandos abaixo.

## Bloqueadores

| Bloqueador | Evidência |
| --- | --- |
| **Docker não instalado** | `command -v docker` → nada; `docker --version` → `docker: command not found` |
| **RAM livre insuficiente** | `free -m`: total 7934 MB, usado 7619 MB, **livre 191 MB, disponível 314 MB**. Evolution API + PostgreSQL + bridge precisam de ~1 GB ou mais juntos. Não cabem aqui. |
| **Sem URL pública** | Hostname `htch-runtime`, nenhum domínio público configurado, nenhuma porta escutando (`ss -tln` vazio). A Evolution precisa de uma URL estável e a bridge de uma URL pública para receber webhooks — esta VM não tem nenhuma das duas. |
| **VM efêmera / não é servidor** | É uma VM de agente, não um host sempre ligado com IP/domínio estável. Um reinício ou substituição da VM derrubaria o atendimento. |
| **Railway CLI não instalada** | `command -v railway` → nada. O deploy pela Railway é feito pelo painel web (ver README.md), não por esta VM. |

## O que a VM *tem* (e por que não basta)

- Node.js v24.22.1 e Python 3.12.3 — suficientes para rodar a
  bridge em teste, e o teste `bin/test_bridge.py` passa
  (`PASS: bridge health, webhook auth, dedupe, own/group skip,
  QR save, connection log`), mas só com eventos simulados.
- Código-fonte da Evolution API 2.3.8 em `evolution-api-src/`
  (`package.json`: `"version": "2.3.8"`).
- Disco livre: 149 GB — disco não é o problema; RAM e Docker são.
- Acesso à internet via proxy de saída — a prova de QR com Baileys
  (`bin/wa-qr-proof/`) já mostrou que um QR pode ser gerado aqui,
  mas gerar um QR em teste não é operar um servidor de produção.

## Conclusão

Produção precisa de um host pequeno sempre ligado com PostgreSQL:
Railway (recomendado neste pacote) ou um VPS com Docker.
Ver `README.md` para os dois caminhos. **O número real
(15) 99236-9261 não foi conectado em lugar nenhum.**
