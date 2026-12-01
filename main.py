"""
Chamada Escolar por Reconhecimento Facial — Backend mínimo (FastAPI + SQLite).

O reconhecimento roda 100% no navegador (face-api.js). Este backend apenas:
  * serve os arquivos estáticos (frontend + pesos dos modelos);
  * fornece os embeddings cadastrados (só para o totem ativado);
  * registra presenças (1 por aluno por dia), pelo rosto ou por nome + matrícula;
  * permite cadastrar o rosto de um aluno (modo Cadastro do totem, com consentimento).

Segurança: as rotas do totem exigem o cabeçalho X-Totem-Token, obtido uma única
vez ao ativar o tablet com o PIN de administrador. Trocar o ADMIN_PIN invalida
todos os tablets ativados.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import os
import random
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import (Date, DateTime, ForeignKey, Integer, String, Text,
                        UniqueConstraint, create_engine, inspect, select, text)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import (DeclarativeBase, Mapped, Session, mapped_column,
                            relationship, sessionmaker)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
# Fuso horário do Brasil (servidores na nuvem rodam em UTC).
from zoneinfo import ZoneInfo

TZ_BR = ZoneInfo("America/Sao_Paulo")


def agora() -> datetime:
    """Hora de Brasília (sem tzinfo, para gravar no banco)."""
    return datetime.now(TZ_BR).replace(tzinfo=None)


def hoje_br() -> date:
    return agora().date()

# Em produção (Vercel + Neon) use DATABASE_URL; localmente cai no SQLite.
_db_env = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")
if _db_env:
    DB_URL = _db_env.replace("postgres://", "postgresql://", 1)
    if DB_URL.startswith("postgresql://"):
        DB_URL = DB_URL.replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(DB_URL, pool_pre_ping=True, pool_size=1, max_overflow=2)
else:
    _db_path = Path("/tmp/chamada.db") if os.getenv("VERCEL") else BASE_DIR / "chamada.db"
    DB_URL = f"sqlite:///{_db_path}"
    engine = create_engine(DB_URL, connect_args={"check_same_thread": False})
EMBEDDING_SIZE = 128  # faceRecognitionNet gera descritores de 128 floats
EM_PRODUCAO = bool(_db_env or os.getenv("VERCEL"))
# Localmente o PIN padrão é 1234. Em produção é obrigatório definir ADMIN_PIN;
# sem ele, o painel e a ativação do totem ficam bloqueados.
ADMIN_PIN = os.getenv("ADMIN_PIN") or ("" if EM_PRODUCAO else "1234")
# Segredo usado para gerar o token do totem. Se não for definido, deriva do PIN.
_TOTEM_SECRET = (os.getenv("TOTEM_SECRET") or f"chamada-facial:{ADMIN_PIN}").encode()

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


# ----------------------------------------------------------------- Modelos ---
class Base(DeclarativeBase):
    pass


class Aluno(Base):
    __tablename__ = "alunos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nome: Mapped[str] = mapped_column(String(120), nullable=False)
    matricula: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    embedding_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Quando o aluno aceitou o uso do rosto (LGPD, dado biométrico). Nulo = sem rosto.
    consentimento_em: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    presencas: Mapped[List["Presenca"]] = relationship(back_populates="aluno")


class Presenca(Base):
    __tablename__ = "presencas"
    # A constraint garante a regra "1 presença por dia" mesmo com requisições concorrentes.
    __table_args__ = (UniqueConstraint("aluno_id", "data", name="uq_presenca_dia"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    aluno_id: Mapped[int] = mapped_column(ForeignKey("alunos.id"), nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime, default=agora)
    data: Mapped[date] = mapped_column(Date, default=hoje_br, index=True)
    # "facial" (reconhecimento) ou "manual" (nome + matrícula digitados no totem).
    metodo: Mapped[str] = mapped_column(String(10), default="facial", nullable=False)
    aluno: Mapped[Aluno] = relationship(back_populates="presencas")


# ----------------------------------------------------------------- Schemas ---
class PresencaIn(BaseModel):
    aluno_id: int


class PresencaManualIn(BaseModel):
    nome: str = Field(min_length=2, max_length=120)
    matricula: str = Field(min_length=1, max_length=30)


class AlunoIn(BaseModel):
    nome: str = Field(min_length=2, max_length=120)
    matricula: str = Field(min_length=1, max_length=30)
    embedding: List[float]
    consentimento: bool = False

    @field_validator("embedding")
    @classmethod
    def _tamanho(cls, v: List[float]) -> List[float]:
        if len(v) != EMBEDDING_SIZE:
            raise ValueError(f"embedding deve ter {EMBEDDING_SIZE} valores")
        return v


class AtivarIn(BaseModel):
    pin: str


class LoteIn(BaseModel):
    """Lista colada no painel: uma linha por aluno, "Nome;Matrícula"."""
    texto: str = Field(max_length=100_000)


# ------------------------------------------------------------- Utilitários ---
def _normalizar(s: str) -> str:
    """Minúsculas, sem acentos e sem espaços repetidos (para comparar nomes)."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return " ".join(s.lower().split())


