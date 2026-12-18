"""Diarização da meta: quanto do mês cada dia representa.

Meta do dia = meta do mês x peso do dia (os pesos de um mês somam 1).
Sem diarização, comparar a receita acumulada com uma meta linear
(meta/30 por dia) pune fins de semana fortes e premia dias fracos —
o ritmo do mês fica ilegível.

Nesta versão pública o peso é estimado do histórico sintético por
dia da semana de cada loja, com ajuste simples para feriados
configuráveis. O método é deliberadamente transparente: média da
participação de cada dia da semana no mês, normalizada.
"""
from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date


def pesos_por_dia_semana(historico):
    """Estima o peso relativo de cada dia da semana (0=segunda).

    ``historico``: iterável de (data, receita). Devolve dict
    {dia_semana: peso_medio} normalizado para média 1,0.
    Sem histórico suficiente, devolve pesos iguais.
    """
    soma = defaultdict(float)
    contagem = defaultdict(int)
    total = 0.0
    n = 0
    for dia, receita in historico:
        if receita is None:
            continue
        soma[dia.weekday()] += float(receita)
        contagem[dia.weekday()] += 1
        total += float(receita)
        n += 1
    if not n or total <= 0:
        return {d: 1.0 for d in range(7)}
    media_geral = total / n
    pesos = {}
    for d in range(7):
        if contagem[d]:
            pesos[d] = (soma[d] / contagem[d]) / media_geral
        else:
            pesos[d] = 1.0
    return pesos


def pesos_do_mes(ano: int, mes: int, pesos_semana: dict, feriados=()):
    """Pesos diários do mês somando exatamente 1.

    Feriado configurado recebe o peso médio de um domingo da loja
    (aproximação simples e explícita).
    """
    feriados = set(feriados)
    _, ultimo = calendar.monthrange(ano, mes)
    brutos = {}
    for dia_num in range(1, ultimo + 1):
        dia = date(ano, mes, dia_num)
        if dia in feriados:
            brutos[dia] = pesos_semana.get(6, 1.0)
        else:
            brutos[dia] = pesos_semana.get(dia.weekday(), 1.0)
    total = sum(brutos.values())
    if total <= 0:
        return {d: 1.0 / len(brutos) for d in brutos}
    return {d: v / total for d, v in brutos.items()}


def meta_diaria(meta_mes: float, pesos: dict) -> dict:
    """Meta de cada dia = meta do mês x peso do dia."""
    return {dia: meta_mes * peso for dia, peso in pesos.items()}


def ritmo(realizado_por_dia: dict, meta_por_dia: dict, corte: date):
    """Realizado x meta acumulados até o corte + projeção de fechamento."""
    realizado = sum(v for d, v in realizado_por_dia.items() if d <= corte)
    meta_corte = sum(v for d, v in meta_por_dia.items() if d <= corte)
    meta_mes = sum(meta_por_dia.values())
    ating = (realizado / meta_corte) if meta_corte else None
    projecao = (ating * meta_mes) if ating is not None else None
    return dict(realizado=realizado, meta_ate_corte=meta_corte,
                meta_mes=meta_mes, atingimento_ritmo=ating,
                projecao_fechamento=projecao)
