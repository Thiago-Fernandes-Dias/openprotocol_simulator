# Simulador de Controladoras Open Protocol (`openprotocol_simulator`)

Simulador assíncrono em Python puro (**Python 3.12+**, apenas biblioteca padrão) que emula uma ou mais controladoras Atlas Copco executando **Open Protocol 2.8.0** sobre TCP/IP. Projetado para testes locais, validação de subscrições e integração ponta a ponta com o **OpenProtocolConverter**.

## Requisitos

- Python **3.12** ou superior (sem dependências externas).
- Pode ser executado tanto a partir da raiz (`OpenProtocolConverter/`) via `python -m openprotocol_simulator` quanto diretamente dentro da pasta `openprotocol_simulator/` via `python main.py`.

## Funcionalidades

- **Múltiplas controladoras concorrentes**: cada instância escuta em sua própria porta TCP via `asyncio`, com gerador aleatório, contadores de lote e histórico em memória independentes.
- **Handshake e controle de sessão**: negociação de revisão (`MID 0001` → `MID 0002` nas revisões 1 a 6, com resposta `MID 0004` erro `97` quando a revisão solicitada exceder `--max-revision`), encerramento gracioso (`MID 0003`) e keep-alive (`MID 9999`).
- **Resultados aleatórios de Torque e Ângulo**: emissão periódica (com jitter configurável) de resultados `OK`/`NOK` coerentes, limites mínimo/máximo/target, lote e medições via `MID 0061` (revisões `1`, `2–7` e `999`) e `MID 1201`/`1202`.
- **Subscrição e geração de curvas fictícias (`MID 0900` / `MID 0901`)**: suporte completo a subscrição genérica (`MID 0008`) e cancelamento seletivo ou total (`MID 0009`) para todos os 6 `TraceType` do Open Protocol (`1` a `6`).
- **Consulta histórica e metadados de ferramenta**: `MID 0064` → `MID 0065` (busca por `TighteningId` ou `0000000000` para o último aperto) e `MID 0040` → `MID 0041` (revisões 1 a 5).
- **Auto-stream opcional**: se o cliente concluir `MID 0001`/`0002` e não enviar subscrições dentro de `--auto-stream-delay` (padrão `1.0 s`), o simulador inicia automaticamente o envio de `MID 0061`, `MID 0901` e `MID 0900` (ângulo e torque). Use `--require-subscription` para exigir subscrição explícita.

## MIDs Suportados

| MID | Direção | Descrição |
|---|---|---|
| `0001` / `0002` | Cliente ↔ Controladora | Handshake de início de comunicação (revisões 1 a 6). |
| `0003` | Cliente → Controladora | Encerramento gracioso da sessão TCP. |
| `0004` / `0005` | Controladora → Cliente | Rejeição (`Command Error`) e confirmação (`Command Accepted`) de comandos. |
| `0008` / `0009` | Cliente → Controladora | Subscrição e cancelamento genérico para `0900`, `0901` e `1201`. |
| `0040` / `0041` | Cliente ↔ Controladora | Upload de dados da ferramenta (revisões 1 a 5). |
| `0042` / `0043` | Cliente → Controladora | Desabilita/habilita a ferramenta (cabeçalho vazio, confirmado com `MID 0005`). |
| `0060` / `0061` / `0062` / `0063` | Bidirecional | Subscrição, resultado de aperto, ACK e cancelamento (`MID 0061` rev. 1, 2–7 e 999). |
| `0064` / `0065` | Cliente ↔ Controladora | Consulta de aperto histórico mantido em memória. |
| `0070` / `0071` / `0072` / `0073` | Bidirecional | Subscrição, alarme aleatório, ACK e cancelamento. |
| `0082` | Cliente → Controladora | Ajuste de relógio (Set Time, `yyyy-MM-dd:HH:mm:ss`), confirmado com `MID 0005`. |
| `0900` / `0901` | Controladora → Cliente | Curvas de traço binárias (`int16` Big-Endian) e parâmetros de plotagem. |
| `1201` / `1202` / `1203` | Bidirecional | Resultado genérico de operação (`PID 2001` torque, `PID 2011` ângulo) e ACK. |
| `9999` | Bidirecional | Keep-Alive de sessão TCP. |

