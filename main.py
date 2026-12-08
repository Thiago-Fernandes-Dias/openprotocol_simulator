"""CLI para execução de múltiplas controladoras Open Protocol simuladas."""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path
import sys
from typing import Any, Sequence

if __package__:
    from .config import (
        ControllerConfig,
        SpindleConfig,
        StationConfig,
        StationMode,
        apply_cli_overrides,
        load_configs_from_file,
        load_configs_from_json,
        validate_controller_configs,
    )
    from .controller import SimulatedController
else:
    from config import (
        ControllerConfig,
        SpindleConfig,
        StationConfig,
        StationMode,
        apply_cli_overrides,
        load_configs_from_file,
        load_configs_from_json,
        validate_controller_configs,
    )
    from controller import SimulatedController


def build_argument_parser() -> argparse.ArgumentParser:
    """Cria o parser de argumentos da linha de comando."""
    parser = argparse.ArgumentParser(
        prog="python -m openprotocol_simulator",
        description=(
            "Simulador de controladoras Open Protocol 2.8.0. "
            "Recebe conexões TCP, executa handshake/subscrições e envia resultados aleatórios de torque e ângulo."
        ),
    )
    parser.add_argument("--host", default=None, help="Endereço de bind TCP (padrão: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=None, help="Porta base TCP da primeira controladora (padrão: 4545).")
    parser.add_argument("--count", type=int, default=None, help="Quantidade de controladoras simuladas em portas sequenciais (padrão: 1).")
    parser.add_argument(
        "--ports",
        default=None,
        help="Lista explícita de portas separadas por vírgula (ex.: 4545,4546,4550). Sobrepõe --port/--count.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Arquivo YAML (.yaml/.yml) ou JSON (.json) com definição de controladoras, estações e spindles.",
    )
    parser.add_argument("--stations", type=int, default=None, help="Quantidade de estações por controladora (padrão: 1).")
    parser.add_argument("--spindles", type=int, default=None, help="Quantidade de spindles por estação (padrão: 1).")
    parser.add_argument(
        "--station-mode",
        default=None,
        choices=("independent", "synchronized"),
        help="Modo de geração de ciclos multi-spindle por estação (padrão: independent).",
    )
    parser.add_argument("--interval", type=float, default=None, help="Intervalo médio em segundos entre resultados (padrão: 2.0).")
    parser.add_argument("--jitter", type=float, default=None, help="Variação aleatória máxima (+/-) do intervalo em segundos (padrão: 0.5).")
    parser.add_argument("--torque-target", type=float, default=None, help="Torque nominal alvo em Nm (padrão: 25.0).")
    parser.add_argument("--angle-target", type=float, default=None, help="Ângulo nominal alvo em graus (padrão: 120.0).")
    parser.add_argument("--samples", type=int, default=None, help="Quantidade de amostras por curva MID 0900 (padrão: 100).")
    parser.add_argument("--nok-rate", type=float, default=None, help="Probabilidade de resultado NOK entre 0 e 1 (padrão: 0.15).")
    parser.add_argument("--alarm-rate", type=float, default=None, help="Probabilidade de alarme MID 0071 por ciclo (padrão: 0.05).")
    parser.add_argument("--max-revision", type=int, default=None, help="Revisão máxima suportada no MID 0001/0002 (padrão: 6).")
    parser.add_argument(
        "--require-subscription",
        action="store_true",
        default=None,
        help="Só inicia o envio de resultados após receber MID 0060/0008/0090/0100 (padrão: auto-stream).",
    )
    parser.add_argument(
        "--auto-stream-delay",
        type=float,
        default=None,
        help="Segundos após o handshake para iniciar envio automático sem subscrição (padrão: 1.0).",
    )
    parser.add_argument(
        "--no-traces",
        action="store_true",
        default=None,
        help="Desabilita o envio de curvas MID 0900/0901.",
    )
    parser.add_argument(
        "--send-operation-results",
        action="store_true",
        default=None,
        help="Inclui MID 1201/1202 no modo automático (também suportado sob demanda via MID 0008).",
    )
    parser.add_argument(
        "--send-multi-spindle",
        action="store_true",
        default=None,
        help="Inclui MID 0091 e MID 0101 no modo automático para estações.",
    )
    parser.add_argument("--seed", type=int, default=None, help="Semente opcional para geração determinística.")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Nível de logging (padrão: INFO).",
    )
    return parser


def _extract_explicit_overrides(args: argparse.Namespace) -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    if args.host is not None:
        overrides["host"] = args.host
    if args.port is not None:
        overrides["port"] = args.port
    if args.ports is not None:
        overrides["ports"] = [int(part.strip()) for part in args.ports.split(",") if part.strip()]
    if args.station_mode is not None:
        overrides["station_mode"] = args.station_mode
    if args.interval is not None:
        overrides["result_interval_seconds"] = args.interval
    if args.jitter is not None:
        overrides["result_jitter_seconds"] = args.jitter
    if args.torque_target is not None:
        overrides["torque_target"] = args.torque_target
    if args.angle_target is not None:
        overrides["angle_target"] = args.angle_target
    if args.samples is not None:
        overrides["sample_count"] = args.samples
    if args.nok_rate is not None:
        overrides["nok_probability"] = args.nok_rate
    if args.alarm_rate is not None:
        overrides["alarm_probability"] = args.alarm_rate
    if args.max_revision is not None:
        overrides["max_revision"] = args.max_revision
    if args.require_subscription is True:
        overrides["require_subscription"] = True
    if args.auto_stream_delay is not None:
        overrides["auto_stream_delay_seconds"] = args.auto_stream_delay
    if args.no_traces is True:
        overrides["send_traces"] = False
    if args.send_operation_results is True:
        overrides["send_operation_results"] = True
    if args.send_multi_spindle is True:
        overrides["send_multi_spindle_status"] = True
        overrides["send_multi_spindle_results"] = True
    if args.seed is not None:
        overrides["seed"] = args.seed
    return overrides


