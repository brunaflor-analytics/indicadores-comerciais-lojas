"""Gera dados 100% sintéticos da demonstração (determinístico, seed fixa).

8 lojas fictícias em 2 regiões fictícias, 14 meses de indicadores,
receita diária com padrão de dia da semana e metas mensais.
Nenhum nome, código ou valor corresponde a uma loja real.
"""
from __future__ import annotations

import calendar
import csv
import random
from datetime import date, timedelta
from pathlib import Path

LOJAS = [
    # codigo, nome, regiao, oferece_servicos, porte (receita mensal base fictícia)
    (1001, "Loja Fictícia Alfa", "NORTE", 1, 420_000),
    (1002, "Loja Fictícia Beta", "NORTE", 1, 310_000),
    (1003, "Loja Fictícia Gama", "NORTE", 0, 260_000),
    (1004, "Loja Fictícia Delta", "NORTE", 1, 190_000),
    (2001, "Loja Fictícia Ômega", "SUL", 1, 460_000),
    (2002, "Loja Fictícia Sigma", "SUL", 1, 285_000),
    (2003, "Loja Fictícia Teta", "SUL", 0, 175_000),
    (2004, "Loja Fictícia Zeta", "SUL", 1, 230_000),
]

# Faixas fictícias de pontuação (mínimo -> pontos), por indicador.
FAIXAS = {
    "RECEITA_META": [(0.80, 5), (0.90, 10), (0.95, 15), (1.00, 20)],
    "BOLETO_MEDIO": [(0.85, 3), (0.95, 6), (1.00, 10)],
    "NPS": [(0.50, 3), (0.65, 6), (0.75, 10)],
    "SERVICOS": [(0.70, 3), (0.85, 6), (1.00, 10)],
    "ID_CLIENTE": [(0.60, 3), (0.75, 6), (0.85, 10)],
    "RESGATE": [(0.20, 3), (0.35, 6), (0.50, 10)],
    "SHARE_CATEGORIAS": [(0.25, 3), (0.35, 6), (0.45, 10)],
}

PERIODOS = [(2025, m) for m in range(1, 13)] + [(2026, 1), (2026, 2)]
PESO_SEMANA = {0: 0.82, 1: 0.86, 2: 0.92, 3: 1.00, 4: 1.18, 5: 1.42, 6: 0.74}


def _escrever(pasta: Path, nome: str, campos, linhas):
    with open(pasta / nome, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=campos)
        w.writeheader()
        w.writerows(linhas)


def gerar(pasta) -> Path:
    pasta = Path(pasta)
    pasta.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20260214)

    _escrever(pasta, "lojas.csv",
              ["codigo", "nome", "regiao", "ativo", "oferece_servicos"],
              [dict(codigo=c, nome=n, regiao=r, ativo=1, oferece_servicos=s)
               for c, n, r, s, _ in LOJAS])

    periodos = []
    for ano, mes in PERIODOS:
        ultimo = calendar.monthrange(ano, mes)[1]
        periodos.append(dict(codigo=f"{ano}_{mes:02d}", ano=ano, mes=mes,
                             inicio=date(ano, mes, 1).isoformat(),
                             fim=date(ano, mes, ultimo).isoformat()))
    _escrever(pasta, "periodos.csv", ["codigo", "ano", "mes", "inicio", "fim"],
              periodos)

    _escrever(pasta, "faixas.csv", ["indicador", "minimo", "pontos"],
              [dict(indicador=ind, minimo=mn, pontos=pts)
               for ind, faixas in FAIXAS.items() for mn, pts in faixas])

    # Desempenho-base fictício por loja (algumas fortes, outras fracas).
    forca = {c: rng.uniform(0.86, 1.06) for c, *_ in LOJAS}
    valores, metas, receita_dia = [], [], []
    for ano, mes in PERIODOS:
        periodo = f"{ano}_{mes:02d}"
        ultimo = calendar.monthrange(ano, mes)[1]
        sazonal = 1.0 + 0.10 * ((mes in (5, 12)) - (mes in (2, 8)))
        for codigo, _nome, _regiao, servicos, porte in LOJAS:
            meta = porte * sazonal
            ating = max(0.62, min(1.18, forca[codigo] * rng.uniform(0.92, 1.08)))
            receita = meta * ating
            metas.append(dict(periodo=periodo, loja=codigo, meta=round(meta, 2)))
            def add(fonte, metrica, valor):
                valores.append(dict(periodo=periodo, loja=codigo, fonte=fonte,
                                    metrica=metrica, valor=round(valor, 4)))
            add("receita", "RECEITA", receita)
            add("receita", "META_RECEITA", meta)
            boleto = rng.uniform(82, 118) * (0.95 + 0.1 * forca[codigo])
            add("receita", "BOLETO_MEDIO", boleto)
            add("receita", "META_BOLETO", 100.0)
            respostas = rng.randint(60, 220)
            add("nps", "RESPOSTAS", respostas)
            add("nps", "PROMOTORES_LIQUIDOS",
                respostas * rng.uniform(0.42, 0.82))
            if servicos:
                meta_serv = rng.randint(180, 420)
                add("servicos", "META_SERVICOS", meta_serv)
                add("servicos", "SERVICOS_COMPLETOS",
                    meta_serv * rng.uniform(0.62, 1.12))
            atend = rng.randint(900, 2600)
            add("id_cliente", "ATENDIMENTOS", atend)
            add("id_cliente", "IDENTIFICADOS", atend * rng.uniform(0.55, 0.90))
            elegiveis = rng.randint(300, 900)
            add("resgate", "ELEGIVEIS", elegiveis)
            add("resgate", "RESGATES", elegiveis * rng.uniform(0.16, 0.55))
            total_cat = receita * rng.uniform(0.9, 1.0)
            add("share", "RECEITA_TOTAL_CATEGORIAS", total_cat)
            add("share", "RECEITA_CATEGORIAS_FOCO",
                total_cat * rng.uniform(0.22, 0.50))
            # Receita diária coerente com a mensal e com o dia da semana.
            pesos = {d: PESO_SEMANA[date(ano, mes, d).weekday()]
                     * rng.uniform(0.9, 1.1) for d in range(1, ultimo + 1)}
            soma = sum(pesos.values())
            for d in range(1, ultimo + 1):
                receita_dia.append(dict(
                    dia=date(ano, mes, d).isoformat(), loja=codigo,
                    receita=round(receita * pesos[d] / soma, 2)))

    # Um arquivo por fonte, como nas cargas reais (substitui o período).
    for fonte in sorted({v["fonte"] for v in valores}):
        _escrever(pasta, f"valores_{fonte}.csv",
                  ["periodo", "loja", "metrica", "valor"],
                  [{k: v[k] for k in ("periodo", "loja", "metrica", "valor")}
                   for v in valores if v["fonte"] == fonte])
    _escrever(pasta, "metas.csv", ["periodo", "loja", "meta"], metas)
    _escrever(pasta, "receita_dia.csv", ["dia", "loja", "receita"], receita_dia)
    return pasta


if __name__ == "__main__":
    destino = Path(__file__).resolve().parent / "dados_sinteticos"
    gerar(destino)
    print(f"Dados sintéticos gerados em {destino} (fictícios).")