## Subscrição e Geração de Curvas (`MID 0008` / `MID 0009` / `MID 0900` / `MID 0901`)

### Tipos de traço gerados (`TraceType`)

Cada ciclo de aperto gera curvas sintéticas coerentes e limitadas à faixa `int16` (`-32768` a `32767`) via `generate_trace_curve`:

| `TraceType` | Grandeza | Comportamento da curva fictícia | `UnitId` | Divisor (`PID 02213`) |
|---|---|---|---|---|
| `1` | Ângulo (`Angle`) | Progressão monotônica em 3 fases (assentamento, aperto, estabilização). | `3` | `10` |
| `2` | Torque (`Torque`) | Curva física com ondulação de rundown, rampa exponencial até o pico e leve relaxação. | `1` | `100` |
| `3` | Corrente (`Current`) | Pulso suave de partida do motor somado a componente proporcional ao torque. | `100` | `100` |
| `4` | Gradiente (`Gradient`) | Derivada discreta `dTorque / dAngle` (com proteção contra `dAngle ≈ 0`). | `1` | `100` |
| `5` | Curso (`Stroke`) | Deslocamento axial monotônico proporcional ao avanço angular. | `30` | `100` |
| `6` | Força (`Force`) | Força de aperto proporcional ao torque acima do limiar de assentamento. | `20` | `100` |

### Subscrição (`MID 0008`) e Cancelamento (`MID 0009`)

O simulador aceita `MID 0043` (Enable Tool) e `MID 0042` (Disable Tool) após o handshake, respondendo `MID 0005`. O estado da ferramenta é aplicado ao streaming: com a ferramenta **desabilitada** (`MID 0042`), o envio de resultados e curvas é pausado; `MID 0043` retoma o envio (a ferramenta começa habilitada por padrão).

- **Subscrição de curvas (`MID 0008` para `0900`)**:
  - Aceita o bloco `extra_data` normativo (Tabela 158): `1` byte de alternativa de envio (`0` = somente novos dados), `19` bytes de *time stamp* e `10` bytes de índice preenchidos com espaços quando não utilizados (29 bytes), `2` bytes com a contagem `NN` e `N × 3` dígitos para cada `TraceType` entre `001` e `006`.
  - Exemplo normativo (`TraceType=001`): `006400080010        0900001350                             01001`, onde `35` é o tamanho do `extra_data` (`0` + `29` espaços + `01001`).
  - Se `extra_data` estiver vazio, truncado ou contiver o curinga `999`, são ativados `[1, 2]` (ângulo e torque).
  - Chamadas consecutivas de `MID 0008` para `0900` acumulam os tipos de curva solicitados sem sobrescrever os já assinados.
  - Quando `--no-traces` (`send_traces=False`) estiver ativo, o simulador rejeita `MID 0008` para `0900` e `0901` com `MID 0004` (erro `99`).
- **Subscrição de parâmetros de plotagem (`MID 0008` para `0901`)**:
  - Permite assinar apenas o `MID 0901` (limites de torque `PID 02003`/`02002` e ângulo `PID 02013`/`02012`), que também é enviado automaticamente junto às curvas `MID 0900`.
- **Cancelamento (`MID 0009`)**:
  - **Seletivo (`0900`)**: informar contagem `NN` + códigos de 3 dígitos (ex.: `01001`) remove apenas os tipos especificados; a subscrição permanece ativa se restarem outros tipos.
  - **Total (`0900`)**: enviar `extra_data` vazio ou com o código curinga `999` (ex.: `01999`) cancela todas as curvas.
  - **Parâmetros (`0901`)**: `MID 0009` para `0901` encerra o envio independente de `MID 0901`.
- **Modo automático vs. `--require-subscription`**:
  - Sem `--require-subscription`, se nenhuma subscrição for recebida até `--auto-stream-delay` após o handshake, o simulador ativa `MID 0061` + `MID 0901` + `MID 0900` (`[1, 2]`).
  - Com `--require-subscription`, nenhuma curva ou resultado é emitido até que o cliente envie `MID 0060` ou `MID 0008`.

### Estrutura do frame híbrido `MID 0900`

