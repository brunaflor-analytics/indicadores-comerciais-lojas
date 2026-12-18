# Indicadores Comerciais por Loja — painel, ETL e meta diarizada

Construí este sistema para acompanhar, loja a loja e no ritmo do mês,
os indicadores comerciais de uma rede de varejo: receita contra a meta,
boleto médio, NPS, serviços, identificação de clientes, resgate de
fidelidade e participação das categorias foco. Cada indicador vale
pontos por faixas de atingimento, e cada loja enxerga apenas o que o
seu perfil permite — a loja vê a si mesma, a regional vê a sua região,
a diretoria vê a rede.

> **Privacidade:** este repositório não contém nenhum dado real de
> empresa, loja, pessoa ou venda. A demonstração roda com dados 100%
> sintéticos (8 lojas fictícias, 14 meses). Os extratores dos sistemas
> de origem e as regras internas de pontuação não fazem parte desta
> versão pública; aqui a entrada é um CSV genérico e as faixas são
> fictícias e configuráveis.

## O problema

Os indicadores chegavam espalhados em relatórios diferentes, em
periodicidades diferentes, e a leitura do mês dependia de planilhas
montadas à mão. Três dores concretas:

1. **Média de percentuais mente.** Atingimento da rede calculado como
   média dos percentuais das lojas distorce o resultado quando as
   lojas têm tamanhos diferentes. O correto é somar numeradores e
   denominadores e só então dividir.
2. **Meta linear distorce o ritmo.** Comparar a receita acumulada no
   dia 10 com 10/30 da meta pune quem vende forte no fim de semana e
   premia dias fracos. Sem diarizar a meta pelo peso real de cada
   dia, "estamos atrás" e "estamos adiantados" viram ruído.
3. **Dado faltando parece dado ruim.** Um dia sem carga aparecia como
   receita zero e puxava o atingimento para baixo, sem nenhum sinal
   de que o problema era a carga, não a loja.

## A solução

**ETL para SQLite** (`carga.py`) — tabela longa central: cada métrica
de cada loja/período é uma linha, então métrica nova entra sem
migração de schema. A carga é idempotente e "substitui o período":
recarregar o mês atual apaga e regrava só aquele período, meses
fechados ficam intactos, e arquivo com o mesmo hash da última carga é
pulado. Cada carga grava log com fonte, período, linhas e status —
é isso que alimenta o painel de saúde das cargas. NPS entra sem
nenhum dado pessoal: só nota, data, canal e loja.

**Views de indicadores** — cada indicador é definido como
numerador/denominador sobre a tabela longa. A agregação da rede soma
numeradores e denominadores antes de dividir, nunca tira média de
percentuais.

**Pontuação por faixas** (`regras.py`) — cada indicador rende pontos
conforme a faixa de atingimento, com medalhas pelo percentual dos
pontos possíveis. Loja que não oferece um serviço sai desse indicador
tanto no numerador quanto no máximo: ela não é punida com zero num
indicador que não opera. Sem dado é diferente de zero, e o código
trata os dois casos separadamente.

**Meta diarizada** (`diarizacao.py`) — estimo o peso de cada dia do
mês a partir do histórico da própria loja (dia da semana, com ajuste
para feriados configuráveis), normalizado para somar 100% do mês.
Meta do dia = meta do mês × peso do dia. Com isso, o ritmo compara
realizado acumulado com a meta que *já deveria* ter sido feita até o
corte, e a projeção de fechamento mantém esse ritmo até o fim do mês.

**Aplicação web com escopo** (`app.py`, Flask) — resumo do mês e do
dia, ranking de lojas, detalhe por loja com ritmo, histórico por
indicador, projeção simples e painel administrativo (saúde das cargas
e gestão de usuários). O banco de indicadores é aberto em modo
somente-leitura; usuários ficam num banco separado.

## Segurança

Como é uma aplicação com login e dados por loja, tratei a segurança
como parte do produto, não como acabamento:

- Senhas com PBKDF2-HMAC-SHA256, sal aleatório e formato versionado;
  verificação em tempo constante e custo igual para usuário
  inexistente, para não vazar quem tem conta.
- Rate limit de login por IP e por usuário; cabeçalho de IP de
  proxy/CDN só é aceito com `TRUST_PROXY=1` explícito.
