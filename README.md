# Simulador de Controladoras Open Protocol (Python)

Simulador assíncrono em Python puro (biblioteca padrão, Python 3.12+) que emula uma ou mais controladoras Atlas Copco executando **Open Protocol 2.8.0** sobre TCP.

## Funcionalidades

- **Múltiplas controladoras simultâneas**: cada controladora escuta em sua própria porta TCP (`asyncio`), com estado, contadores e histórico independentes.
- **Handshake e ciclo de vida completo**:
  - `MID 0001` → `MID 0002` (revisões 1 a 6, ou `MID 0004` erro `97` quando solicitada revisão acima de `--max-revision`).
  - `MID 0003` (encerramento gracioso da sessão).
  - `MID 9999` (Keep-Alive).
  - `MID 0040` → `MID 0041` (dados da ferramenta, revisões 1 a 5).
  - `MID 0064` → `MID 0065` (consulta de apertos históricos mantidos em memória).
- **Subscrições e envio automático de resultados de Torque e Ângulo**:
  - `MID 0060` / `MID 0063`: assinatura de `MID 0061` (revisões 1, 2–7 e 999) contendo medições aleatórias coerentes de **torque** (Nm) e **ângulo** (graus), limites min/max, targets e status (`OK` / `NOK`).
  - `MID 0008` / `MID 0009` para `0900`: assinatura de curvas `MID 0901` + `MID 0900` para **Ângulo (`TraceType = 1`)** e **Torque (`TraceType = 2`)** com amostras binárias `int16` Big-Endian.
  - `MID 0008` / `MID 0009` para `1201`: resultados variáveis `MID 1201` + `MID 1202` com PIDs de torque (`2001`) e ângulo (`2011`).
  - `MID 0070` / `MID 0073`: emissão eventual de alarmes `MID 0071`.
  - **Auto-stream**: se um cliente completar o `MID 0001`/`0002` e não enviar subscrições dentro de `--auto-stream-delay` (padrão `1.0 s`), o simulador começa a enviar `MID 0061` + `MID 0900` (ângulo e torque) automaticamente (desative com `--require-subscription`).

## Como executar

Executar uma controladora na porta padrão `127.0.0.1:4545` (compatível com [`appsettings.json`](../back-end/src/OpenProtocolConverter.Server/appsettings.json)):

```bash
python -m simulator
```

Simular 3 controladoras nas portas `4545`, `4546` e `4547`:

```bash
python -m simulator --count 3 --port 4545 --interval 1.5
```

Usar portas específicas ou exigir subscrição explícita (`MID 0060` / `MID 0008`):

```bash
python -m simulator --ports 4545,4550 --require-subscription --log-level DEBUG
```

Usar arquivo JSON de configuração customizada:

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
      "result_interval_seconds": 1.5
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
python -m simulator --config controllers.json
```

## Testes

```bash
python -m unittest discover -s simulator/tests -v
```