def nome_confere(digitado: str, cadastrado: str) -> bool:
    """O primeiro nome precisa ser igual e todas as palavras digitadas precisam
    existir no nome cadastrado. Ex.: "Maria Silva" confere com "Maria da Silva"."""
    d, c = _normalizar(digitado).split(), _normalizar(cadastrado).split()
    return bool(d) and bool(c) and d[0] == c[0] and set(d) <= set(c)


def _migrar() -> None:
    """Adiciona colunas novas em bancos já existentes (create_all não altera tabelas)."""
    insp = inspect(engine)
    novas = {"alunos": [("consentimento_em", "TIMESTAMP")],
             "presencas": [("metodo", "VARCHAR(10) NOT NULL DEFAULT 'facial'")]}
    with engine.begin() as conn:
        for tabela, colunas in novas.items():
            existentes = {c["name"] for c in insp.get_columns(tabela)}
            for nome, tipo in colunas:
                if nome not in existentes:
                    conn.execute(text(f"ALTER TABLE {tabela} ADD COLUMN {nome} {tipo}"))


# -------------------------------------------------------------------- Seed ---
def seed() -> None:
    """Popula alunos fictícios. Os embeddings são aleatórios (não casam com
    nenhum rosto real) — use o modo Cadastro do totem para gravar rostos reais.
    Só roda localmente (ou com SEED_DEMO=1), para não misturar com a turma real."""
    if EM_PRODUCAO and os.getenv("SEED_DEMO") != "1":
        return
    with SessionLocal() as db:
        if db.scalar(select(Aluno).limit(1)):
            return
        rnd = random.Random(42)
        for nome, mat in [("Ana Souza (demo)", "2026001"),
                          ("Bruno Lima (demo)", "2026002"),
                          ("Carla Mendes (demo)", "2026003")]:
            emb = [round(rnd.gauss(0, 0.09), 6) for _ in range(EMBEDDING_SIZE)]
            db.add(Aluno(nome=nome, matricula=mat, embedding_json=json.dumps(emb)))
        db.commit()


Base.metadata.create_all(engine)
_migrar()
seed()

# --------------------------------------------------------------------- API ---
app = FastAPI(title="Chamada Facial", version="1.1.0")


def _token_totem() -> str:
    return hmac.new(_TOTEM_SECRET, b"totem", hashlib.sha256).hexdigest()


def _auth_totem(token: Optional[str]) -> None:
    if not ADMIN_PIN:
        raise HTTPException(503, "Sistema não configurado: defina ADMIN_PIN no servidor.")
    if not token or not hmac.compare_digest(token, _token_totem()):
        raise HTTPException(401, "Totem não ativado")


@app.get("/api/status")
def status():
    return {"banco": engine.dialect.name, "configurado": bool(ADMIN_PIN)}


@app.post("/api/totem/ativar")
def ativar_totem(payload: AtivarIn):
    """Ativa um tablet: o professor digita o PIN uma vez e o tablet guarda o token."""
    _auth(payload.pin)
    return {"token": _token_totem()}


@app.get("/api/alunos/embeddings")
def listar_embeddings(x_totem_token: Optional[str] = Header(None)):
    _auth_totem(x_totem_token)
    with SessionLocal() as db:
        alunos = db.scalars(select(Aluno).where(Aluno.embedding_json.is_not(None))).all()
        return [{"id": a.id, "nome": a.nome, "matricula": a.matricula,
                 "embedding": json.loads(a.embedding_json)} for a in alunos]


