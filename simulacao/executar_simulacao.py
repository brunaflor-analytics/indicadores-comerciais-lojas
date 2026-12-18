"""Demonstração de ponta a ponta com dados 100% sintéticos.

1. Gera CSVs fictícios; 2. carrega no SQLite (ETL idempotente);
3. cria usuários fictícios de cada perfil; 4. sobe a app em modo de
teste e confere login, escopo e páginas principais; 5. grava um
resumo em exemplos_saida/resumo_simulacao.json.

Uso:
    pip install -r requirements.txt
    python simulacao/executar_simulacao.py
    # para navegar: as instruções de subida local são impressas ao final
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# Senhas fictícias só da demonstração local; nunca reutilize em produção.
USUARIOS_DEMO = [
    ("admin_demo", "Admin Demonstração", "admin", "ALL", "demo-admin-2026"),
    ("diretoria_demo", "Diretoria Demonstração", "diretoria", "ALL", "demo-diretoria-2026"),
    ("regional_demo", "Regional Demonstração", "regional", "REG:NORTE", "demo-regional-2026"),
    ("loja_demo", "Loja Demonstração", "loja", "LOJA:1001", "demo-loja-2026"),
]


def preparar_bancos(pasta_dados: Path, db_ind: Path, db_auth: Path):
    from comercial import auth, carga
    from gerar_dados_sinteticos import gerar

    gerar(pasta_dados)
    for db in (db_ind, db_auth):
        if db.exists():
            db.unlink()
    conn = carga.criar_banco(db_ind)
    carga.carregar_lojas(conn, pasta_dados / "lojas.csv")
    carga.carregar_periodos(conn, pasta_dados / "periodos.csv")
    carga.carregar_faixas(conn, pasta_dados / "faixas.csv")
    resultados = {}
    for arquivo in sorted(pasta_dados.glob("valores_*.csv")):
        fonte = arquivo.stem.removeprefix("valores_")
        resultados[fonte] = carga.carregar_valores(conn, arquivo, fonte)
        # Segunda carga do mesmo arquivo: hash igual -> pulada (idempotência).
        resultados[fonte + " (recarga)"] = carga.carregar_valores(
            conn, arquivo, fonte)
    carga.carregar_metas(conn, pasta_dados / "metas.csv")
    carga.carregar_receita_dia(conn, pasta_dados / "receita_dia.csv")
    conn.commit()
    resumo_db = {
        "lojas_ficticias": conn.execute(
            "SELECT COUNT(*) FROM dim_loja").fetchone()[0],
        "periodos": conn.execute(
            "SELECT COUNT(*) FROM dim_periodo").fetchone()[0],
        "linhas_metricas": conn.execute(
            "SELECT COUNT(*) FROM f_valor").fetchone()[0],
        "dias_receita": conn.execute(
            "SELECT COUNT(*) FROM f_receita_dia").fetchone()[0],
    }
    conn.close()

    conn_auth = auth.conectar_auth(db_auth)
    for username, nome, perfil, escopo, senha in USUARIOS_DEMO:
        auth.criar_usuario(conn_auth, username, nome, perfil, escopo, senha,
                           trocar_senha=0)
    conn_auth.close()
    return resultados, resumo_db


def _csrf(cliente, caminho="/login"):
    html = cliente.get(caminho).get_data(as_text=True)
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    return m.group(1) if m else ""


def conferir_app(db_ind: Path, db_auth: Path):
    os.environ.setdefault("SECRET_KEY", "segredo-ficticio-so-da-demonstracao")
    os.environ["COOKIE_SECURE"] = "0"  # demonstração local em http
    from comercial.app import criar_app

    app = criar_app({"DB_INDICADORES": str(db_ind), "DB_AUTH": str(db_auth),
                     "TESTING": True, "SESSION_COOKIE_SECURE": False})
    checagens = {}

    def login(cliente, username, senha):
        return cliente.post("/login", data={
            "username": username, "password": senha,
            "csrf_token": _csrf(cliente)})

    c = app.test_client()
    checagens["sem_login_redireciona"] = c.get("/mes").status_code == 302
    checagens["login_admin"] = login(
        c, "admin_demo", "demo-admin-2026").status_code == 302
    for rota in ("/mes", "/dia", "/lojas", "/loja/1001", "/historico",
                 "/projecao", "/admin"):
        checagens[f"admin GET {rota}"] = c.get(rota).status_code == 200

    c_loja = app.test_client()
    login(c_loja, "loja_demo", "demo-loja-2026")
    checagens["loja_ve_a_propria"] = c_loja.get("/loja/1001").status_code == 200
    checagens["loja_nao_ve_outra"] = c_loja.get("/loja/2001").status_code in (302, 403)
    checagens["loja_sem_admin"] = c_loja.get("/admin").status_code in (302, 403)

    c_reg = app.test_client()
    login(c_reg, "regional_demo", "demo-regional-2026")
    checagens["regional_ve_sua_regiao"] = c_reg.get("/loja/1002").status_code == 200
    checagens["regional_nao_ve_outra_regiao"] = \
        c_reg.get("/loja/2001").status_code == 403

    c_senha = app.test_client()
    checagens["senha_errada_recusada"] = b"inv" in login(
        c_senha, "admin_demo", "senha-errada-ficticia").data
    return checagens


def main():
    pasta_dados = RAIZ / "simulacao" / "dados_sinteticos"
    db_ind = RAIZ / "simulacao" / "demo_indicadores.db"
    db_auth = RAIZ / "simulacao" / "demo_auth.db"
    cargas, resumo_db = preparar_bancos(pasta_dados, db_ind, db_auth)
    checagens = conferir_app(db_ind, db_auth)
    resumo = {
        "aviso": "Demonstração com dados 100% sintéticos; nenhum dado real.",
        "banco_ficticio": resumo_db,
        "cargas": cargas,
        "checagens_app": checagens,
        "todas_checagens_ok": all(checagens.values()),
    }
    saida = RAIZ / "exemplos_saida" / "resumo_simulacao.json"
    saida.parent.mkdir(exist_ok=True)
    saida.write_text(json.dumps(resumo, ensure_ascii=False, indent=2),
                     encoding="utf-8")
    print(json.dumps(resumo, ensure_ascii=False, indent=2))
    print("\nPara navegar na demonstração (local, dados fictícios):")
    print("  SECRET_KEY=segredo-ficticio COOKIE_SECURE=0 \\")
    print("  DB_INDICADORES_PATH=simulacao/demo_indicadores.db ""DB_AUTH_PATH=simulacao/demo_auth.db \\")
    print("  PYTHONPATH=src python -m comercial.app")
    print("  Usuários fictícios: admin_demo / diretoria_demo / "
          "regional_demo / loja_demo (senhas no README).")
    if not resumo["todas_checagens_ok"]:
        raise SystemExit("Alguma checagem da demonstração falhou.")


if __name__ == "__main__":
    main()
