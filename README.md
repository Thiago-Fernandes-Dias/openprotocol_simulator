# Simulador de Controladoras Open Protocol (`openprotocol_simulator`)

Simulador assíncrono em Python (**Python 3.12+**, gerenciado com **Poetry**) que emula uma ou mais controladoras Atlas Copco executando **Open Protocol 2.8.0** sobre TCP/IP, com suporte a **múltiplas estações e spindles**, modos **independente** e **sincronizado**, MIDs dedicados multi-spindle (`0090–0093` e `0100–0103`) e configuração via **YAML**, **JSON** ou **CLI**.

## Requisitos e Instalação

- Python **3.12** ou superior.
- [Poetry](https://python-poetry.org/) para gerenciamento de dependências (`PyYAML`).

Instalar as dependências na raiz do projeto:

```bash
poetry install
```

Pode ser executado na raiz do repositório via `poetry run python main.py` ou, a partir do diretório pai, via `python -m openprotocol_simulator`.

## Funcionalidades

- **Múltiplas controladoras concorrentes**: cada instância escuta em sua própria porta TCP via `asyncio`, com histórico em memória, contadores de aperto e geradores independentes.
- **Múltiplas estações e spindles por controladora**: uma controladora pode hospedar N estações (`station_id` `1..99`) e M spindles por estação (`spindle_id` `1..99`, `channel_id` `1..99`), mantendo compatibilidade total com configurações legadas de estação/spindle únicos.
- **Modos por estação (`independent` vs `synchronized`)**:
  - `independent`: cada spindle executa seu próprio ciclo de aperto, intervalo e jitter independentemente.
  - `synchronized`: todos os spindles habilitados da estação disparam juntos no mesmo ciclo com `timestamp`, `VIN`, `job_id`, `parameter_set_id` e `sync_tightening_id` compartilhados, emitindo resultados individuais e consolidados (`MID 0091`, `MID 0101`, `MID 1201`/`1202`).
- **Roteamento de comandos pelo cabeçalho (`station_id` / `spindle_id`)**:
  - `00` (ou espaços em branco) atua como *wildcard* (todas as estações / todos os spindles).
  - Valores específicos (`01..99`) direcionam comandos (`0040`, `0042`/`0043`, `0060`/`0063`, `0064`, `0070`/`0073`, `0008`/`0009`, `0090`/`0093`, `0100`/`0103`) apenas para a estação ou spindle alvo; alvos inexistentes retornam `MID 0004` erro `01`.
- **Handshake e controle de sessão**: negociação de revisão (`MID 0001` → `MID 0002` nas revisões 1 a 6, com resposta `MID 0004` erro `97` quando a revisão solicitada exceder `--max-revision`), encerramento gracioso (`MID 0003`) e keep-alive (`MID 9999`).
- **Resultados aleatórios de Torque e Ângulo**: emissão periódica de resultados `OK`/`NOK` coerentes via `MID 0061` (revisões `1`, `2–7` e `999`), `MID 1201`/`1202` e `MID 0101` (revisões `1` a `4`).
- **Subscrição e geração de curvas fictícias (`MID 0900` / `MID 0901`)**: suporte completo a subscrição genérica (`MID 0008`) e cancelamento seletivo ou total (`MID 0009`) para todos os 6 `TraceType` do Open Protocol (`1` a `6`).
- **Consulta histórica e metadados de ferramenta**: `MID 0064` → `MID 0065` (busca por `TighteningId` ou `0000000000` para o último aperto compatível com o filtro do cabeçalho) e `MID 0040` → `MID 0041` (revisões 1 a 5).
- **Auto-stream opcional**: se o cliente concluir `MID 0001`/`0002` e não enviar subscrições dentro de `--auto-stream-delay` (padrão `1.0 s`), o simulador inicia automaticamente o envio de `MID 0061`, `MID 0901` e `MID 0900` (ângulo e torque), além de `MID 0091`/`0101` quando habilitado. Use `--require-subscription` para exigir subscrição explícita.

## MIDs Suportados

| MID | Direção | Descrição |
|---|---|---|
| `0001` / `0002` | Cliente ↔ Controladora | Handshake de início de comunicação (revisões 1 a 6). |
| `0003` | Cliente → Controladora | Encerramento gracioso da sessão TCP. |
| `0004` / `0005` | Controladora → Cliente | Rejeição (`Command Error`) e confirmação (`Command Accepted`) de comandos. |
| `0008` / `0009` | Cliente → Controladora | Subscrição e cancelamento genérico para `0091`, `0101`, `0900`, `0901` e `1201`. |
| `0040` / `0041` | Cliente ↔ Controladora | Upload de dados da ferramenta do spindle alvo (revisões 1 a 5). |
| `0042` / `0043` | Cliente → Controladora | Desabilita/habilita ferramenta por estação/spindle (confirmado com `MID 0005`). |
| `0060` / `0061` / `0062` / `0063` | Bidirecional | Subscrição, resultado de aperto, ACK e cancelamento (`MID 0061` rev. 1, 2–7 e 999). |
| `0064` / `0065` | Cliente ↔ Controladora | Consulta de aperto histórico mantido em memória (respeita filtro de estação/spindle). |
| `0070` / `0071` / `0072` / `0073` | Bidirecional | Subscrição, alarme aleatório, ACK e cancelamento. |
| `0082` | Cliente → Controladora | Ajuste de relógio (Set Time, `yyyy-MM-dd:HH:mm:ss`), confirmado com `MID 0005`. |
| `0090` / `0091` / `0092` / `0093` | Bidirecional | Subscrição, status multi-spindle (`MID 0091` rev. 1), ACK e cancelamento. |
| `0100` / `0101` / `0102` / `0103` | Bidirecional | Subscrição, resultado consolidado multi-spindle (`MID 0101` rev. 1–4), ACK e cancelamento. |
| `0900` / `0901` | Controladora → Cliente | Curvas de traço binárias (`int16` Big-Endian) e parâmetros de plotagem. |
| `1201` / `1202` / `1203` | Bidirecional | Resultado genérico de operação (`PID 2001` torque, `PID 2011` ângulo) e ACK. |
| `9999` | Bidirecional | Keep-Alive de sessão TCP. |

## Como Executar

Executar uma controladora na porta padrão `127.0.0.1:4545`:

```bash
poetry run python main.py
```

Simular 2 controladoras, cada uma com 2 estações e 3 spindles sincronizados:

```bash
poetry run python main.py --count 2 --stations 2 --spindles 3 --station-mode synchronized --send-multi-spindle
```

Carregar arquivo de configuração YAML ou JSON e sobrescrever apenas flags específicas via CLI:

```bash
poetry run python main.py --config examples/controllers.yaml --log-level DEBUG
poetry run python main.py --config examples/controllers.json --host 0.0.0.0 --require-subscription
```

Exibir todas as opções da CLI:

```bash
poetry run python main.py --help
```

## Argumentos da CLI

| Opção | Padrão | Descrição |
|---|---|---|
| `--host` | `127.0.0.1` | Endereço de bind TCP. |
| `--port` | `4545` | Porta base da primeira controladora. |
| `--count` | `1` | Quantidade de controladoras em portas sequenciais. |
| `--ports` | `None` | Lista explícita de portas separadas por vírgula (sobrepõe `--port`/`--count`). |
| `--config` | `None` | Caminho para arquivo YAML (`.yaml`/`.yml`) ou JSON (`.json`) de controladoras. |
| `--stations` | `1` | Quantidade de estações por controladora. |
| `--spindles` | `1` | Quantidade de spindles por estação. |
| `--station-mode` | `independent` | Modo por estação (`independent` ou `synchronized`). |
| `--interval` | `2.0` | Intervalo médio em segundos entre ciclos de aperto. |
| `--jitter` | `0.5` | Variação aleatória máxima (`+/-`) do intervalo em segundos. |
| `--torque-target` | `25.0` | Torque nominal alvo em Nm. |
| `--angle-target` | `120.0` | Ângulo nominal alvo em graus. |
| `--samples` | `100` | Quantidade de amostras por curva `MID 0900` (`10` a `4000`). |
| `--nok-rate` | `0.15` | Probabilidade de resultado `NOK` (`0.0` a `1.0`). |
| `--alarm-rate` | `0.05` | Probabilidade de alarme `MID 0071` por ciclo (`0.0` a `1.0`). |
| `--max-revision` | `6` | Revisão máxima aceita no handshake `MID 0001`/`0002`. |
| `--require-subscription` | `False` | Exige `MID 0060`, `0008`, `0090` ou `0100` antes de transmitir dados. |
| `--auto-stream-delay` | `1.0` | Atraso em segundos após o handshake para iniciar auto-stream. |
| `--no-traces` | `False` | Desabilita `MID 0900`/`0901` e rejeita subscrições de curva com erro `99`. |
| `--send-operation-results` | `False` | Inclui `MID 1201`/`1202` no modo auto-stream. |
| `--send-multi-spindle` | `False` | Inclui `MID 0091` e `MID 0101` no modo auto-stream. |
| `--seed` | `None` | Semente opcional para geração determinística. |
| `--log-level` | `INFO` | Nível de log (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

> **Precedência CLI vs `--config`**: quando `--config` é usado, apenas as flags explicitamente informadas na linha de comando sobrescrevem os valores carregados do arquivo YAML/JSON (preservando os demais parâmetros do arquivo).

## Configuração via YAML / JSON (`--config`)

O arquivo `--config` suporta tanto YAML (`.yaml`/`.yml`) quanto JSON (`.json`), com herança em cascata (`defaults` → `controller` → `station` → `spindle`), definição explícita de `stations`/`spindles` ou atalho `station_count`/`spindles_per_station`. Veja os exemplos completos em [`examples/controllers.yaml`](examples/controllers.yaml) e [`examples/controllers.json`](examples/controllers.json).

```yaml
defaults:
  host: "127.0.0.1"
  max_revision: 6
  result_interval_seconds: 2.0
  send_traces: true

controllers:
  - name: "Line-A-MultiStation"
    port: 4545
    send_multi_spindle_status: true
    send_multi_spindle_results: true
    stations:
      - station_id: 1
        name: "Station-1-Sync"
        cell_id: 1
        mode: "synchronized"
        spindles:
          - spindle_id: 1
            channel_id: 1
            torque_target: 35.0
            angle_target: 140.0
          - spindle_id: 2
            channel_id: 2
            torque_target: 35.0
            angle_target: 140.0
```

### Docker com arquivo de configuração

```bash
docker build -t openprotocol-simulator .
docker run --rm -p 4545:4545 -p 4546:4546 \
  -v "$(pwd)/examples/controllers.yaml:/app/controllers.yaml:ro" \
  openprotocol-simulator \
  python -m openprotocol_simulator --config /app/controllers.yaml --host 0.0.0.0
```

## Testes

Execute a suíte unitária e de integração TCP via Poetry:

```bash
poetry run python -m unittest discover -s tests -v
```