@app.post("/api/alunos", status_code=201)
def cadastrar_aluno(payload: AlunoIn, x_totem_token: Optional[str] = Header(None)):
    """Cadastra o rosto. Se a matrícula já existe, o nome precisa conferir e o
    aluno não pode ter rosto cadastrado (para trocar, o professor remove no painel)."""
    _auth_totem(x_totem_token)
    if not payload.consentimento:
        raise HTTPException(400, "É preciso aceitar o uso da imagem do rosto para cadastrar.")
    with SessionLocal() as db:
        aluno = db.scalar(select(Aluno).where(Aluno.matricula == payload.matricula.strip()))
        if aluno:
            if not nome_confere(payload.nome, aluno.nome):
                raise HTTPException(400, "Nome e matrícula não conferem com a lista da turma.")
            if aluno.embedding_json:
                raise HTTPException(409, "Este aluno já tem rosto cadastrado. "
                                         "Para refazer, peça ao professor.")
            acao = "atualizado"
        else:
            aluno = Aluno(nome=payload.nome.strip(), matricula=payload.matricula.strip())
            db.add(aluno)
            acao = "criado"
        aluno.embedding_json = json.dumps(payload.embedding)
        aluno.consentimento_em = agora()
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Matrícula já cadastrada.")
        return {"status": acao, "id": aluno.id, "nome": aluno.nome}


def _registrar(db: Session, aluno: Aluno, metodo: str) -> dict:
    hoje = hoje_br()
    existente = db.scalar(select(Presenca).where(
        Presenca.aluno_id == aluno.id, Presenca.data == hoje))
    if existente:
        return {"status": "ja_registrada", "nome": aluno.nome,
                "mensagem": f"{aluno.nome} já registrou presença hoje às "
                            f"{existente.timestamp:%H:%M}.",
                "timestamp": existente.timestamp.isoformat()}

    p = Presenca(aluno_id=aluno.id, data=hoje, timestamp=agora(), metodo=metodo)
    db.add(p)
    try:
        db.commit()
    except IntegrityError:  # corrida entre duas requisições simultâneas
        db.rollback()
        return {"status": "ja_registrada", "nome": aluno.nome,
                "mensagem": f"{aluno.nome} já registrou presença hoje."}
    return {"status": "registrada", "nome": aluno.nome,
            "matricula": aluno.matricula,
            "mensagem": f"Presença confirmada: {aluno.nome}",
            "timestamp": p.timestamp.isoformat()}


@app.post("/api/presenca")
def registrar_presenca(payload: PresencaIn, x_totem_token: Optional[str] = Header(None)):
    _auth_totem(x_totem_token)
    with SessionLocal() as db:
        aluno = db.get(Aluno, payload.aluno_id)
        if not aluno:
            raise HTTPException(404, "Aluno não encontrado")
        return _registrar(db, aluno, "facial")


@app.post("/api/presenca/manual")
def registrar_presenca_manual(payload: PresencaManualIn,
                              x_totem_token: Optional[str] = Header(None)):
    """Presença sem câmera: o aluno digita nome e matrícula no totem."""
    _auth_totem(x_totem_token)
    with SessionLocal() as db:
        aluno = db.scalar(select(Aluno).where(Aluno.matricula == payload.matricula.strip()))
        # Mesma mensagem nos dois casos, para não revelar quais matrículas existem.
        if not aluno or not nome_confere(payload.nome, aluno.nome):
            raise HTTPException(400, "Nome e matrícula não conferem com a lista da turma. "
                                     "Confira os dados ou procure o professor.")
        return _registrar(db, aluno, "manual")


@app.get("/api/presencas/hoje")
def presencas_hoje(x_totem_token: Optional[str] = Header(None)):
    _auth_totem(x_totem_token)
    with SessionLocal() as db:
        rows = db.execute(
            select(Presenca, Aluno).join(Aluno)
            .where(Presenca.data == hoje_br()).order_by(Presenca.timestamp.desc())
        ).all()
        return [{"aluno_id": a.id, "nome": a.nome, "matricula": a.matricula,
                 "timestamp": p.timestamp.isoformat()} for p, a in rows]


# ------------------------------------------------------------------- Admin ---
def _auth(pin: Optional[str]) -> None:
    if not ADMIN_PIN:
        raise HTTPException(503, "Sistema não configurado: defina ADMIN_PIN no servidor.")
    if not pin or not hmac.compare_digest(pin.encode(), ADMIN_PIN.encode()):
        raise HTTPException(401, "PIN inválido")


def _query_presencas(db: Session, inicio: Optional[date], fim: Optional[date]):
    q = select(Presenca, Aluno).join(Aluno).order_by(Presenca.timestamp.desc())
    if inicio:
        q = q.where(Presenca.data >= inicio)
    if fim:
        q = q.where(Presenca.data <= fim)
    return db.execute(q).all()


@app.get("/api/admin/presencas")
def admin_presencas(inicio: Optional[date] = None, fim: Optional[date] = None,
                    x_admin_pin: Optional[str] = Header(None)):
    _auth(x_admin_pin)
    with SessionLocal() as db:
        return [{"id": p.id, "data": p.data.isoformat(), "hora": f"{p.timestamp:%H:%M:%S}",
                 "aluno_id": a.id, "nome": a.nome, "matricula": a.matricula,
                 "metodo": p.metodo}
                for p, a in _query_presencas(db, inicio, fim)]


