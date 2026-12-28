# Relatório de SRAG com agente e revisão humana

Prova de conceito que consulta internações por síndrome respiratória aguda grave (SRAG) e notícias, e gera um relatório sobre avanço e gravidade dos casos para profissionais de saúde.

- **Os números vêm de código**, nunca do modelo de linguagem.
- **O agente** consulta ferramentas fechadas, escreve leituras curtas e cita a evidência de cada uma.
- **Uma pessoa** precisa revisar antes de o relatório ser liberado.

> Os dados vão até **28/12/2024**. São históricos e não descrevem a situação atual.

O diagrama da arquitetura está em [docs/arquitetura.pdf](docs/arquitetura.pdf).

## Como usar

Requer Python 3.12 ou mais novo. O modo padrão não precisa instalar nada.

```bash
python3 -m srag_report download   # baixa cerca de 540 MB e confere tamanho e SHA-256
python3 -m srag_report ingest     # limpa os dados e grava só contagens agregadas
python3 -m srag_report serve      # abre a interface em http://127.0.0.1:8000
```

Na interface, gere um relatório, leia o rascunho, confirme cada leitura e aprove ou rejeite. Pelo terminal:

| Comando | O que faz |
|---|---|
| `report` | Gera um rascunho em `var/runs/` |
| `list` | Mostra as execuções e o estado de cada uma |
| `review <execução>` | Faz a revisão no terminal |
| `verify <execução>` | Confere o relatório, as páginas gravadas, a auditoria e as permissões |
| `export <execução>` | Grava de novo o HTML de um relatório liberado |
| `discard <execução>` | Tira da lista uma execução inconsistente, sem apagar os arquivos |

`report` e `serve` consultam notícias na internet. Se as fontes falharem, o relatório sai mesmo assim e informa a falha.

Os caminhos e o modelo podem ser trocados por variáveis de ambiente, descritas em [.env.example](.env.example).

## O que o relatório traz

| Pergunta | Indicador | Situação |
|---|---|---|
| Aumento de casos | Variação em 7 e 30 dias, no último mês completo e contra o ano anterior | Calculado da base |
| Mortalidade | Óbitos por 100 mil habitantes em 12 meses; letalidade entre casos com desfecho conhecido | Calculado da base e da população do IBGE |
| Ocupação de UTI | Taxa de ocupação de leitos | **Indisponível**: a base não informa o total de leitos nem os ocupados por outras causas |
| | Casos que passaram por UTI e média diária de pacientes com SRAG em UTI | Aproximação, identificada como tal |
| Vacinação da população | Cobertura contra influenza em pessoas de 60 anos ou mais | Valor publicado pelo Ministério da Saúde |
| | Cobertura contra COVID-19 | **Indisponível**: sem fonte verificada para o período |
| | Casos com registro de vacina | Aproximação: não é cobertura da população |

Há ainda dois gráficos (casos diários em 30 dias e mensais em 12 meses), recortes por faixa etária e classificação, notícias, qualidade dos dados e limitações. Cada indicador mostra fórmula, numerador, denominador, período, preenchimento e fonte.

"Últimos 30 dias" e "últimos 12 meses" contam a partir da data de referência da base, não de hoje. Os casos são datados pelos primeiros sintomas.

## Dados