```text
[Cabeçalho ASCII 20B][Payload ASCII: TighteningId + Timestamp + PID 02213 + TraceType + Resolução + SampleCount][0x00][N × int16 Big-Endian][0x00]
```

Cada amostra binária ocupa 2 bytes (`int16` Big-Endian), totalizando `DeclaredSampleCount × 2` bytes entre o byte `0x00` separador e o `0x00` terminador do frame.

## Como Executar

Executar uma controladora na porta padrão `127.0.0.1:4545` (compatível com [`appsettings.json`](../back-end/src/OpenProtocolConverter.Server/appsettings.json)):

Da raiz do repositório (`OpenProtocolConverter/`):

```bash
python -m openprotocol_simulator
```

Ou diretamente de dentro da pasta `openprotocol_simulator/`:

```bash
python main.py
```

Simular 3 controladoras nas portas `4545`, `4546` e `4547`:

```bash
python -m openprotocol_simulator --count 3 --port 4545 --interval 1.5
```

Usar portas específicas, exigir subscrição explícita e habilitar logs detalhados:

```bash
python -m openprotocol_simulator --ports 4545,4550 --require-subscription --log-level DEBUG
```

Exibir todas as opções da CLI:

```bash
python -m openprotocol_simulator --help
```

## Argumentos da CLI

| Opção | Padrão | Descrição |
|---|---|---|
| `--host` | `127.0.0.1` | Endereço de bind TCP. |
| `--port` | `4545` | Porta base da primeira controladora. |
| `--count` | `1` | Quantidade de controladoras em portas sequenciais. |
| `--ports` | `None` | Lista explícita de portas separadas por vírgula (sobrepõe `--port`/`--count`). |
| `--config` | `None` | Caminho para arquivo JSON com definição customizada de controladoras. |
| `--interval` | `2.0` | Intervalo médio em segundos entre ciclos de aperto. |
| `--jitter` | `0.5` | Variação aleatória máxima (`+/-`) do intervalo em segundos. |
| `--torque-target` | `25.0` | Torque nominal alvo em Nm. |
| `--angle-target` | `120.0` | Ângulo nominal alvo em graus. |
| `--samples` | `100` | Quantidade de amostras por curva `MID 0900` (`10` a `4000`). |
| `--nok-rate` | `0.15` | Probabilidade de resultado `NOK` (`0.0` a `1.0`). |
| `--alarm-rate` | `0.05` | Probabilidade de alarme `MID 0071` por ciclo (`0.0` a `1.0`). |
| `--max-revision` | `6` | Revisão máxima aceita no handshake `MID 0001`/`0002`. |
| `--require-subscription` | `False` | Exige `MID 0060` ou `MID 0008` antes de transmitir dados. |
| `--auto-stream-delay` | `1.0` | Atraso em segundos após o handshake para iniciar auto-stream. |
| `--no-traces` | `False` | Desabilita `MID 0900`/`0901` e rejeita subscrições de curva com erro `99`. |
| `--send-operation-results` | `False` | Inclui `MID 1201`/`1202` no modo auto-stream. |
| `--seed` | `None` | Semente opcional para geração determinística. |
| `--log-level` | `INFO` | Nível de log (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

## Configuração via JSON (`--config`)

```json
{
  "controllers": [
    {
      "name": "Station-A",
      "host": "127.0.0.1",
      "port": 4545,
      "cell_id": 1,
      "channel_id": 1,
      "torque_target": 35.0,
      "angle_target": 140.0,
      "sample_count": 120,
      "result_interval_seconds": 1.5,
      "require_subscription": true,
      "send_traces": true
    },
    {
      "name": "Station-B",
      "host": "127.0.0.1",
      "port": 4546,
      "cell_id": 2,
      "channel_id": 1,
      "torque_target": 50.0,
      "angle_target": 90.0,
      "result_interval_seconds": 2.0
    }
  ]
}
```

```bash
python -m openprotocol_simulator --config controllers.json
```

## Testes

Execute a suíte unitária e de integração TCP a partir da raiz do repositório ou dentro de `openprotocol_simulator/`:

```bash
python -m unittest discover -s openprotocol_simulator/tests -v
```

Ou, dentro de `openprotocol_simulator/`:

```bash
python -m unittest discover -s tests -v
```