def build_configs_from_args(args: argparse.Namespace) -> list[ControllerConfig]:
    """Constrói a lista de configurações a partir do arquivo --config e/ou argumentos CLI."""
    if args.config is not None:
        configs = load_configs_from_file(args.config)
        overrides = _extract_explicit_overrides(args)
        return apply_cli_overrides(configs, overrides)

    host = args.host if args.host is not None else "127.0.0.1"
    base_port = args.port if args.port is not None else 4545
    count = max(1, args.count if args.count is not None else 1)
    station_count = max(1, args.stations if args.stations is not None else 1)
    spindle_count = max(1, args.spindles if args.spindles is not None else 1)
    station_mode = StationMode(args.station_mode) if args.station_mode is not None else StationMode.INDEPENDENT
    interval = args.interval if args.interval is not None else 2.0
    jitter = args.jitter if args.jitter is not None else 0.5
    torque_target = args.torque_target if args.torque_target is not None else 25.0
    angle_target = args.angle_target if args.angle_target is not None else 120.0
    samples = args.samples if args.samples is not None else 100
    nok_rate = args.nok_rate if args.nok_rate is not None else 0.15
    alarm_rate = args.alarm_rate if args.alarm_rate is not None else 0.05
    max_revision = args.max_revision if args.max_revision is not None else 6
    require_subscription = bool(args.require_subscription)
    auto_stream_delay = args.auto_stream_delay if args.auto_stream_delay is not None else 1.0
    send_traces = not bool(args.no_traces)
    send_operation_results = bool(args.send_operation_results)
    send_multi_spindle = bool(args.send_multi_spindle)

    if args.ports:
        ports = [int(part.strip()) for part in args.ports.split(",") if part.strip()]
    else:
        ports = [base_port + offset for offset in range(count)]

    configs: list[ControllerConfig] = []
    for index, port in enumerate(ports, start=1):
        ctrl_seed = (args.seed + index - 1) if args.seed is not None else None
        ctrl_torque = torque_target + (index - 1) * 5.0
        ctrl_angle = angle_target + (index - 1) * 15.0

        stations: tuple[StationConfig, ...] = ()
        if station_count > 1 or spindle_count > 1 or station_mode == StationMode.SYNCHRONIZED:
            built_stations: list[StationConfig] = []
            for st_idx in range(1, station_count + 1):
                st_torque = ctrl_torque + (st_idx - 1) * 5.0
                st_angle = ctrl_angle + (st_idx - 1) * 15.0
                spindles: list[SpindleConfig] = []
                for sp_idx in range(1, spindle_count + 1):
                    sp_seed = (
                        ctrl_seed + (st_idx - 1) * 100 + (sp_idx - 1)
                        if ctrl_seed is not None
                        else None
                    )
                    spindles.append(
                        SpindleConfig(
                            spindle_id=sp_idx,
                            channel_id=sp_idx,
                            name=f"Spindle-{sp_idx}",
                            torque_target=st_torque + (sp_idx - 1) * 2.5,
                            angle_target=st_angle + (sp_idx - 1) * 5.0,
                            sample_count=samples,
                            nok_probability=nok_rate,
                            alarm_probability=alarm_rate,
                            result_interval_seconds=interval,
                            result_jitter_seconds=jitter,
                            tool_serial_number=f"SIMTOOL{index:02d}S{st_idx:02d}P{sp_idx:02d}",
                            seed=sp_seed,
                        )
                    )
                built_stations.append(
                    StationConfig(
                        station_id=st_idx,
                        name=f"Station {st_idx}",
                        cell_id=st_idx if station_count > 1 else index,
                        mode=station_mode,
                        result_interval_seconds=interval,
                        result_jitter_seconds=jitter,
                        spindles=tuple(spindles),
                    )
                )
            stations = tuple(built_stations)

        configs.append(
            ControllerConfig(
                name=f"Controller-{index}",
                host=host,
                port=port,
                cell_id=index,
                channel_id=1,
                max_revision=max_revision,
                result_interval_seconds=interval,
                result_jitter_seconds=jitter,
                torque_target=ctrl_torque,
                angle_target=ctrl_angle,
                sample_count=samples,
                nok_probability=nok_rate,
                alarm_probability=alarm_rate,
                auto_stream_delay_seconds=auto_stream_delay,
                require_subscription=require_subscription,
                send_traces=send_traces,
                send_operation_results=send_operation_results,
                tool_serial_number=f"SIMTOOL{index:04d}",
                serial_number=f"SIM{index:07d}",
                seed=ctrl_seed,
                stations=stations,
                send_multi_spindle_status=send_multi_spindle,
                send_multi_spindle_results=send_multi_spindle,
            )
        )

    validate_controller_configs(configs)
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
