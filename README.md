# Chamada Facial — Totem (MVP)

```
chamada-facial/
├── main.py              # FastAPI + SQLAlchemy (SQLite) + seed
├── download_models.py   # baixa os pesos do face-api.js
├── requirements.txt
└── static/
    ├── index.html
    ├── script.js
    ├── style.css
    └── models/          # pesos (gerados pelo download_models.py)
```

## Executar

```bash
cd chamada-facial
python3 -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python download_models.py        # opcional: sem isso, os pesos vêm da CDN

# Certificado autoassinado (o navegador só libera a câmera em HTTPS ou localhost)
openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
  -keyout key.pem -out cert.pem -subj "/CN=chamada.local"

uvicorn main:app --host 0.0.0.0 --port 8000 --ssl-keyfile key.pem --ssl-certfile cert.pem
```

Descubra o IP do computador (`ipconfig getifaddr en0` no macOS, `ipconfig` no Windows, `hostname -I` no Linux)
e abra no tablet, na mesma rede Wi-Fi: **https://SEU_IP:8000**. Aceite o aviso do certificado
("Avançado → Continuar") e toque em **Iniciar**.

> Para testar no próprio computador: `uvicorn main:app --port 8000` e abra http://localhost:8000.

## Configuração (produção)
| Variável | Para que serve |
|---|---|
| `ADMIN_PIN` | **Obrigatória em produção.** PIN do painel e da ativação do tablet. Sem ela, o sistema fica bloqueado. Localmente o padrão é `1234`. |
| `DATABASE_URL` ou `POSTGRES_URL` | Banco Postgres (Neon). Sem ele, os dados na Vercel se perdem. |
| `TOTEM_SECRET` | Opcional. Segredo do token do tablet; se não definido, deriva do PIN. |
| `SEED_DEMO=1` | Opcional. Cria os 3 alunos de demonstração também em produção. |

Trocar o `ADMIN_PIN` desativa todos os tablets: eles pedem o PIN de novo.

## Uso
1. **Lista da turma** (painel ⚙): cole os alunos, um por linha, como `Nome;Matrícula`. Dá para copiar duas colunas do Excel.
2. **Ativar o tablet**: na primeira vez, o totem pede o PIN do professor. O tablet guarda um token e não pede mais.
3. **Cadastro do rosto** (opcional para o aluno): nome, matrícula, aceite do uso da imagem e 5 capturas.
   Se a matrícula está na lista, o nome precisa conferir. Para refazer um rosto, o professor usa "remover rosto" no painel.
4. **Chamada**: pelo rosto (borda verde + bipe) ou, sem câmera, digitando nome e matrícula. Uma presença por dia.
   O nome confere se o primeiro nome for igual e as outras palavras existirem no cadastro (ex.: "Maria Silva" = "Maria da Silva"), sem diferenciar acentos.
5. **Relatório**: o painel mostra e exporta (CSV) as presenças com a forma de registro (Rosto ou Nome e matrícula).

Localmente, os 3 alunos "demo" (matrículas 2026001 a 2026003) têm embeddings aleatórios só para testar. Eles não reconhecem ninguém.

## API
Rotas do totem exigem o cabeçalho `X-Totem-Token`; rotas `/api/admin/*` exigem `X-Admin-Pin`.

| Método | Rota | Descrição |
|---|---|---|
| POST | `/api/totem/ativar` | `{"pin"}` → `{"token"}` |
| GET | `/api/alunos/embeddings` | id, nome, matrícula, embedding[128] |
| POST | `/api/presenca` | `{"aluno_id": 1}` → `registrada` ou `ja_registrada` |
| POST | `/api/presenca/manual` | `{"nome","matricula"}` → `registrada` ou `ja_registrada` |
| POST | `/api/alunos` | `{"nome","matricula","embedding","consentimento": true}` cadastra o rosto |
| GET | `/api/presencas/hoje` | presenças do dia |
| POST | `/api/admin/alunos/lote` | `{"texto"}` importa a lista da turma |
| DELETE | `/api/admin/alunos/{id}/rosto` | apaga só o rosto do aluno |

Docs interativas: `/docs`. Ajustes finos (threshold, cooldown, frames) ficam em `CONFIG` no `script.js`.

## Modo quiosque
- **iPad**: Ajustes → Acessibilidade → Acesso Guiado. Use "Adicionar à Tela de Início" para tela cheia.
- **Android**: Fixar app (Screen pinning) ou um app de kiosk browser.
