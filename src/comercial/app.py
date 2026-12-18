"""Aplicação web de indicadores comerciais por loja (versão pública).

Lê um SQLite de indicadores em modo somente-leitura (gerado pela carga
ETL) e um SQLite separado de usuários. Páginas: resumo do mês, resumo
do dia, ranking de lojas, detalhe por loja, histórico, projeção e
painel administrativo (saúde das cargas + usuários).

Segurança (ver AUDITORIA na versão interna / README):
- SECRET_KEY obrigatória por variável de ambiente, sem valor padrão.
- Cookie de sessão HttpOnly, SameSite=Lax e Secure por padrão.
- CSRF em todo POST; logout só via POST.
- Rate limit de login por IP e por usuário (memória do processo:
  rode com 1 processo ou troque o armazenamento).
- IP do cliente só é lido de cabeçalhos de proxy se TRUST_PROXY=1.
- SQL sempre parametrizado; filtro de escopo entra como placeholders.
- Sessão revalidada no banco a cada requisição: trocar a senha ou
  excluir o usuário derruba as outras sessões.
"""
from __future__ import annotations

import logging
import os
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from datetime import date, timedelta
from functools import wraps
from pathlib import Path

from flask import (Flask, abort, flash, g, redirect, render_template,
                   request, session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix

from . import auth as auth_mod
from .diarizacao import meta_diaria, pesos_do_mes, pesos_por_dia_semana, ritmo
from .regras import (ORDEM_INDICADORES, delta_pct, fmt_brl, fmt_int, fmt_pct,
                     info_indicador, periodo_label, pontuacao,
                     pontos_por_faixa)

log = logging.getLogger("comercial.app")
log_seg = logging.getLogger("comercial.seguranca")

BASE = Path(__file__).resolve().parents[2]


def _ip_cliente() -> str:
    # Cabeçalho de CDN só é confiável atrás da CDN; sem TRUST_PROXY,
    # vale o IP da conexão (senão o rate limit é burlável por header).
    if os.environ.get("TRUST_PROXY") == "1":
        cf = request.headers.get("CF-Connecting-IP")
        if cf:
            return cf
    return request.remote_addr or "-"


class LimitadorLogin:
    """Janela deslizante em memória: tentativas por chave (IP/usuário)."""

    def __init__(self, maximo=10, janela_seg=300):
        self.maximo = maximo
        self.janela = janela_seg
        self._tentativas = defaultdict(deque)

    def excedeu(self, chave: str) -> bool:
        agora = time.monotonic()
        fila = self._tentativas[chave]
        while fila and fila[0] < agora - self.janela:
            fila.popleft()
        return len(fila) >= self.maximo

    def registrar(self, chave: str) -> None:
        self._tentativas[chave].append(time.monotonic())


def criar_app(config: dict | None = None) -> Flask:
    app = Flask(__name__,
                template_folder=str(BASE / "templates"),
                static_folder=str(BASE / "static"))
    secret = os.environ.get("SECRET_KEY")
    if config and config.get("SECRET_KEY"):
        secret = config["SECRET_KEY"]
    if not secret:
        raise RuntimeError("SECRET_KEY ausente: defina a variável de ambiente.")
    app.secret_key = secret
    app.config.update(
        DB_INDICADORES=os.environ.get("DB_INDICADORES_PATH", "demo_indicadores.db"),
        DB_AUTH=os.environ.get("DB_AUTH_PATH", "demo_auth.db"),
        SESSION_COOKIE_NAME="comercial_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "1") == "1",
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(
            hours=int(os.environ.get("SESSAO_HORAS", "8"))),
        MAX_CONTENT_LENGTH=1024 * 1024,
    )
    if config:
        app.config.update(config)
    if os.environ.get("TRUST_PROXY") == "1":
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    limitador = LimitadorLogin(
        maximo=int(os.environ.get("LOGIN_MAX_TENTATIVAS", "10")),
        janela_seg=int(os.environ.get("LOGIN_JANELA_SEG", "300")))
    app.extensions["limitador_login"] = limitador

    # ------------------------------------------------------------- banco
    def db_indicadores() -> sqlite3.Connection:
        if "db" not in g:
            caminho = Path(app.config["DB_INDICADORES"]).resolve()
            # mode=ro: o app nunca grava no banco de indicadores e não
            # cria arquivo vazio se o caminho estiver errado.
            conn = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 30000;")
            g.db = conn
        return g.db

    @app.teardown_appcontext
    def _fechar_db(_exc):
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    def consultar(sql, params=()):
        return db_indicadores().execute(sql, params).fetchall()

    def consultar_um(sql, params=()):
        return db_indicadores().execute(sql, params).fetchone()

    # ------------------------------------------------------------- CSRF
    def csrf_token() -> str:
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    app.jinja_env.globals.update(
        csrf_token=csrf_token, info_indicador=info_indicador,
        periodo_label=periodo_label, ORDEM_INDICADORES=ORDEM_INDICADORES)
    app.jinja_env.filters.update(brl=fmt_brl, pct=fmt_pct, inteiro=fmt_int)

    @app.before_request
    def _csrf_e_sessao():
        if request.method == "POST":
            enviado = request.form.get("csrf_token", "")
            if not session.get("csrf") or not secrets.compare_digest(
                    enviado, session["csrf"]):
                log_seg.warning("CSRF recusado | ip=%s | path=%s",
                                _ip_cliente(), request.path)
                abort(400)
        if request.endpoint in (None, "static", "login") or "user_id" not in session:
            return None
        try:
            with auth_mod.conectar_auth(app.config["DB_AUTH"]) as conn:
                row = conn.execute("SELECT * FROM usuarios WHERE id = ?",
                                   (session["user_id"],)).fetchone()
        except sqlite3.Error:
            log_seg.exception("banco de usuários indisponível")
            abort(503)
        if row is None or session.get("pw_fp") != auth_mod.fingerprint_senha(row["senha"]):
            log_seg.info("sessão invalidada | ip=%s", _ip_cliente())
            session.clear()
            return None
        tipo, valor = auth_mod.interpretar_escopo(row["perfil"], row["escopo"])
        session.update(perfil=row["perfil"], username=row["username"],
                       nome=row["nome"], escopo_tipo=tipo, escopo_valor=valor,
                       trocar_senha=bool(row["trocar_senha"]))
        if row["trocar_senha"] and request.endpoint not in ("trocar_senha", "logout"):
            return redirect(url_for("trocar_senha"))
        return None

    @app.after_request
    def _cabecalhos(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self'; "
            "script-src 'self'; base-uri 'self'; frame-ancestors 'none'")
        if app.config["SESSION_COOKIE_SECURE"]:
            resp.headers.setdefault("Strict-Transport-Security",
                                    "max-age=31536000")
        if resp.mimetype == "text/html":
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.errorhandler(404)
    def _nao_encontrado(_e):
        return render_template("erro.html", codigo=404,
                               mensagem="Página não encontrada."), 404

    @app.errorhandler(500)
    def _erro_interno(_e):
        log.exception("erro interno")
        return render_template("erro.html", codigo=500,
                               mensagem="Erro interno. Tente novamente."), 500

    # ------------------------------------------------------------- escopo
    def lojas_permitidas():
        """Códigos permitidos ao usuário; None = rede toda."""
        tipo, valor = session.get("escopo_tipo"), session.get("escopo_valor")
        if tipo == "LOJA":
            return [int(valor)]
        if tipo == "REG":
            return [r["codigo"] for r in consultar(
                "SELECT codigo FROM dim_loja WHERE regiao = ? AND ativo = 1",
                (valor,))]
        return None

    def clausula_loja(alias="loja"):
        """(trecho SQL com placeholders, params) p/ filtrar pelo escopo.

        ``alias`` é sempre literal interno; valores vão parametrizados.
        """
        if alias not in ("loja", "f.loja", "v.loja", "d.codigo"):
            raise ValueError("alias não permitido")
        permitidas = lojas_permitidas()
        if permitidas is None:
            return "", ()
        if not permitidas:
            return " AND 1 = 0 ", ()
        marks = ",".join("?" for _ in permitidas)
        return f" AND {alias} IN ({marks}) ", tuple(permitidas)

    def requer_login(f):
        @wraps(f)
        def interna(*a, **kw):
            if "user_id" not in session:
                return redirect(url_for("login"))
            if session.get("perfil") not in auth_mod.PERFIS:
                session.clear()
                return redirect(url_for("login"))
            if session.get("escopo_tipo") is None:
                flash("Usuário sem escopo válido. Fale com o administrador.",
                      "danger")
                session.clear()
                return redirect(url_for("login"))
            # Loja só acessa a própria página (e troca de senha/logout).
            if (session.get("perfil") == auth_mod.PERFIL_LOJA
                    and request.endpoint not in ("loja", "trocar_senha", "logout")):
                return redirect(url_for("loja", codigo=session["escopo_valor"]))
            return f(*a, **kw)
        return interna

    def requer_admin(f):
        @wraps(f)
        @requer_login
        def interna(*a, **kw):
            if session.get("perfil") != auth_mod.PERFIL_ADMIN:
                log_seg.warning("acesso admin negado | usuario=%s | ip=%s",
                                session.get("username"), _ip_cliente())
                flash("Área restrita ao administrador.", "danger")
                return redirect(url_for("mes"))
            return f(*a, **kw)
        return interna

    # ------------------------------------------------------------- dados
    def periodos():
        return [r["codigo"] for r in consultar(
            "SELECT codigo FROM dim_periodo ORDER BY codigo")]

    def periodo_atual():
        ps = periodos()
        pedido = request.args.get("periodo", "")
        return pedido if pedido in ps else (ps[-1] if ps else None)

    def faixas():
        resultado = {}
        for r in consultar("SELECT indicador, minimo, pontos FROM meta_faixa"):
            resultado.setdefault(r["indicador"], []).append(
                (r["minimo"], r["pontos"]))
        return resultado

    def valores_periodo(periodo, loja=None):
        """{indicador: valor} da rede (escopo aplicado) ou de uma loja."""
        if loja is not None:
            rows = consultar(
                "SELECT indicador, valor FROM v_indicador"
                " WHERE periodo = ? AND loja = ?", (periodo, loja))
        else:
            extra, params = clausula_loja("loja")
            rows = consultar(
                "SELECT indicador, SUM(numerador) * 1.0 /"
                " NULLIF(SUM(denominador), 0) AS valor FROM v_indicador"
                f" WHERE periodo = ? {extra} GROUP BY indicador",
                (periodo, *params))
        return {r["indicador"]: r["valor"] for r in rows}

    def lojas_info():
        extra, params = clausula_loja("d.codigo")
        return consultar(
            "SELECT d.codigo, d.nome, d.regiao, d.oferece_servicos"
            f" FROM dim_loja d WHERE d.ativo = 1 {extra} ORDER BY d.codigo",
            params)

    def indicadores_validos(loja_row):
        validos = set(ORDEM_INDICADORES)
        if loja_row is not None and not loja_row["oferece_servicos"]:
            validos.discard("SERVICOS")
        return validos

    def tiles(periodo, loja=None, loja_row=None):
        fx = faixas()
        valores = valores_periodo(periodo, loja)
        validos = indicadores_validos(loja_row)
        lista = []
        for cod in ORDEM_INDICADORES:
            valor = valores.get(cod)
            lista.append(dict(
                cod=cod, valor=valor,
                pontos=pontos_por_faixa(fx.get(cod), valor),
                maximo=max((p for _, p in fx.get(cod, [])), default=None),
                valido=cod in validos))
        placar = pontuacao(valores, fx, validos)
        return lista, placar

    @app.context_processor
    def _contexto():
        try:
            row = consultar_um(
                "SELECT MAX(em) AS em FROM carga_log WHERE status = 'ok'")
            carga_em = row["em"] if row else None
            row = consultar_um("SELECT MAX(dia) AS dia FROM f_receita_dia")
            dados_ate = row["dia"] if row else None
        except sqlite3.Error:
            carga_em = dados_ate = None
        return dict(carga_em=carga_em, dados_ate=dados_ate,
                    eh_admin=session.get("perfil") == auth_mod.PERFIL_ADMIN)

    # ------------------------------------------------------------- rotas
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            username = request.form.get("username", "").strip().lower()
            senha = request.form.get("password", "")
            chaves = (f"ip:{_ip_cliente()}", f"u:{username}")
            if any(limitador.excedeu(c) for c in chaves):
                log_seg.warning("login bloqueado por rate limit | ip=%s",
                                _ip_cliente())
                return render_template("login.html", bloqueado=True), 429
            for c in chaves:
                limitador.registrar(c)
            with auth_mod.conectar_auth(app.config["DB_AUTH"]) as conn:
                usuario = conn.execute(
                    "SELECT * FROM usuarios WHERE username = ?",
                    (username,)).fetchone()
            if usuario and auth_mod.verificar_senha(usuario["senha"], senha):
                tipo, valor = auth_mod.interpretar_escopo(
                    usuario["perfil"], usuario["escopo"])
                session.clear()
                session.permanent = True
                session.update(
                    user_id=usuario["id"], username=usuario["username"],
                    nome=usuario["nome"], perfil=usuario["perfil"],
                    escopo_tipo=tipo, escopo_valor=valor,
                    pw_fp=auth_mod.fingerprint_senha(usuario["senha"]))
                csrf_token()
                log_seg.info("login ok | usuario=%s | ip=%s",
                             username, _ip_cliente())
                if usuario["trocar_senha"]:
                    return redirect(url_for("trocar_senha"))
                if tipo == "LOJA":
                    return redirect(url_for("loja", codigo=valor))
                return redirect(url_for("mes"))
            if not usuario:
                auth_mod.gastar_tempo_hash(senha)
            log_seg.warning("login falhou | ip=%s", _ip_cliente())
            flash("Usuário ou senha inválidos.", "danger")
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    def logout():
        if "user_id" in session:
            log_seg.info("logout | usuario=%s | ip=%s",
                         session.get("username"), _ip_cliente())
        session.clear()
        return redirect(url_for("login"))

    @app.route("/trocar-senha", methods=["GET", "POST"])
    @requer_login
    def trocar_senha():
        erro = None
        if request.method == "POST":
            atual = request.form.get("senha_atual", "")
            nova = request.form.get("nova_senha", "")
            confirma = request.form.get("confirmar", "")
            with auth_mod.conectar_auth(app.config["DB_AUTH"]) as conn:
                usuario = conn.execute(
                    "SELECT * FROM usuarios WHERE id = ?",
                    (session["user_id"],)).fetchone()
                if not auth_mod.verificar_senha(usuario["senha"], atual):
                    erro = "Senha atual incorreta."
                elif len(nova) < auth_mod.SENHA_MIN:
                    erro = (f"A nova senha precisa de pelo menos "
                            f"{auth_mod.SENHA_MIN} caracteres.")
                elif nova != confirma:
                    erro = "As senhas não conferem."
                elif nova.lower() == usuario["username"]:
                    erro = "A senha não pode ser igual ao login."
                elif auth_mod.verificar_senha(usuario["senha"], nova):
                    erro = "A nova senha precisa ser diferente da atual."
                else:
                    blob = auth_mod.hash_senha(nova)
                    conn.execute(
                        "UPDATE usuarios SET senha = ?, trocar_senha = 0"
                        " WHERE id = ?", (blob, usuario["id"]))
                    conn.commit()
                    session["pw_fp"] = auth_mod.fingerprint_senha(blob)
                    log_seg.info("senha alterada | usuario=%s",
                                 usuario["username"])
                    flash("Senha alterada.", "success")
                    if session.get("escopo_tipo") == "LOJA":
                        return redirect(url_for(
                            "loja", codigo=session["escopo_valor"]))
                    return redirect(url_for("mes"))
        return render_template("trocar_senha.html", erro=erro)

    @app.route("/")
    @requer_login
    def index():
        return redirect(url_for("mes"))

    @app.route("/mes")
    @requer_login
    def mes():
        periodo = periodo_atual()
        lista, placar = tiles(periodo)
        extra, params = clausula_loja("loja")
        receita = consultar_um(
            "SELECT SUM(valor) AS total FROM f_valor WHERE fonte = 'receita'"
            f" AND metrica = 'RECEITA' AND periodo = ? {extra}",
            (periodo, *params))
        meta = consultar_um(
            "SELECT SUM(meta) AS total FROM meta_mes_loja"
            f" WHERE periodo = ? {extra}", (periodo, *params))
        return render_template(
            "mes.html", periodo=periodo, periodos=periodos(), tiles=lista,
            placar=placar,
            receita=receita["total"] if receita else None,
            meta=meta["total"] if meta else None)

    @app.route("/dia")
    @requer_login
    def dia():
        extra, params = clausula_loja("f.loja")
        rows = consultar(
            "SELECT f.dia, SUM(f.receita) AS receita FROM f_receita_dia f"
            f" WHERE 1 = 1 {extra} GROUP BY f.dia ORDER BY f.dia DESC LIMIT 31",
            params)
        return render_template("dia.html", dias=rows)

    @app.route("/lojas")
    @requer_login
    def lojas():
        periodo = periodo_atual()
        fx = faixas()
        ranking = []
        for loja_row in lojas_info():
            valores = valores_periodo(periodo, loja_row["codigo"])
            placar = pontuacao(valores, fx, indicadores_validos(loja_row))
            ranking.append(dict(loja=loja_row, valores=valores, placar=placar))
        ranking.sort(key=lambda r: (r["placar"]["pct"] is None,
                                    -(r["placar"]["pct"] or 0)))
        return render_template("lojas.html", periodo=periodo,
                               periodos=periodos(), ranking=ranking)

    @app.route("/loja/<int:codigo>")
    @requer_login
    def loja(codigo):
        permitidas = lojas_permitidas()
        if permitidas is not None and codigo not in permitidas:
            log_seg.warning("loja fora do escopo | usuario=%s | loja=%s",
                            session.get("username"), codigo)
            abort(403)
        loja_row = consultar_um(
            "SELECT * FROM dim_loja WHERE codigo = ? AND ativo = 1", (codigo,))
        if loja_row is None:
            abort(404)
        periodo = periodo_atual()
        lista, placar = tiles(periodo, codigo, loja_row)
        # Ritmo do mês: meta diarizada pelo histórico da própria loja.
        ano, mes_num = int(periodo[:4]), int(periodo[5:])
        historico = [(date.fromisoformat(r["dia"]), r["receita"]) for r in consultar(
            "SELECT dia, receita FROM f_receita_dia WHERE loja = ?"
            " AND substr(dia, 1, 7) <> ?", (codigo, periodo.replace("_", "-")))]
        pesos = pesos_do_mes(ano, mes_num, pesos_por_dia_semana(historico))
        meta_row = consultar_um(
            "SELECT meta FROM meta_mes_loja WHERE periodo = ? AND loja = ?",
            (periodo, codigo))
        realizado = {date.fromisoformat(r["dia"]): r["receita"] for r in consultar(
            "SELECT dia, receita FROM f_receita_dia WHERE loja = ?"
            " AND substr(dia, 1, 7) = ?",
            (codigo, periodo.replace("_", "-")))}
        resumo_ritmo = None
        if meta_row and realizado:
            resumo_ritmo = ritmo(realizado, meta_diaria(meta_row["meta"], pesos),
                                 corte=max(realizado))
        return render_template(
            "loja.html", loja=loja_row, periodo=periodo, periodos=periodos(),
            tiles=lista, placar=placar, ritmo=resumo_ritmo,
            lojas=lojas_info())

    @app.route("/historico")
    @requer_login
    def historico():
        cod = request.args.get("indicador", ORDEM_INDICADORES[0])
        if cod not in ORDEM_INDICADORES:
            cod = ORDEM_INDICADORES[0]
        extra, params = clausula_loja("loja")
        rows = consultar(
            "SELECT periodo, SUM(numerador) * 1.0 /"
            " NULLIF(SUM(denominador), 0) AS valor FROM v_indicador"
            f" WHERE indicador = ? {extra} GROUP BY periodo ORDER BY periodo",
            (cod, *params))
        linhas = []
        anterior = None
        for r in rows:
            linhas.append(dict(periodo=r["periodo"], valor=r["valor"],
                               delta=delta_pct(r["valor"], anterior)))
            anterior = r["valor"]
        return render_template("historico.html", cod=cod, linhas=linhas)

    @app.route("/projecao")
    @requer_login
    def projecao():
        # Projeção simples e transparente: média dos últimos períodos
        # fechados por indicador, convertida em pontos pelas faixas.
        fx = faixas()
        extra, params = clausula_loja("loja")
        linhas = []
        for cod in ORDEM_INDICADORES:
            rows = consultar(
                "SELECT periodo, SUM(numerador) * 1.0 /"
                " NULLIF(SUM(denominador), 0) AS valor FROM v_indicador"
                f" WHERE indicador = ? {extra}"
                " GROUP BY periodo ORDER BY periodo DESC LIMIT 3",
                (cod, *params))
            valores = [r["valor"] for r in rows if r["valor"] is not None]
            media = sum(valores) / len(valores) if valores else None
            linhas.append(dict(cod=cod, media=media,
                               pontos=pontos_por_faixa(fx.get(cod), media)))
        return render_template("projecao.html", linhas=linhas)

    @app.route("/admin")
    @requer_admin
    def admin():
        fontes = consultar(
            "SELECT fonte, MAX(em) AS ultima_em, COUNT(*) AS total_ok,"
            " SUM(linhas) AS total_linhas FROM carga_log WHERE status = 'ok'"
            " GROUP BY fonte ORDER BY ultima_em DESC")
        logs = consultar(
            "SELECT id, em, fonte, periodo, linhas, status, msg, arquivo"
            " FROM carga_log ORDER BY id DESC LIMIT 40")
        with auth_mod.conectar_auth(app.config["DB_AUTH"]) as conn:
            usuarios = conn.execute(
                "SELECT id, username, nome, perfil, escopo, trocar_senha"
                " FROM usuarios ORDER BY perfil, username").fetchall()
        return render_template("admin.html", fontes=fontes, logs=logs,
                               usuarios=usuarios)

    @app.route("/admin/usuarios", methods=["POST"])
    @requer_admin
    def admin_usuarios():
        acao = request.form.get("acao", "")
        try:
            with auth_mod.conectar_auth(app.config["DB_AUTH"]) as conn:
                if acao == "criar":
                    auth_mod.criar_usuario(
                        conn,
                        request.form.get("username", ""),
                        request.form.get("nome", ""),
                        request.form.get("perfil", ""),
                        request.form.get("escopo", "ALL"),
                        request.form.get("senha", ""), trocar_senha=1)
                    log_seg.info("admin criou usuário | por=%s",
                                 session.get("username"))
                    flash("Usuário criado; troca de senha exigida no 1º acesso.",
                          "success")
                elif acao == "editar":
                    uid = request.form.get("user_id", type=int)
                    perfil = request.form.get("perfil", "")
                    escopo = request.form.get("escopo", "ALL").strip().upper()
                    # Username vem do banco (pelo id), nunca do formulário.
                    alvo = conn.execute(
                        "SELECT username FROM usuarios WHERE id = ?",
                        (uid,)).fetchone()
                    if alvo is None or perfil not in auth_mod.PERFIS \
                            or not auth_mod.escopo_valido(perfil, escopo):
                        flash("Dados inválidos.", "danger")
                    else:
                        conn.execute(
                            "UPDATE usuarios SET perfil = ?, escopo = ?"
                            " WHERE id = ?", (perfil, escopo, uid))
                        conn.commit()
                        log_seg.info("admin editou usuário %s | por=%s",
                                     alvo["username"], session.get("username"))
                        flash("Permissões atualizadas.", "success")
                elif acao == "senha":
                    uid = request.form.get("user_id", type=int)
                    nova = request.form.get("nova_senha", "")
                    if uid == session.get("user_id"):
                        flash("Para a própria senha, use Trocar senha "
                              "(exige a senha atual).", "danger")
                    elif len(nova) < auth_mod.SENHA_MIN:
                        flash("Senha curta demais.", "danger")
                    else:
                        conn.execute(
                            "UPDATE usuarios SET senha = ?, trocar_senha = 1"
                            " WHERE id = ?", (auth_mod.hash_senha(nova), uid))
                        conn.commit()
                        log_seg.info("admin resetou senha | por=%s",
                                     session.get("username"))
                        flash("Senha resetada; troca exigida no próximo acesso.",
                              "success")
                elif acao == "excluir":
                    uid = request.form.get("user_id", type=int)
                    if uid == session.get("user_id"):
                        flash("Você não pode excluir o próprio usuário.", "danger")
                    else:
                        conn.execute("DELETE FROM usuarios WHERE id = ?", (uid,))
                        conn.commit()
                        log_seg.info("admin excluiu usuário | por=%s",
                                     session.get("username"))
                        flash("Usuário removido.", "success")
        except sqlite3.IntegrityError:
            flash("Usuário já existe.", "danger")
        except ValueError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("admin"))

    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    criar_app().run(host="127.0.0.1",
                    port=int(os.environ.get("PORT", "5004")), debug=False)
