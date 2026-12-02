"""CLI para execução de múltiplas controladoras Open Protocol simuladas."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path
import sys
from typing import Sequence

if __package__:
    from .controller import ControllerConfig, SimulatedController
else:
    from controller import ControllerConfig, SimulatedController


def build_argument_parser() -> argparse.ArgumentParser:
    """Cria o parser de argumentos da linha de comando."""
    parser = argparse.ArgumentParser(
        prog="python -m openprotocol_simulator",
        description=(
            "Simulador de controladoras Open Protocol 2.8.0. "
            "Recebe conexões TCP, executa handshake/subscrições e envia resultados aleatórios de torque e ângulo."
        ),
    )
    parser.add_argument("--host", default="127.0.0.1", help="Endereço de bind TCP (padrão: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=4545, help="Porta base TCP da primeira controladora (padrão: 4545).")
    parser.add_argument("--count", type=int, default=1, help="Quantidade de controladoras simuladas em portas sequenciais.")
    parser.add_argument(
        "--ports",
        default=None,
        help="Lista explícita de portas separadas por vírgula (ex.: 4545,4546,4550). Sobrepõe --port/--count.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Arquivo JSON com lista de controladoras customizadas.",
    )
    parser.add_argument("--interval", type=float, default=2.0, help="Intervalo médio em segundos entre resultados (padrão: 2.0).")
    parser.add_argument("--jitter", type=float, default=0.5, help="Variação aleatória máxima (+/-) do intervalo em segundos (padrão: 0.5).")
    parser.add_argument("--torque-target", type=float, default=25.0, help="Torque nominal alvo em Nm (padrão: 25.0).")
    parser.add_argument("--angle-target", type=float, default=120.0, help="Ângulo nominal alvo em graus (padrão: 120.0).")
    parser.add_argument("--samples", type=int, default=100, help="Quantidade de amostras por curva MID 0900 (padrão: 100).")
    parser.add_argument("--nok-rate", type=float, default=0.15, help="Probabilidade de resultado NOK entre 0 e 1 (padrão: 0.15).")
    parser.add_argument("--alarm-rate", type=float, default=0.05, help="Probabilidade de alarme MID 0071 por ciclo (padrão: 0.05).")
    parser.add_argument("--max-revision", type=int, default=6, help="Revisão máxima suportada no MID 0001/0002 (padrão: 6).")
    parser.add_argument(
        "--require-subscription",
        action="store_true",
        help="Só inicia o envio de resultados após receber MID 0060/0008 (padrão: auto-stream após --auto-stream-delay se não houver subscrição).",
    )
    parser.add_argument(
        "--auto-stream-delay",
        type=float,
        default=1.0,
        help="Segundos após o handshake para iniciar envio automático caso o cliente não envie MID 0060/0008 (padrão: 1.0).",
    )
    parser.add_argument("--no-traces", action="store_true", help="Desabilita o envio de curvas MID 0900/0901.")
    parser.add_argument(
        "--send-operation-results",
        action="store_true",
        help="Inclui MID 1201/1202 no modo automático (também suportado sob demanda via MID 0008).",
    )
    parser.add_argument("--seed", type=int, default=None, help="Semente opcional para geração determinística.")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Nível de logging (padrão: INFO).",
    )
    return parser


def load_configs_from_json(path: Path) -> list[ControllerConfig]:
    """Carrega configurações de controladoras a partir de um arquivo JSON."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    items = raw["controllers"] if isinstance(raw, dict) and "controllers" in raw else raw
    if not isinstance(items, list) or not items:
        raise ValueError("O arquivo JSON deve conter uma lista não vazia de controladoras.")

    configs: list[ControllerConfig] = []
    for index, item in enumerate(items, start=1):
        configs.append(
            ControllerConfig(
                name=str(item.get("name", f"Controller-{index}")),
                host=str(item.get("host", "127.0.0.1")),
                port=int(item.get("port", 4544 + index)),
                cell_id=int(item.get("cell_id", index)),
                channel_id=int(item.get("channel_id", 1)),
                max_revision=int(item.get("max_revision", 6)),
                result_interval_seconds=float(item.get("result_interval_seconds", 2.0)),
                result_jitter_seconds=float(item.get("result_jitter_seconds", 0.5)),
                torque_target=float(item.get("torque_target", 25.0)),
                angle_target=float(item.get("angle_target", 120.0)),
                batch_size=int(item.get("batch_size", 10)),
                sample_count=int(item.get("sample_count", 100)),
                sample_time_ms=int(item.get("sample_time_ms", 1)),
                nok_probability=float(item.get("nok_probability", 0.15)),
                alarm_probability=float(item.get("alarm_probability", 0.05)),
                auto_stream_delay_seconds=float(item.get("auto_stream_delay_seconds", 1.0)),
                require_subscription=bool(item.get("require_subscription", False)),
                send_traces=bool(item.get("send_traces", True)),
                send_operation_results=bool(item.get("send_operation_results", False)),
                tool_serial_number=str(item.get("tool_serial_number", f"SIMTOOL{index:04d}")),
                tool_model=str(item.get("tool_model", "ETV ST61-50")),
                serial_number=str(item.get("serial_number", f"SIM{index:07d}")),
                seed=item.get("seed"),
            )
        )
    return configs


def build_configs_from_args(args: argparse.Namespace) -> list[ControllerConfig]:
    """Constrói a lista de configurações a partir dos argumentos CLI."""
    if args.config is not None:
        return load_configs_from_json(args.config)

    if args.ports:
        ports = [int(part.strip()) for part in args.ports.split(",") if part.strip()]
    else:
        count = max(1, args.count)
        ports = [args.port + offset for offset in range(count)]

    configs: list[ControllerConfig] = []
    for index, port in enumerate(ports, start=1):
        seed = (args.seed + index - 1) if args.seed is not None else None
        configs.append(
            ControllerConfig(
                name=f"Controller-{index}",
                host=args.host,
                port=port,
                cell_id=index,
                channel_id=1,
                max_revision=args.max_revision,
                result_interval_seconds=args.interval,
                result_jitter_seconds=args.jitter,
                torque_target=args.torque_target + (index - 1) * 5.0,
                angle_target=args.angle_target + (index - 1) * 15.0,
                sample_count=args.samples,
                nok_probability=args.nok_rate,
                alarm_probability=args.alarm_rate,
                auto_stream_delay_seconds=args.auto_stream_delay,
                require_subscription=args.require_subscription,
                send_traces=not args.no_traces,
                send_operation_results=args.send_operation_results,
                tool_serial_number=f"SIMTOOL{index:04d}",
                serial_number=f"SIM{index:07d}",
                seed=seed,
            )
        )
    return configs


async def run_controllers(configs: list[ControllerConfig]) -> None:
    """Inicia todas as controladoras simuladas concorrentemente até interrupção."""
    controllers = [SimulatedController(config) for config in configs]
    for controller in controllers:
        await controller.start()

    try:
        await asyncio.gather(*(controller.serve_forever() for controller in controllers))
    finally:
        await asyncio.gather(*(controller.stop() for controller in controllers), return_exceptions=True)


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada principal do simulador Open Protocol."""
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    configs = build_configs_from_args(args)
    try:
        asyncio.run(run_controllers(configs))
    except KeyboardInterrupt:
        logging.getLogger("openprotocol_simulator").info("Simulador encerrado pelo usuário.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