- CSRF em todo POST, logout só via POST, cookie HttpOnly +
  SameSite=Lax + Secure por padrão, cabeçalhos de segurança e CSP.
- Sessão revalidada no banco a cada requisição: trocar a senha,
  mudar o perfil ou excluir o usuário derruba as outras sessões.
- Escopo aplicado na consulta (placeholders parametrizados), não só
  escondendo links: loja que força a URL de outra loja recebe 403.
- SQL sempre parametrizado; segredos só por variável de ambiente,
  sem valor padrão para a chave de sessão.
- Troca de senha exigida no primeiro acesso de usuário criado pelo
  administrador; reset administrativo também força a troca.

## Arquitetura

```
src/comercial/
├── app.py          # Flask: rotas, escopo, CSRF, rate limit, cabeçalhos
├── auth.py         # PBKDF2, perfis e escopos (ALL / REG:<regiao> / LOJA:<codigo>)
├── carga.py        # ETL CSV -> SQLite, schema, views, log de cargas
├── diarizacao.py   # peso do dia, meta diária, ritmo e projeção
└── regras.py       # faixas de pontos, medalhas, formatação pt-BR
templates/          # páginas (sem logo, sem CDN: roda offline)
static/             # CSS próprio
simulacao/          # dados sintéticos + demonstração de ponta a ponta
tests/              # regras, carga, diarização, auth e escopo de rotas
exemplos_saida/     # resumo gerado pela simulação (fictício)
```

Decisões que valem registro:

- **SQLite nos dois bancos** (indicadores e usuários, separados):
  zero custo de licença, backup é copiar um arquivo, e a carga 2x/dia
  de uma rede desse porte não pede um servidor de banco. O app abre o
  banco de indicadores em `mode=ro` — ele nunca grava ali.
- **Sem framework de front-end nem CDN**: as páginas são renderizadas
  no servidor e o CSS é próprio. A demonstração roda offline e não
  vaza requisição para terceiros.
- **Rate limit em memória**: simples e suficiente para um processo;
  com vários processos, o armazenamento precisa ser compartilhado —
  está documentado no código, não escondido.

## Como rodar a demonstração

```bash
pip install -r requirements.txt
python simulacao/executar_simulacao.py
python -m unittest discover -s tests -v
```

A simulação gera os dados fictícios, carrega no SQLite (a recarga do
mesmo arquivo é pulada pelo hash), cria um usuário fictício de cada
perfil e confere login, páginas e escopo de ponta a ponta, gravando o
resumo em `exemplos_saida/resumo_simulacao.json`.

Para navegar na demonstração local:

```bash
SECRET_KEY=segredo-ficticio-so-local COOKIE_SECURE=0 \
DB_INDICADORES_PATH=simulacao/demo_indicadores.db \
DB_AUTH_PATH=simulacao/demo_auth.db \
PYTHONPATH=src python -m comercial.app
```

Usuários fictícios da demonstração (só locais, nunca reutilize):
`admin_demo` / `demo-admin-2026`, `diretoria_demo` /
`demo-diretoria-2026`, `regional_demo` / `demo-regional-2026` (região
NORTE fictícia) e `loja_demo` / `demo-loja-2026` (uma única loja
fictícia). Vale entrar como loja e tentar abrir outra loja pela URL:
o escopo barra.

## Limitações

- A entrada pública é CSV genérico; os extratores dos sistemas de
  origem (automações de download e parsers dos relatórios reais) não
  estão neste repositório, por conterem endereços, seletores e
  estruturas internas.
- A diarização pública usa o peso por dia da semana da loja; o modelo
  completo também considera janelas de datas comemorativas e
  regularização estatística, que ficaram fora desta versão.
- A projeção da página de projeção é média recente convertida em
  pontos — referência de ritmo, não previsão estatística.
- Rate limit e sessões pressupõem um processo; escalar para vários
  processos pede armazenamento compartilhado.
- Não há recuperação de senha por e-mail: reset é administrativo, com
  troca forçada no próximo acesso.

## Autoria

Bruna Flor — [LinkedIn](https://www.linkedin.com/in/bruna-flor) ·
[GitHub](https://github.com/brunaflor-analytics)

Licença MIT (ver `LICENSE`).
