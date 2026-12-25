# Meridian Search

![Relatório do Meridian Search](docs/screenshots/06-report-top.png)

[English](README.md) · **Português (BR)**

Aplicativo web local de pesquisa profunda multiagente. Você digita um tema e
recebe um relatório em HTML autocontido, com cada citação `[S1]` conferida por
código contra o registro de fontes. A execução também exporta para PDF, DOCX,
Markdown e HTML.

Funciona somente em modo live. Toda pesquisa usa um LLM real (qualquer API
compatível com OpenAI, como o OpenRouter) e busca real (DuckDuckGo por padrão,
com Tavily ou uma instância própria de SearXNG como opções). O app não tem modo
offline nem dados simulados. Testes unitários usam pequenos dublês locais, e a
suíte ponta a ponta roda contra os provedores reais e é pulada quando faltam
credenciais.

## Como funciona

```mermaid
flowchart LR
    T[Tema] --> SCO[Escopo<br/>até 2 perguntas]
    SCO --> INT[3 perspectivas +<br/>entrevistas simuladas]
    INT --> PLN[Plano hierárquico +<br/>critérios de sucesso]
    PLN --> RND[Rodada de pesquisa<br/>buscar, ler, extrair]
    RND --> RVW{Revisor:<br/>critérios atendidos?}
    RVW -- não, há rodadas --> RND
    RVW -- sim ou limite --> WRT[Redação seção a seção<br/>com citações]
    WRT --> PLH[Polimento]
    PLH --> VER[Verificação por código<br/>citações e imagens]
    VER --> EXP[Exportação<br/>HTML, MD, DOCX, PDF]
```

- O escopo transforma o tema em briefing e faz no máximo duas perguntas de
  esclarecimento, que podem ser puladas.
- As perspectivas e entrevistas produzem três perspectivas, cada uma com uma
  entrevista simulada entre escritor e especialista, fundamentada em buscas
  reais.
- O plano é um esboço hierárquico com critérios de sucesso explícitos.
- As rodadas de pesquisa buscam, leem e extraem evidências. Um revisor decide,
  de forma determinística, se os critérios foram atendidos, até `MAX_ROUNDS`.
- A redação é feita seção a seção, citando as fontes como `[Sx]`.
- A verificação e a exportação são código puro, sem LLM. Citações inválidas são
  removidas, as referências são reconstruídas só com URLs que a busca realmente
  devolveu, e cada formato de exportação é tentado de forma independente, então
  uma falha nunca derruba a execução.

O modelo nunca decide se uma citação é válida. Quem decide é o código.

## Funcionalidades

- Relatório autocontido com folha de estilos baseada em tokens de design,
  citações como links, índice, barra de estatísticas e três estilos: `blog`,
  `technical` e `executive`.
- Exportações para `report.html`, `report.md`, `report.docx` e `report.pdf`. O
  PDF usa WeasyPrint; sem as bibliotecas do sistema, a execução degrada para
  instruções de impressão em vez de falhar.
- App Flask local com formulário, progresso por etapas ao vivo via SSE (com
  fallback de polling), cancelamento cooperativo, histórico com busca, zip e
  exclusão, ajustes editáveis e agendamentos recorrentes.
- Controle de custo com limites diário e por execução, modo `eco` sequencial,
  backoff para 429/5xx e resultado parcial com aviso quando a execução é
  interrompida.
- Segurança com CSRF por sessão, `APP_TOKEN` opcional para escritas e API,
  cabeçalhos de segurança, CSP própria para o relatório, confinamento de
  caminhos e limites de entrada e de taxa na criação de execuções.
- Uso headless por CLI e por uma API JSON (`/api/v1`) que compartilham o mesmo
  pipeline da interface.

## Stack

Python 3.12+ (venv local em 3.14.4) · Flask · Waitress · Pydantic /
pydantic-settings · SQLite · SDK compatível com OpenAI · Tavily · APScheduler ·
Markdown + nh3 (sanitização) · WeasyPrint · python-docx · pytest
(+ pytest-socket, pytest-cov)

Sem framework de agentes. A orquestração é escrita à mão em `app/pipeline.py` e
`app/agents/`.

## Início rápido

```bash
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env            # preencha LLM_API_KEY e as chaves dos provedores
python wsgi.py
```

Abra <http://127.0.0.1:5000>.

O `.env` guarda apenas segredos: chaves de API, `SECRET_KEY` e o `APP_TOKEN`
opcional. Todo o resto é configurado no navegador, em `/settings`, que grava o
`meridian.json`:

