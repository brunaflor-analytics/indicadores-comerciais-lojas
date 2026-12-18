"""Carga ETL: arquivos de indicadores -> SQLite (schema + views).

Princípios herdados do sistema real, aqui com entrada em CSV genérico:

- Tabela longa central (``f_valor``): cada métrica de cada loja/período
  é uma linha. Métrica nova entra sem migração de schema.
- Indicador é sempre numerador/denominador agregados (nunca média de
  percentuais entre lojas).
- Carga idempotente "substitui o período": recarregar o mês atual
  apaga e regrava só aquele (fonte, período); meses fechados ficam
  intactos. Arquivo com o mesmo hash da última carga é pulado.
- ``carga_log`` registra fonte, período, linhas, status e hash —
  só o nome-base do arquivo, nunca caminho completo.
- NPS sem dados pessoais: só nota, data, canal e loja.
"""
from __future__ import annotations

import csv
import hashlib
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("comercial.carga")

SCHEMA = """
CREATE TABLE IF NOT EXISTS dim_loja (
    codigo  INTEGER PRIMARY KEY,
    nome    TEXT NOT NULL,
    regiao  TEXT NOT NULL,
    ativo   INTEGER NOT NULL DEFAULT 1,
    oferece_servicos INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS dim_periodo (
    codigo TEXT PRIMARY KEY,           -- YYYY_MM
    ano INTEGER NOT NULL, mes INTEGER NOT NULL,
    inicio TEXT NOT NULL, fim TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS f_valor (
    fonte TEXT NOT NULL, periodo TEXT NOT NULL, loja INTEGER NOT NULL,
    metrica TEXT NOT NULL, valor REAL NOT NULL,
    PRIMARY KEY (fonte, periodo, loja, metrica)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS f_receita_dia (
    dia TEXT NOT NULL, loja INTEGER NOT NULL, receita REAL NOT NULL,
    PRIMARY KEY (dia, loja)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS meta_mes_loja (
    periodo TEXT NOT NULL, loja INTEGER NOT NULL, meta REAL NOT NULL,
    PRIMARY KEY (periodo, loja)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS meta_faixa (
    indicador TEXT NOT NULL, minimo REAL NOT NULL, pontos REAL NOT NULL,
    PRIMARY KEY (indicador, minimo)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS carga_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    arquivo TEXT NOT NULL, fonte TEXT NOT NULL, periodo TEXT,
    sha256 TEXT, linhas INTEGER, status TEXT NOT NULL, msg TEXT,
    em TEXT NOT NULL
);
"""

# indicador -> (fonte, métrica numerador, métrica denominador)
DEFINICOES = {
    "RECEITA_META": ("receita", "RECEITA", "META_RECEITA"),
    "BOLETO_MEDIO": ("receita", "BOLETO_MEDIO", "META_BOLETO"),
    "NPS": ("nps", "PROMOTORES_LIQUIDOS", "RESPOSTAS"),
    "SERVICOS": ("servicos", "SERVICOS_COMPLETOS", "META_SERVICOS"),
    "ID_CLIENTE": ("id_cliente", "IDENTIFICADOS", "ATENDIMENTOS"),
    "RESGATE": ("resgate", "RESGATES", "ELEGIVEIS"),
    "SHARE_CATEGORIAS": ("share", "RECEITA_CATEGORIAS_FOCO", "RECEITA_TOTAL_CATEGORIAS"),
}


def _views_sql() -> str:
    partes = ["DROP VIEW IF EXISTS v_indicador_rede;",
              "DROP VIEW IF EXISTS v_indicador;",
              "CREATE VIEW v_indicador AS"]
    selects = []
    for indicador, (fonte, num, den) in DEFINICOES.items():
        # Nomes de métrica são constantes deste módulo, nunca entrada do usuário.
        selects.append(
            f"SELECT '{indicador}' AS indicador, periodo, loja, "
            f"SUM(CASE WHEN metrica = '{num}' THEN valor END) AS numerador, "
            f"SUM(CASE WHEN metrica = '{den}' THEN valor END) AS denominador, "
            f"SUM(CASE WHEN metrica = '{num}' THEN valor END) * 1.0 / "
            f"NULLIF(SUM(CASE WHEN metrica = '{den}' THEN valor END), 0) AS valor "
            f"FROM f_valor WHERE fonte = '{fonte}' GROUP BY periodo, loja")
    partes.append("\nUNION ALL\n".join(selects) + ";")
    partes.append(
        "CREATE VIEW v_indicador_rede AS "
        "SELECT indicador, periodo, SUM(numerador) AS numerador, "
        "SUM(denominador) AS denominador, "
        "SUM(numerador) * 1.0 / NULLIF(SUM(denominador), 0) AS valor, "
        "COUNT(*) AS n_lojas FROM v_indicador GROUP BY indicador, periodo;")
    return "\n".join(partes)


