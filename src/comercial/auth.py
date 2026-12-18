"""Autenticação e escopo de acesso.

Perfis: admin (tudo + gestão de usuários), diretoria (rede toda),
regional (só as lojas da sua região) e loja (só a própria loja).
O escopo fica no banco de usuários (coluna ``escopo``), não em arquivo
solto: ``ALL``, ``REG:<regiao>`` ou ``LOJA:<codigo>``.

Senhas: PBKDF2-HMAC-SHA256 com sal aleatório de 32 bytes, formato
versionado (``v2`` + iterações + sal + hash), comparação em tempo
constante e custo igual para usuário inexistente (não vaza existência).
"""
from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3

PERFIL_ADMIN = "admin"
PERFIL_DIRETORIA = "diretoria"
PERFIL_REGIONAL = "regional"
PERFIL_LOJA = "loja"
PERFIS = {PERFIL_ADMIN, PERFIL_DIRETORIA, PERFIL_REGIONAL, PERFIL_LOJA}

SENHA_MIN = 10
_MAGIC = b"v2"


def iteracoes() -> int:
    return int(os.environ.get("PBKDF2_ITER", "600000"))


def hash_senha(senha: str) -> bytes:
    salt = os.urandom(32)
    dk = hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), salt, iteracoes())
    return _MAGIC + iteracoes().to_bytes(4, "big") + salt + dk


def _desmontar(stored: bytes):
    stored = bytes(stored)
    if len(stored) == 70 and stored[:2] == _MAGIC:
        return int.from_bytes(stored[2:6], "big"), stored[6:38], stored[38:]
    raise ValueError("formato de hash desconhecido")


def verificar_senha(stored: bytes, fornecida: str) -> bool:
    try:
        it, salt, esperado = _desmontar(stored)
    except (ValueError, TypeError):
        return False
    calculado = hashlib.pbkdf2_hmac("sha256", fornecida.encode("utf-8"), salt, it)
    return hmac.compare_digest(calculado, esperado)


def gastar_tempo_hash(senha: str) -> None:
    """Custo equivalente ao de uma verificação real (anti-enumeração)."""
    hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), b"\x00" * 32, iteracoes())


def fingerprint_senha(stored: bytes) -> str:
    """Impressão curta do hash p/ invalidar sessões quando a senha muda."""
    return hashlib.sha256(bytes(stored)).hexdigest()[:16]


def escopo_valido(perfil: str, escopo: str) -> bool:
    escopo = (escopo or "").strip().upper()
    if perfil in (PERFIL_ADMIN, PERFIL_DIRETORIA):
        return escopo in ("", "ALL")
    if perfil == PERFIL_REGIONAL:
        return escopo.startswith("REG:") and len(escopo) > 4
    if perfil == PERFIL_LOJA:
        return escopo.startswith("LOJA:") and escopo[5:].isdigit()
    return False


def interpretar_escopo(perfil: str, escopo: str):
    """Devolve ('ALL', None) | ('REG', regiao) | ('LOJA', codigo) | (None, None)."""
    escopo = (escopo or "").strip().upper()
    if perfil in (PERFIL_ADMIN, PERFIL_DIRETORIA):
        return "ALL", None
    if perfil == PERFIL_REGIONAL and escopo.startswith("REG:"):
        return "REG", escopo[4:]
    if perfil == PERFIL_LOJA and escopo.startswith("LOJA:") and escopo[5:].isdigit():
        return "LOJA", int(escopo[5:])
    return None, None


def conectar_auth(caminho) -> sqlite3.Connection:
    conn = sqlite3.connect(str(caminho), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000;")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS usuarios (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            nome TEXT NOT NULL,
            perfil TEXT NOT NULL,
            escopo TEXT NOT NULL DEFAULT 'ALL',
            senha BLOB NOT NULL,
            trocar_senha INTEGER NOT NULL DEFAULT 0
        )""")
    return conn


def criar_usuario(conn, username, nome, perfil, escopo, senha, trocar_senha=1):
    username = username.strip().lower()
    if perfil not in PERFIS:
        raise ValueError("perfil inválido")
    if not escopo_valido(perfil, escopo):
        raise ValueError("escopo inválido para o perfil")
    if len(senha) < SENHA_MIN:
        raise ValueError(f"senha precisa de pelo menos {SENHA_MIN} caracteres")
    escopo = (escopo or "ALL").strip().upper()
    cur = conn.execute(
        "INSERT INTO usuarios (username, nome, perfil, escopo, senha, trocar_senha)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (username, nome.strip() or username, perfil, escopo,
         hash_senha(senha), int(trocar_senha)))
    conn.commit()
    return cur.lastrowid
