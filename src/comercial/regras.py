"""Regras de negócio puras: pontuação por faixas, medalhas e formatação pt-BR.

Sem acesso a banco ou a rede — testável isoladamente.
Os indicadores e as faixas abaixo são genéricos/fictícios nesta versão
pública; em uso real, faixas vêm da tabela ``meta_faixa`` (configuração),
nunca de valores embutidos no código.
"""
from __future__ import annotations

# Indicadores exibidos (código -> metadados de apresentação).
INDICADORES = {
    "RECEITA_META": dict(nome="Alcance da meta de receita", curto="Receita x meta", tipo="pct"),
    "BOLETO_MEDIO": dict(nome="Alcance da meta de boleto médio", curto="Boleto médio", tipo="pct"),
    "NPS": dict(nome="NPS — satisfação dos clientes", curto="NPS", tipo="pct"),
    "SERVICOS": dict(nome="Serviços em loja (realizados / meta)", curto="Serviços", tipo="pct"),
    "ID_CLIENTE": dict(nome="Clientes identificados / atendimentos", curto="ID Cliente", tipo="pct"),
    "RESGATE": dict(nome="Resgate de fidelidade", curto="Resgate", tipo="pct"),
    "SHARE_CATEGORIAS": dict(nome="Participação das categorias foco", curto="Share categorias", tipo="pct"),
}
ORDEM_INDICADORES = list(INDICADORES)

# Medalha pelo percentual dos pontos possíveis (maior limite primeiro).
MEDALHAS = [("Diamante", 0.95), ("Ouro", 0.85), ("Prata", 0.75), ("Bronze", 0.65)]

MESES_PT = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun",
            "Jul", "Ago", "Set", "Out", "Nov", "Dez"]


def info_indicador(codigo: str) -> dict:
    """Metadados do indicador; padrão razoável para código novo."""
    if codigo in INDICADORES:
        return INDICADORES[codigo]
    bonito = codigo.replace("_", " ").title()
    return dict(nome=bonito, curto=bonito, tipo="pct")


def pontos_por_faixa(faixas, valor):
    """Pontos da maior faixa cujo mínimo foi atingido; 0 se nenhuma.

    ``faixas``: iterável de (minimo, pontos). ``valor`` None -> None
    (sem dado não é o mesmo que zero).
    """
    if valor is None or not faixas:
        return None
    atingidas = [pts for minimo, pts in faixas if valor >= minimo - 1e-9]
    return max(atingidas) if atingidas else 0


def pontuacao(valores: dict, faixas_por_indicador: dict, indicadores_validos=None) -> dict:
    """Soma pontos só dos indicadores válidos para a loja.

    Loja que não oferece um serviço, por exemplo, sai tanto do numerador
    quanto do máximo — não é punida com zero num indicador que não opera.
    """
    codigos = [c for c in ORDEM_INDICADORES
               if c in faixas_por_indicador
               and (indicadores_validos is None or c in indicadores_validos)]
    pts = sum(pontos_por_faixa(faixas_por_indicador[c], valores.get(c)) or 0
              for c in codigos)
    maximo = sum(max(p for _, p in faixas_por_indicador[c]) for c in codigos)
    pct = (pts / maximo) if maximo else None
    return dict(pontos=pts, maximo=maximo, pct=pct,
                medalha=medalha(pct), n=len(codigos))


def medalha(pct):
    """Nome da medalha para o percentual de pontos, ou None."""
    if pct is None:
        return None
    for nome, minimo in MEDALHAS:
        if pct >= minimo - 1e-9:
            return nome
    return None


def atingimento(realizado, meta):
    """Realizado / meta, com proteção contra meta zero ou ausente."""
    if realizado is None or not meta:
        return None
    return realizado / meta


def projecao_fechamento(realizado_ate_corte, meta_ate_corte, meta_mes):
    """Projeta o fechamento mantendo o ritmo: realizado / meta até o corte.

    Devolve (valor_projetado, atingimento_projetado) ou (None, None).
    """
    ritmo = atingimento(realizado_ate_corte, meta_ate_corte)
    if ritmo is None or not meta_mes:
        return None, None
    valor = ritmo * meta_mes
    return valor, atingimento(valor, meta_mes)


def periodo_label(periodo: str) -> str:
    """'2026_11' -> 'Nov/2026'."""
    if not periodo or len(periodo) != 7 or "_" not in periodo:
        return periodo or "—"
    return f"{MESES_PT[int(periodo[5:]) - 1]}/{periodo[:4]}"


def _br(valor, casas=2) -> str:
    return f"{valor:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_brl(valor, casas=2) -> str:
    return "—" if valor is None else "R$ " + _br(float(valor), casas)


def fmt_pct(valor, casas=1) -> str:
    return "—" if valor is None else _br(float(valor) * 100, casas) + "%"


def fmt_int(valor) -> str:
    return "—" if valor is None else _br(float(valor), 0)


def delta_pct(valor, anterior):
    """Variação de indicador percentual, em pontos percentuais."""
    if valor is None or anterior is None:
        return None
    d = (valor - anterior) * 100
    sinal = 0 if abs(d) < 0.05 else (1 if d > 0 else -1)
    return {"txt": ("+" if d >= 0 else "−") + _br(abs(d), 1) + " p.p.", "dir": sinal}