@app.get("/api/admin/presencas.csv")
def admin_csv(pin: str, inicio: Optional[date] = None, fim: Optional[date] = None):
    _auth(pin)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")  # ';' abre direto no Excel em pt-BR
    w.writerow(["Data", "Hora", "Matrícula", "Nome", "Forma"])
    with SessionLocal() as db:
        for p, a in _query_presencas(db, inicio, fim):
            w.writerow([f"{p.data:%d/%m/%Y}", f"{p.timestamp:%H:%M:%S}", a.matricula, a.nome,
                        "Rosto" if p.metodo == "facial" else "Nome e matrícula"])
    nome = f"presencas_{inicio or 'inicio'}_{fim or 'hoje'}.csv"
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@app.delete("/api/admin/presencas")
def admin_zerar(inicio: Optional[date] = None, fim: Optional[date] = None,
                x_admin_pin: Optional[str] = Header(None)):
    """Apaga presenças do período (sem datas = apaga TODAS)."""
    _auth(x_admin_pin)
    with SessionLocal() as db:
        rows = _query_presencas(db, inicio, fim)
        for p, _ in rows:
            db.delete(p)
        db.commit()
        return {"apagadas": len(rows)}


@app.delete("/api/admin/presencas/{presenca_id}")
def admin_apagar_presenca(presenca_id: int, x_admin_pin: Optional[str] = Header(None)):
    _auth(x_admin_pin)
    with SessionLocal() as db:
        p = db.get(Presenca, presenca_id)
        if p:
            db.delete(p); db.commit()
        return {"ok": True}


@app.get("/api/admin/alunos")
def admin_alunos(x_admin_pin: Optional[str] = Header(None)):
    _auth(x_admin_pin)
    with SessionLocal() as db:
        return [{"id": a.id, "nome": a.nome, "matricula": a.matricula,
                 "tem_rosto": a.embedding_json is not None,
                 "total_presencas": len(a.presencas)}
                for a in db.scalars(select(Aluno).order_by(Aluno.nome)).all()]


@app.post("/api/admin/alunos/lote")
def admin_importar_alunos(payload: LoteIn, x_admin_pin: Optional[str] = Header(None)):
    """Importa a lista da turma. Linhas "Nome;Matrícula" (também aceita tab ou vírgula).
    Matrículas já existentes são ignoradas."""
    _auth(x_admin_pin)
    criados, ignorados, invalidas = 0, 0, []
    with SessionLocal() as db:
        existentes = set(db.scalars(select(Aluno.matricula)).all())
        for n, linha in enumerate(payload.texto.splitlines(), start=1):
            linha = linha.strip()
            if not linha:
                continue
            sep = next((s for s in (";", "\t", ",") if s in linha), None)
            partes = [p.strip() for p in linha.split(sep, 1)] if sep else []
            if len(partes) != 2 or len(partes[0]) < 2 or not partes[1] or len(partes[1]) > 30:
                invalidas.append(n)
                continue
            nome, matricula = partes
            if matricula in existentes:
                ignorados += 1
                continue
            db.add(Aluno(nome=nome[:120], matricula=matricula))
            existentes.add(matricula)
            criados += 1
        db.commit()
    return {"criados": criados, "ignorados": ignorados, "linhas_invalidas": invalidas}


@app.delete("/api/admin/alunos/{aluno_id}/rosto")
def admin_remover_rosto(aluno_id: int, x_admin_pin: Optional[str] = Header(None)):
    """Apaga só o rosto (o aluno continua na turma e pode usar nome + matrícula)."""
    _auth(x_admin_pin)
    with SessionLocal() as db:
        a = db.get(Aluno, aluno_id)
        if not a:
            raise HTTPException(404, "Aluno não encontrado")
        a.embedding_json = None
        a.consentimento_em = None
        db.commit()
        return {"ok": True}


@app.delete("/api/admin/alunos/{aluno_id}")
def admin_apagar_aluno(aluno_id: int, x_admin_pin: Optional[str] = Header(None)):
    _auth(x_admin_pin)
    with SessionLocal() as db:
        a = db.get(Aluno, aluno_id)
        if not a:
            raise HTTPException(404, "Aluno não encontrado")
        for p in list(a.presencas):
            db.delete(p)
        db.delete(a); db.commit()
        return {"ok": True}


# Estáticos por último (as rotas /api têm prioridade). Pesos em /models/...
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False)
