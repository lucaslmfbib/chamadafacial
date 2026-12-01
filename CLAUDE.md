# Chamada Facial (MVP)

Totem de chamada escolar por reconhecimento facial. O reconhecimento roda no navegador (face-api.js); o backend FastAPI guarda alunos, embeddings e presenças.

## Estrutura
- `main.py`: FastAPI + SQLAlchemy. Usa `DATABASE_URL`/`POSTGRES_URL` (Postgres/Neon em produção, na Vercel) e cai no SQLite localmente. Só localmente (ou com `SEED_DEMO=1`) cria 3 alunos demo, matrículas 2026001 a 2026003, com embeddings aleatórios.
- `static/index.html`, `static/script.js`, `static/style.css`: totem (cadastro e chamada). Ajustes de threshold, cooldown e frames ficam no objeto `CONFIG` em `script.js`.
- `static/admin.html`: tela administrativa.
- `static/models/`: pesos do face-api.js. `download_models.py` baixa os pesos; sem eles, vêm da CDN.

## Segurança e fluxo
- Rotas do totem exigem `X-Totem-Token`, que o tablet recebe uma vez em `POST /api/totem/ativar` com o PIN do professor (HMAC derivado de `TOTEM_SECRET` ou do `ADMIN_PIN`). Rotas `/api/admin/*` exigem `X-Admin-Pin`.
- Em produção (`DATABASE_URL`/`POSTGRES_URL` ou `VERCEL` definidos), `ADMIN_PIN` é obrigatório; sem ele tudo responde 503. Localmente o padrão é `1234`.
- Presença por rosto (`POST /api/presenca`) ou por nome + matrícula (`POST /api/presenca/manual`); a coluna `presencas.metodo` guarda `facial` ou `manual`. O nome confere por `nome_confere()` (primeiro nome igual, demais palavras contidas, sem acento).
- Cadastro de rosto (`POST /api/alunos`) exige `consentimento: true` (grava `consentimento_em`), não sobrescreve rosto existente e, se a matrícula está na lista, exige nome que confere.
- Lista da turma: `POST /api/admin/alunos/lote` (linhas `Nome;Matrícula`). Remover rosto: `DELETE /api/admin/alunos/{id}/rosto`.
- Colunas novas são adicionadas em bancos antigos por `_migrar()` na inicialização. Ao criar outra coluna, incluí-la lá.
- Documentação interativa em `/docs`.

## Como rodar
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --port 8000      # teste local em http://localhost:8000
```
Para usar num tablet na rede local, a câmera exige HTTPS: gerar certificado autoassinado e rodar uvicorn com `--ssl-keyfile`/`--ssl-certfile` (ver README).

## Convenções
- Embeddings faciais são dados pessoais sensíveis (LGPD): não logar, não expor em endpoints públicos novos sem necessidade.
- Não commitar `key.pem`, `cert.pem` nem o banco SQLite.
- Uso real: um tablet fixo na sala, uma turma, cerca de 50 alunos, uma chamada por dia.
- Não há testes automatizados; validar pelo `/docs` e pelo fluxo lista → ativação → cadastro → chamada (rosto e manual).