def conectar(caminho) -> sqlite3.Connection:
    conn = sqlite3.connect(str(caminho), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 30000;")
    return conn


def criar_banco(caminho) -> sqlite3.Connection:
    conn = conectar(caminho)
    conn.executescript(SCHEMA)
    conn.executescript(_views_sql())
    conn.commit()
    return conn


def _agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hash_arquivo(caminho: Path) -> str:
    return hashlib.sha256(Path(caminho).read_bytes()).hexdigest()


def _ja_carregado(conn, arquivo: str, sha: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM carga_log WHERE arquivo = ? AND sha256 = ? AND status = 'ok'",
        (arquivo, sha)).fetchone()
    return row is not None


def _registrar(conn, arquivo, fonte, periodo, sha, linhas, status, msg=""):
    conn.execute(
        "INSERT INTO carga_log (arquivo, fonte, periodo, sha256, linhas, status, msg, em)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (Path(arquivo).name, fonte, periodo, sha, linhas, status, msg[:300], _agora()))


def _ler_csv(caminho):
    with open(caminho, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def carregar_lojas(conn, caminho_csv) -> int:
    linhas = _ler_csv(caminho_csv)
    for r in linhas:
        conn.execute(
            "INSERT INTO dim_loja (codigo, nome, regiao, ativo, oferece_servicos)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(codigo) DO UPDATE SET nome=excluded.nome,"
            " regiao=excluded.regiao, ativo=excluded.ativo,"
            " oferece_servicos=excluded.oferece_servicos",
            (int(r["codigo"]), r["nome"], r["regiao"],
             int(r.get("ativo") or 1), int(r.get("oferece_servicos") or 1)))
    return len(linhas)


def carregar_periodos(conn, caminho_csv) -> int:
    linhas = _ler_csv(caminho_csv)
    for r in linhas:
        conn.execute(
            "INSERT OR REPLACE INTO dim_periodo (codigo, ano, mes, inicio, fim)"
            " VALUES (?, ?, ?, ?, ?)",
            (r["codigo"], int(r["ano"]), int(r["mes"]), r["inicio"], r["fim"]))
    return len(linhas)


def carregar_faixas(conn, caminho_csv) -> int:
    linhas = _ler_csv(caminho_csv)
    conn.execute("DELETE FROM meta_faixa")
    for r in linhas:
        conn.execute("INSERT INTO meta_faixa (indicador, minimo, pontos) VALUES (?, ?, ?)",
                     (r["indicador"], float(r["minimo"]), float(r["pontos"])))
    return len(linhas)


def carregar_valores(conn, caminho_csv, fonte: str) -> dict:
    """Carrega métricas longas substituindo cada (fonte, período) do arquivo."""
    caminho_csv = Path(caminho_csv)
    sha = _hash_arquivo(caminho_csv)
    if _ja_carregado(conn, caminho_csv.name, sha):
        log.info("carga pulada (hash igual): %s", caminho_csv.name)
        return {"status": "pulado", "linhas": 0}
    try:
        linhas = _ler_csv(caminho_csv)
        periodos = sorted({r["periodo"] for r in linhas})
        for periodo in periodos:
            conn.execute("DELETE FROM f_valor WHERE fonte = ? AND periodo = ?",
                         (fonte, periodo))
        for r in linhas:
            conn.execute(
                "INSERT OR REPLACE INTO f_valor (fonte, periodo, loja, metrica, valor)"
                " VALUES (?, ?, ?, ?, ?)",
                (fonte, r["periodo"], int(r["loja"]), r["metrica"], float(r["valor"])))
        for periodo in periodos:
            n = sum(1 for r in linhas if r["periodo"] == periodo)
            _registrar(conn, caminho_csv.name, fonte, periodo, sha, n, "ok")
        conn.commit()
        return {"status": "ok", "linhas": len(linhas), "periodos": periodos}
    except Exception as exc:  # registra e propaga: carga parcial não passa em silêncio
        conn.rollback()
        _registrar(conn, caminho_csv.name, fonte, None, sha, 0, "erro", str(exc))
        conn.commit()
        log.exception("falha na carga de %s", caminho_csv.name)
        raise


def carregar_receita_dia(conn, caminho_csv) -> int:
    linhas = _ler_csv(caminho_csv)
    for r in linhas:
        conn.execute(
            "INSERT OR REPLACE INTO f_receita_dia (dia, loja, receita) VALUES (?, ?, ?)",
            (r["dia"], int(r["loja"]), float(r["receita"])))
    return len(linhas)


def carregar_metas(conn, caminho_csv) -> int:
    linhas = _ler_csv(caminho_csv)
    for r in linhas:
        conn.execute(
            "INSERT OR REPLACE INTO meta_mes_loja (periodo, loja, meta) VALUES (?, ?, ?)",
            (r["periodo"], int(r["loja"]), float(r["meta"])))
    return len(linhas)