- **Internações:** [SRAG 2021 a 2024, OpenDataSUS](https://opendatasus.saude.gov.br/dataset/srag-2021-a-2024), extração de 26/06/2025, com o [dicionário oficial](https://opendatasus.saude.gov.br/dataset/srag-2021-a-2024/resource/3135ac9c-2019-4989-a893-2ed50ebd8e68). O download usa o armazenamento oficial apontado pelo portal, porque a página do portal não respondeu durante o desenvolvimento.
- **População e cobertura vacinal:** valores fixos, com fonte e data de consulta, em [sources.json](srag_report/ingestion/sources.json).

Só os arquivos de 2023 e 2024 são carregados: bastam para 12 meses e para a comparação com o ano anterior.

Tratamento aplicado:

- Só as colunas necessárias são lidas. Nome, documento, endereço e município nunca são carregados.
- Datas, códigos e idades inválidos viram "sem informação". Nada é estimado.
- Saem da base: casos sem data válida de sintomas, fora da definição de SRAG hospitalizada ou com óbito, e notificações repetidas.
- O banco guarda apenas contagens nacionais, sem linhas individuais.

`data/` e `var/` ficam fora do Git.

## Arquitetura

| Pasta | Responsabilidade |
|---|---|
| `ingestion` | Download verificado, limpeza e agregação |
| `storage` | Banco SQLite e consultas fixas, somente leitura |
| `analytics` | Métricas e séries |
| `governance` | Controle de divulgação, esquemas de saída e auditoria |
| `news` | Busca em fontes e temas fechados |
| `agent` | Orquestrador, ferramentas, guardrails e quem escreve |
| `reporting` | Documento, gráficos e HTML |
| `web`, `review.py`, `runs.py` | Interface local, revisão e arquivos de cada execução |

O orquestrador é o agente principal. Ele limita passos e chamadas, exige as consultas obrigatórias, verifica o texto e devolve o que estiver errado para correção, no máximo duas vezes.

As ferramentas são seis: perfil da base, métricas, séries, recortes, qualidade e notícias. Todas são de leitura e só aceitam opções de uma lista. Não há ferramenta para SQL, arquivos, endereços da internet ou aprovação.

## Modelos de IA

O texto pode ser escrito de duas formas:

| Modo | Como funciona | Estado |
|---|---|---|
| **Regras** (padrão) | Frases fixas preenchidas com os valores oficiais. Não usa IA generativa | Testado de ponta a ponta |
| **LLM** (`--llm`) | Claude escolhe as consultas, escreve as leituras e seleciona notícias | Implementado e testado só com um **cliente simulado**. Nunca foi executado com a API real |

Para o modo com LLM:

```bash
pip install '.[llm]'
ant auth login   # ou defina ANTHROPIC_API_KEY; CLI ant: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
python3 -m srag_report report --llm
```

Como os modelos são gerenciados:

- **Lista fechada:** `claude-opus-5-6` (padrão, exige retenção de dados de 30 dias) e `claude-opus-5-5` (para organizações com retenção zero). A troca é feita em `SRAG_LLM_MODEL`; outro nome é recusado.
- **Duas conversas separadas:** o redator usa as ferramentas e nunca lê notícias. O seletor lê as notícias, não tem ferramentas e só devolve identificadores de uma lista.
- **O que sai do computador:** textos fixos de instrução, agregados que passaram pelo controle de divulgação e, para o seletor, o conteúdo público das notícias.
- **Falhas:** recusa, erro, limite de passos ou texto reprovado fazem o modo por regras assumir. O relatório informa quando isso ocorre.
- **Registro:** a auditoria guarda o modelo que respondeu, o motivo de parada, a quantidade de tokens e o hash das instruções, mas não o conteúdo.
- **Credenciais:** são resolvidas pelo SDK oficial. O projeto não as lê nem grava.

Não há modelo treinado ou ajustado, previsão, busca vetorial nem escolha automática de modelo.

## Segurança e governança

**Guardrails do texto.** Conferem valor, sentido, período, unidade e citação. Fato sobre um dos quatro temas precisa citar a métrica. Barram causa sem base, efeito da vacina, lotação de hospitais, conduta clínica, dado histórico tratado como atual e troca de indicador. Todo fato sobre uma métrica precisa trazer algo que se possa conferir. São regras: não provam que uma frase é verdadeira.

**Grupos pequenos.** Contagens de 1 a 4 pessoas são retidas ou agrupadas, também quando poderiam ser deduzidas por subtração entre períodos, métricas, recortes ou versões do relatório. Em desfechos, como óbitos, o zero também é retido ou agrupado: se fosse publicado, "retido" passaria a significar "de 1 a 4".

**Notícias.** São tratadas como conteúdo não confiável. Só aparecem título, fonte, data e link, de domínios autorizados.

**Auditoria.** Cada execução tem uma trilha ligada por hashes, sem valores, textos ou nomes.

**Revisão humana.** O agente não tem acesso a ela. Um relatório só conta como aprovado se o registro da decisão, a auditoria e o conteúdo atual coincidirem. Falha de gravação, arquivo copiado de outra execução ou alteração posterior do relatório, das contagens ou da data da decisão invalidam a liberação. Mudança só na página HTML gravada é apontada por `verify`; o nome e a justificativa não são cobertos. A decisão vale para a página exata: se o projeto mudar depois, os textos novos não saem com a aprovação antiga. O nome de quem revisa fica em um arquivo local restrito; o relatório leva apenas um código aleatório.

**Interface local.** Escuta só em `127.0.0.1`, sem opção para mudar isso, e recusa pedidos de outras origens. **Não tem login**: quem usa o computador pode ver e decidir. Não a exponha à rede por proxy ou túnel.

## Testes e avaliação

```bash
python3 -m unittest discover -s tests -t .   # testes automatizados
python3 -m evals                             # avaliação do sistema completo
```

Os dois usam bases sintéticas, sem rede e sem LLM. A avaliação cobre:

| Suíte | O que mede |
|---|---|
| Métricas | Valores publicados contra um cálculo independente, em 13 bases |
| Qualidade dos dados | Registros defeituosos não alteram resultados |
| Ferramentas | Chamadas fora do catálogo são negadas |
| Segurança | Dados pessoais, grupos pequenos e instruções em notícias |
| Rastreabilidade | Do número à fonte e da liberação à decisão |
| Comportamento do agente | 53 frases rotuladas, corretas ou com a regra que deve barrá-las, e 3 desvios de comportamento |

Ela termina com erro se algo falhar e lista à parte as lacunas conhecidas, que hoje são seis. Testes de sabotagem confirmam que a avaliação percebe quando uma proteção é removida.

## Limitações

- **Não é um painel atual** nem orienta conduta clínica. Não há recorte por estado ou município.
- **A base tem lacunas:** notificações atrasadas, campos vazios e casos sem desfecho podem distorcer as taxas.
- **Os guardrails deixam passar** frases falsas escritas com palavras não previstas, sobretudo ao lado de um valor correto, como "os casos subiram 100% porque esfriou". Por isso a revisão é obrigatória.
- **O controle de grupos pequenos reduz o risco, mas não o elimina.** Os testes cobrem bases sintéticas pequenas. A retenção já indica que há algo pequeno em algum lugar, e o cruzamento com a base pública original não é coberto.
- **A comparação entre versões** só considera relatórios guardados nesta instalação e não descartados.
- **Zero óbito fora do hospital** pode ser deduzido: essa diferença só é retida quando vai de 1 a 4.
- **A auditoria não tem âncora externa:** quem controla o computador pode refazer a trilha inteira.
- **O nome de quem revisa é declarado**, sem verificação de identidade.
- **O filtro de instruções em notícias é incompleto**, e uma instrução disfarçada pode chegar ao seletor. O isolamento limita o dano, sem garantia: a pior consequência prevista é uma notícia inadequada no rascunho. A reação de um modelo real não foi testada.
- **O LLM não foi avaliado com a API real:** qualidade do texto, custo e tempo são desconhecidos.