- Modelos por estágio: um modelo mais forte para pesquisa e outro mais
  econômico para escrita, com overrides por estágio e endpoints alternativos.
- Provedor de busca: DuckDuckGo (padrão, sem chave), SearXNG ou Tavily.
- Limites do pipeline, orçamento, idioma e integrações.

Os segredos ficam como nomes de variáveis de ambiente; os valores vêm do
ambiente da máquina ou do `.env`. Veja a
[referência de configuração](docs/meridian-json.md). Se algo faltar, o selo do
topo mostra **CONFIGURAÇÃO PENDENTE** e a execução é recusada com uma mensagem
dizendo exatamente o que falta.

Se `APP_TOKEN` estiver definido, autentique o navegador uma vez com
`?token=<valor>` ou com o botão **Autenticar este navegador** em `/settings`. A
sessão passa a lembrar o token.

Toda pesquisa gasta cota real de API. O que protege você é editável em
`/settings`: o limite diário de chamadas LLM (padrão 45), os limites por
execução e o perfil `live-test` (modo eco, 2 perspectivas, 1 rodada, 3 seções,
40 chamadas) para uma primeira execução barata. Execuções agendadas também são
live.

Para depuração local, `tools/start_local.ps1` inicia o app e o receptor de
webhook juntos e grava logs separados em `logs/app/` e `logs/webhook/`. Veja
[docs/setup.md](docs/setup.md).

### CLI

```bash
python -m app.cli "energia solar residencial no Brasil" --style blog --mode parallel
```

Usa a mesma configuração (`meridian.json` e `.env`). Configuração incompleta
sai com código 2.

### Testes

```bash
python -m pytest
```

Testes unitários rodam sem chaves. Os testes ponta a ponta são marcados como
`live` e só rodam com a configuração live completa; sem isso o pytest os pula
com o mesmo motivo que o app usaria para recusar uma pesquisa. Testes live
gastam cota real da API.

## Estrutura

```
app/        App Flask: views, templates, agentes, pipeline, jobs, models
core/       Camada pura: interfaces de provedor, checagem de config, trace, reparo de JSON
services/   Busca, leitura de páginas, orçamento, cache, relatório, exportações, citações
tests/      Suíte de testes (dublês unitários e ponta a ponta live)
docs/       Arquitetura, API, segurança, configuração, instalação
tools/      Receptor local de webhook e scripts de iniciar/parar
logs/       Logs locais do app e do webhook (ignorados pelo git)
```

## Decisões de projeto

- `core/` é um pacote raiz sem imports de Flask, `openai` ou `tavily`, então
  testes, controllers e o job runner usam sem ciclos.
- `PipelineRunner` depende das abstrações `LLMProvider` e `SearchProvider` e
  monta os clientes live por padrão. Os testes injetam os seus pelos parâmetros
  do construtor.
- Configuração ausente ou malformada falha fechado: nada entra na fila e não
  existe fallback silencioso para dados falsos.
- Um job por vez, em um único processo, por decisão de projeto.

## Documentação

Índice em [docs/README.md](docs/README.md) (documentação em inglês). Principais:
[Arquitetura](docs/architecture.md) ·
[Como funciona o pipeline](docs/how-it-works.md) ·
[Integração LLM](docs/llm-integration.md) ·
[Controle de custo](docs/cost-control.md) · [Design do relatório](docs/report-design.md) ·
[API](docs/api.md) · [Segurança](docs/security.md) · [Instalação](docs/setup.md) ·
[Configuração](docs/meridian-json.md) · [SearXNG](docs/searxng.md) ·
[Teste live](docs/live-test.md) ·
[Inspirações e créditos](docs/inspirations.md)

## Capturas de tela

![Início](docs/screenshots/01-home.png)
![Configurações](docs/screenshots/02-settings.png)
![Relatório: topo](docs/screenshots/06-report-top.png)
![Relatório: estatísticas](docs/screenshots/07-report-stats.png)
![Relatório: tabela](docs/screenshots/08-report-table.png)
![Relatório: gráfico](docs/screenshots/09-report-chart.png)
![Relatório: referências](docs/screenshots/10-report-refs.png)

## Inspirações

As inspirações conceituais (STORM e gpt-researcher) são creditadas em
[docs/inspirations.md](docs/inspirations.md). Nenhum código de terceiros foi
copiado.

## Aviso sobre uso de IA 

Agentes de IA foram usados na documentação e nos comentários do código 
