"""Configuração e carregamento YAML/JSON para controladoras, estações e spindles."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
import json
from pathlib import Path
from typing import Any

import yaml


class StationMode(str, Enum):
    """Modo de geração de ciclos para estações com múltiplos spindles."""

    INDEPENDENT = "independent"
    SYNCHRONIZED = "synchronized"


@dataclass(frozen=True, slots=True)
class SpindleConfig:
    """Parâmetros de configuração de um spindle (ferramenta/canal) dentro de uma estação."""

    spindle_id: int = 1
    channel_id: int = 1
    name: str = ""
    torque_target: float = 25.0
    angle_target: float = 120.0
    torque_tolerance_ratio: float = 0.15
    angle_tolerance_ratio: float = 0.25
    batch_size: int = 10
    sample_count: int = 100
    sample_time_ms: int = 1
    nok_probability: float = 0.15
    alarm_probability: float = 0.05
    result_interval_seconds: float = 2.0
    result_jitter_seconds: float = 0.5
    tool_serial_number: str = "SIMTOOL0001"
    tool_model: str = "ETV ST61-50"
    seed: int | None = None

    @property
    def display_name(self) -> str:
        """Retorna o nome configurado ou um rótulo padrão baseado no spindle_id."""
        return self.name or f"Spindle-{self.spindle_id}"


@dataclass(frozen=True, slots=True)
class StationConfig:
    """Parâmetros de configuração de uma estação dentro de uma controladora simulada."""

    station_id: int = 1
    name: str = "Station 1"
    cell_id: int = 1
    mode: StationMode = StationMode.INDEPENDENT
    result_interval_seconds: float = 2.0
    result_jitter_seconds: float = 0.5
    batch_size: int = 10
    spindles: tuple[SpindleConfig, ...] = ()


@dataclass(frozen=True, slots=True)
class ControllerConfig:
    """Parâmetros de configuração de uma controladora Open Protocol simulada."""

    name: str = "Controller-1"
    host: str = "127.0.0.1"
    port: int = 4545
    cell_id: int = 1
    channel_id: int = 1
    max_revision: int = 6
    result_interval_seconds: float = 2.0
    result_jitter_seconds: float = 0.5
    torque_target: float = 25.0
    angle_target: float = 120.0
    batch_size: int = 10
    sample_count: int = 100
    sample_time_ms: int = 1
    nok_probability: float = 0.15
    alarm_probability: float = 0.05
    auto_stream_delay_seconds: float = 1.0
    require_subscription: bool = False
    send_traces: bool = True
    send_operation_results: bool = False
    history_capacity: int = 500
    tool_serial_number: str = "SIMTOOL0001"
    tool_model: str = "ETV ST61-50"
    serial_number: str = "SIM0000001"
    seed: int | None = None
    stations: tuple[StationConfig, ...] = ()
    send_multi_spindle_status: bool = False
    send_multi_spindle_results: bool = False

    def resolved_stations(self) -> tuple[StationConfig, ...]:
        """Retorna as estações configuradas, sintetizando a topologia legada quando necessário."""
        if not self.stations:
            station_id = _clamp_id(self.cell_id)
            channel_id = _clamp_id(self.channel_id)
            default_spindle = SpindleConfig(
                spindle_id=channel_id,
                channel_id=channel_id,
                name=f"Spindle-{channel_id}",
                torque_target=self.torque_target,
                angle_target=self.angle_target,
                batch_size=self.batch_size,
                sample_count=self.sample_count,
                sample_time_ms=self.sample_time_ms,
                nok_probability=self.nok_probability,
                alarm_probability=self.alarm_probability,
                result_interval_seconds=self.result_interval_seconds,
                result_jitter_seconds=self.result_jitter_seconds,
                tool_serial_number=self.tool_serial_number,
                tool_model=self.tool_model,
                seed=self.seed,
            )
            return (
                StationConfig(
                    station_id=station_id,
                    name=f"Station {self.cell_id}",
                    cell_id=self.cell_id,
                    mode=StationMode.INDEPENDENT,
                    result_interval_seconds=self.result_interval_seconds,
                    result_jitter_seconds=self.result_jitter_seconds,
                    batch_size=self.batch_size,
                    spindles=(default_spindle,),
                ),
            )

        resolved: list[StationConfig] = []
        for station in self.stations:
            if station.spindles:
                resolved.append(station)
            else:
                channel_id = _clamp_id(self.channel_id)
                fallback_spindle = SpindleConfig(
                    spindle_id=1,
                    channel_id=channel_id,
                    name="Spindle-1",
                    torque_target=self.torque_target,
                    angle_target=self.angle_target,
                    batch_size=station.batch_size,
                    sample_count=self.sample_count,
                    sample_time_ms=self.sample_time_ms,
                    nok_probability=self.nok_probability,
                    alarm_probability=self.alarm_probability,
                    result_interval_seconds=station.result_interval_seconds,
                    result_jitter_seconds=station.result_jitter_seconds,
                    tool_serial_number=self.tool_serial_number,
                    tool_model=self.tool_model,
                    seed=self.seed,
                )
                resolved.append(replace(station, spindles=(fallback_spindle,)))
        return tuple(resolved)


_ROOT_ALLOWED_KEYS = frozenset({"defaults", "controllers"})

_SPINDLE_KEYS = frozenset(
    {
        "id",
        "spindle_id",
        "channel_id",
        "name",
        "torque_target",
        "angle_target",
        "torque_tolerance_ratio",
        "angle_tolerance_ratio",
        "batch_size",
        "sample_count",
        "sample_time_ms",
        "nok_probability",
        "alarm_probability",
        "result_interval_seconds",
        "result_jitter_seconds",
        "tool_serial_number",
        "tool_model",
        "seed",
    }
)

_STATION_KEYS = frozenset(
    {
        "id",
        "station_id",
        "name",
        "cell_id",
        "mode",
        "station_mode",
        "result_interval_seconds",
        "result_jitter_seconds",
        "batch_size",
        "spindle_count",
        "spindles",
        # Campos propagados para os spindles filhos
        "torque_target",
        "angle_target",
        "torque_tolerance_ratio",
        "angle_tolerance_ratio",
        "sample_count",
        "sample_time_ms",
        "nok_probability",
        "alarm_probability",
        "tool_serial_number",
        "tool_model",
    }
)

_CONTROLLER_KEYS = frozenset(
    {
        "name",
        "host",
        "port",
        "cell_id",
        "channel_id",
        "max_revision",
        "result_interval_seconds",
        "result_jitter_seconds",
        "torque_target",
        "angle_target",
        "torque_tolerance_ratio",
        "angle_tolerance_ratio",
        "batch_size",
        "sample_count",
        "sample_time_ms",
        "nok_probability",
        "alarm_probability",
        "auto_stream_delay_seconds",
        "require_subscription",
        "send_traces",
        "send_operation_results",
        "history_capacity",
        "tool_serial_number",
        "tool_model",
        "serial_number",
        "seed",
        "stations",
        "station_count",
        "spindles_per_station",
        "station_mode",
        "send_multi_spindle_status",
        "send_multi_spindle_results",
    }
)

_DEFAULTS_KEYS = _CONTROLLER_KEYS - frozenset({"stations", "name", "port"})


def _clamp_id(value: int) -> int:
    return max(1, min(99, value))


def _check_unknown_keys(mapping: dict[str, Any], allowed: frozenset[str], context: str) -> None:
    unknown = sorted(set(mapping.keys()) - allowed)
    if unknown:
        raise ValueError(f"Chave(s) desconhecida(s) em {context}: {', '.join(unknown)}.")


def _parse_station_mode(raw_mode: Any, context: str) -> StationMode:
    if isinstance(raw_mode, StationMode):
        return raw_mode
    if not isinstance(raw_mode, str):
        raise ValueError(f"Modo de estação inválido em {context}: esperado 'independent' ou 'synchronized'.")
    normalized = raw_mode.strip().lower()
    try:
        return StationMode(normalized)
    except ValueError as exc:
        raise ValueError(
            f"Modo de estação inválido em {context}: {raw_mode!r}. Use 'independent' ou 'synchronized'."
        ) from exc


def _derive_seed(base_seed: int | None, station_idx: int, spindle_idx: int, total_spindles: int) -> int | None:
    if base_seed is None:
        return None
    if total_spindles <= 1 and station_idx == 1 and spindle_idx == 1:
        return base_seed
    return base_seed + (station_idx - 1) * 100 + (spindle_idx - 1)


def _resolve_alias_id(
    mapping: dict[str, Any],
    primary_key: str,
    alias_key: str,
    default_value: int,
    context: str,
) -> int:
    if primary_key in mapping and alias_key in mapping:
        primary_val = int(mapping[primary_key])
        alias_val = int(mapping[alias_key])
        if primary_val != alias_val:
            raise ValueError(
                f"Conflito em {context}: '{primary_key}' ({primary_val}) difere de '{alias_key}' ({alias_val})."
            )
        return primary_val
    if primary_key in mapping:
        return int(mapping[primary_key])
    if alias_key in mapping:
        return int(mapping[alias_key])
    return default_value


def _parse_spindle(
    raw_spindle: Any,
    *,
    spindle_index: int,
    station_index: int,
    controller_index: int,
    station_defaults: dict[str, Any],
    total_spindles_in_ctrl: int,
    controller_seed: int | None,
) -> SpindleConfig:
    context = f"controllers[{controller_index - 1}].stations[{station_index - 1}].spindles[{spindle_index - 1}]"
    if not isinstance(raw_spindle, dict):
        raise ValueError(f"{context} deve ser um objeto/dicionário.")
    _check_unknown_keys(raw_spindle, _SPINDLE_KEYS, context)

    spindle_id = _resolve_alias_id(raw_spindle, "spindle_id", "id", spindle_index, context)
    default_channel = int(raw_spindle.get("channel_id", spindle_id))
    default_tool_serial = station_defaults.get(
        "tool_serial_number",
        f"SIMTOOL{controller_index:02d}{station_index:01d}{spindle_index:01d}",
    )
    if "tool_serial_number" not in raw_spindle and total_spindles_in_ctrl > 1 and "tool_serial_number" not in station_defaults:
        default_tool_serial = f"SIMTOOL{controller_index:02d}S{station_index:02d}P{spindle_id:02d}"

    raw_seed = raw_spindle.get("seed")
    seed = int(raw_seed) if raw_seed is not None else _derive_seed(
        controller_seed, station_index, spindle_index, total_spindles_in_ctrl
    )

    return SpindleConfig(
        spindle_id=spindle_id,
        channel_id=default_channel,
        name=str(raw_spindle.get("name", f"Spindle-{spindle_id}")),
        torque_target=float(raw_spindle.get("torque_target", station_defaults["torque_target"])),
        angle_target=float(raw_spindle.get("angle_target", station_defaults["angle_target"])),
        torque_tolerance_ratio=float(
            raw_spindle.get("torque_tolerance_ratio", station_defaults["torque_tolerance_ratio"])
        ),
        angle_tolerance_ratio=float(
            raw_spindle.get("angle_tolerance_ratio", station_defaults["angle_tolerance_ratio"])
        ),
        batch_size=int(raw_spindle.get("batch_size", station_defaults["batch_size"])),
        sample_count=int(raw_spindle.get("sample_count", station_defaults["sample_count"])),
        sample_time_ms=int(raw_spindle.get("sample_time_ms", station_defaults["sample_time_ms"])),
        nok_probability=float(raw_spindle.get("nok_probability", station_defaults["nok_probability"])),
        alarm_probability=float(raw_spindle.get("alarm_probability", station_defaults["alarm_probability"])),
        result_interval_seconds=float(
            raw_spindle.get("result_interval_seconds", station_defaults["result_interval_seconds"])
        ),
        result_jitter_seconds=float(
            raw_spindle.get("result_jitter_seconds", station_defaults["result_jitter_seconds"])
        ),
        tool_serial_number=str(raw_spindle.get("tool_serial_number", default_tool_serial)),
        tool_model=str(raw_spindle.get("tool_model", station_defaults["tool_model"])),
        seed=seed,
    )


def _build_generated_spindles(
    *,
    count: int,
    station_index: int,
    controller_index: int,
    station_defaults: dict[str, Any],
    total_spindles_in_ctrl: int,
    controller_seed: int | None,
) -> tuple[SpindleConfig, ...]:
    spindles: list[SpindleConfig] = []
    base_torque = float(station_defaults["torque_target"])
    base_angle = float(station_defaults["angle_target"])
    base_tool_serial = station_defaults.get("tool_serial_number")
    for spindle_idx in range(1, count + 1):
        tool_serial = (
            str(base_tool_serial)
            if (base_tool_serial and count == 1 and total_spindles_in_ctrl == 1)
            else f"SIMTOOL{controller_index:02d}S{station_index:02d}P{spindle_idx:02d}"
        )
        spindles.append(
            SpindleConfig(
                spindle_id=spindle_idx,
                channel_id=spindle_idx,
                name=f"Spindle-{spindle_idx}",
                torque_target=base_torque + (spindle_idx - 1) * 2.5,
                angle_target=base_angle + (spindle_idx - 1) * 5.0,
                torque_tolerance_ratio=float(station_defaults["torque_tolerance_ratio"]),
                angle_tolerance_ratio=float(station_defaults["angle_tolerance_ratio"]),
                batch_size=int(station_defaults["batch_size"]),
                sample_count=int(station_defaults["sample_count"]),
                sample_time_ms=int(station_defaults["sample_time_ms"]),
                nok_probability=float(station_defaults["nok_probability"]),
                alarm_probability=float(station_defaults["alarm_probability"]),
                result_interval_seconds=float(station_defaults["result_interval_seconds"]),
                result_jitter_seconds=float(station_defaults["result_jitter_seconds"]),
                tool_serial_number=tool_serial,
                tool_model=str(station_defaults["tool_model"]),
                seed=_derive_seed(controller_seed, station_index, spindle_idx, total_spindles_in_ctrl),
            )
        )
    return tuple(spindles)


def _parse_station(
    raw_station: Any,
    *,
    station_index: int,
    controller_index: int,
    ctrl_defaults: dict[str, Any],
    total_stations: int,
) -> StationConfig:
    context = f"controllers[{controller_index - 1}].stations[{station_index - 1}]"
    if not isinstance(raw_station, dict):
        raise ValueError(f"{context} deve ser um objeto/dicionário.")
    _check_unknown_keys(raw_station, _STATION_KEYS, context)

    station_id = _resolve_alias_id(raw_station, "station_id", "id", station_index, context)
    default_cell = station_id if total_stations > 1 else int(ctrl_defaults["cell_id"])
    cell_id = int(raw_station.get("cell_id", default_cell))
    station_name = str(raw_station.get("name", f"Station {station_id}"))

    raw_mode = raw_station.get("mode", raw_station.get("station_mode", ctrl_defaults["station_mode"]))
    mode = _parse_station_mode(raw_mode, context)

    station_defaults = {
        "torque_target": float(raw_station.get("torque_target", ctrl_defaults["torque_target"])),
        "angle_target": float(raw_station.get("angle_target", ctrl_defaults["angle_target"])),
        "torque_tolerance_ratio": float(
            raw_station.get("torque_tolerance_ratio", ctrl_defaults["torque_tolerance_ratio"])
        ),
        "angle_tolerance_ratio": float(
            raw_station.get("angle_tolerance_ratio", ctrl_defaults["angle_tolerance_ratio"])
        ),
        "batch_size": int(raw_station.get("batch_size", ctrl_defaults["batch_size"])),
        "sample_count": int(raw_station.get("sample_count", ctrl_defaults["sample_count"])),
        "sample_time_ms": int(raw_station.get("sample_time_ms", ctrl_defaults["sample_time_ms"])),
        "nok_probability": float(raw_station.get("nok_probability", ctrl_defaults["nok_probability"])),
        "alarm_probability": float(raw_station.get("alarm_probability", ctrl_defaults["alarm_probability"])),
        "result_interval_seconds": float(
            raw_station.get("result_interval_seconds", ctrl_defaults["result_interval_seconds"])
        ),
        "result_jitter_seconds": float(
            raw_station.get("result_jitter_seconds", ctrl_defaults["result_jitter_seconds"])
        ),
        "tool_model": str(raw_station.get("tool_model", ctrl_defaults["tool_model"])),
    }
    if "tool_serial_number" in raw_station:
        station_defaults["tool_serial_number"] = str(raw_station["tool_serial_number"])
    elif "tool_serial_number" in ctrl_defaults:
        station_defaults["tool_serial_number"] = str(ctrl_defaults["tool_serial_number"])

    raw_spindles = raw_station.get("spindles")
    if raw_spindles is not None:
        if not isinstance(raw_spindles, list) or not raw_spindles:
            raise ValueError(f"{context}.spindles deve ser uma lista não vazia.")
        total_spindles = max(len(raw_spindles), total_stations)
        spindles = tuple(
            _parse_spindle(
                spindle_item,
                spindle_index=idx,
                station_index=station_index,
                controller_index=controller_index,
                station_defaults=station_defaults,
                total_spindles_in_ctrl=total_spindles,
                controller_seed=ctrl_defaults["seed"],
            )
            for idx, spindle_item in enumerate(raw_spindles, start=1)
        )
    else:
        spindle_count = int(raw_station.get("spindle_count", ctrl_defaults["spindles_per_station"]))
        if spindle_count < 1:
            raise ValueError(f"{context}.spindle_count deve ser >= 1.")
        spindles = _build_generated_spindles(
            count=spindle_count,
            station_index=station_index,
            controller_index=controller_index,
            station_defaults=station_defaults,
            total_spindles_in_ctrl=max(spindle_count, total_stations),
            controller_seed=ctrl_defaults["seed"],
        )

    return StationConfig(
        station_id=station_id,
        name=station_name,
        cell_id=cell_id,
        mode=mode,
        result_interval_seconds=float(station_defaults["result_interval_seconds"]),
        result_jitter_seconds=float(station_defaults["result_jitter_seconds"]),
        batch_size=int(station_defaults["batch_size"]),
        spindles=spindles,
    )


def _parse_controller(raw_item: Any, *, index: int, global_defaults: dict[str, Any]) -> ControllerConfig:
    context = f"controllers[{index - 1}]"
    if not isinstance(raw_item, dict):
        raise ValueError(f"{context} deve ser um objeto/dicionário.")
    _check_unknown_keys(raw_item, _CONTROLLER_KEYS, context)

    merged: dict[str, Any] = dict(global_defaults)
    merged.update(raw_item)

    cell_id = int(merged.get("cell_id", index))
    channel_id = int(merged.get("channel_id", 1))
    torque_target = float(merged.get("torque_target", 25.0))
    angle_target = float(merged.get("angle_target", 120.0))
    torque_tolerance_ratio = float(merged.get("torque_tolerance_ratio", 0.15))
    angle_tolerance_ratio = float(merged.get("angle_tolerance_ratio", 0.25))
    batch_size = int(merged.get("batch_size", 10))
    sample_count = int(merged.get("sample_count", 100))
    sample_time_ms = int(merged.get("sample_time_ms", 1))
    nok_probability = float(merged.get("nok_probability", 0.15))
    alarm_probability = float(merged.get("alarm_probability", 0.05))
    result_interval_seconds = float(merged.get("result_interval_seconds", 2.0))
    result_jitter_seconds = float(merged.get("result_jitter_seconds", 0.5))
    tool_serial_number = str(merged.get("tool_serial_number", f"SIMTOOL{index:04d}"))
    tool_model = str(merged.get("tool_model", "ETV ST61-50"))
    raw_seed = merged.get("seed")
    seed = int(raw_seed) if raw_seed is not None else None
    station_mode = _parse_station_mode(merged.get("station_mode", StationMode.INDEPENDENT), context)
    spindles_per_station = int(merged.get("spindles_per_station", 1))
    if spindles_per_station < 1:
        raise ValueError(f"{context}.spindles_per_station deve ser >= 1.")

    ctrl_defaults: dict[str, Any] = {
        "cell_id": cell_id,
        "channel_id": channel_id,
        "torque_target": torque_target,
        "angle_target": angle_target,
        "torque_tolerance_ratio": torque_tolerance_ratio,
        "angle_tolerance_ratio": angle_tolerance_ratio,
        "batch_size": batch_size,
        "sample_count": sample_count,
        "sample_time_ms": sample_time_ms,
        "nok_probability": nok_probability,
        "alarm_probability": alarm_probability,
        "result_interval_seconds": result_interval_seconds,
        "result_jitter_seconds": result_jitter_seconds,
        "tool_model": tool_model,
        "seed": seed,
        "station_mode": station_mode,
        "spindles_per_station": spindles_per_station,
    }
    if "tool_serial_number" in merged:
        ctrl_defaults["tool_serial_number"] = tool_serial_number

    stations: tuple[StationConfig, ...] = ()
    if "stations" in raw_item and raw_item["stations"] is not None:
        raw_stations = raw_item["stations"]
        if not isinstance(raw_stations, list) or not raw_stations:
            raise ValueError(f"{context}.stations deve ser uma lista não vazia.")
        stations = tuple(
            _parse_station(
                st_item,
                station_index=st_idx,
                controller_index=index,
                ctrl_defaults=ctrl_defaults,
                total_stations=len(raw_stations),
            )
            for st_idx, st_item in enumerate(raw_stations, start=1)
        )
    elif "station_count" in merged or "spindles_per_station" in merged:
        station_count = int(merged.get("station_count", 1))
        if station_count < 1:
            raise ValueError(f"{context}.station_count deve ser >= 1.")
        total_spindles_in_ctrl = station_count * spindles_per_station
        generated_stations: list[StationConfig] = []
        for st_idx in range(1, station_count + 1):
            st_defaults = dict(ctrl_defaults)
            st_defaults["torque_target"] = torque_target + (st_idx - 1) * 5.0
            st_defaults["angle_target"] = angle_target + (st_idx - 1) * 15.0
            spindles = _build_generated_spindles(
                count=spindles_per_station,
                station_index=st_idx,
                controller_index=index,
                station_defaults=st_defaults,
                total_spindles_in_ctrl=total_spindles_in_ctrl,
                controller_seed=seed,
            )
            generated_stations.append(
                StationConfig(
                    station_id=st_idx,
                    name=f"Station {st_idx}",
                    cell_id=st_idx if station_count > 1 else cell_id,
                    mode=station_mode,
                    result_interval_seconds=result_interval_seconds,
                    result_jitter_seconds=result_jitter_seconds,
                    batch_size=batch_size,
                    spindles=spindles,
                )
            )
        stations = tuple(generated_stations)

    return ControllerConfig(
        name=str(merged.get("name", f"Controller-{index}")),
        host=str(merged.get("host", "127.0.0.1")),
        port=int(merged.get("port", 4544 + index)),
        cell_id=cell_id,
        channel_id=channel_id,
        max_revision=int(merged.get("max_revision", 6)),
        result_interval_seconds=result_interval_seconds,
        result_jitter_seconds=result_jitter_seconds,
        torque_target=torque_target,
        angle_target=angle_target,
        batch_size=batch_size,
        sample_count=sample_count,
        sample_time_ms=sample_time_ms,
        nok_probability=nok_probability,
        alarm_probability=alarm_probability,
        auto_stream_delay_seconds=float(merged.get("auto_stream_delay_seconds", 1.0)),
        require_subscription=bool(merged.get("require_subscription", False)),
        send_traces=bool(merged.get("send_traces", True)),
        send_operation_results=bool(merged.get("send_operation_results", False)),
        history_capacity=int(merged.get("history_capacity", 500)),
        tool_serial_number=tool_serial_number,
        tool_model=tool_model,
        serial_number=str(merged.get("serial_number", f"SIM{index:07d}")),
        seed=seed,
        stations=stations,
        send_multi_spindle_status=bool(merged.get("send_multi_spindle_status", False)),
        send_multi_spindle_results=bool(merged.get("send_multi_spindle_results", False)),
    )


def validate_controller_configs(configs: list[ControllerConfig]) -> None:
    """Valida faixas, unicidade de portas e IDs de estações/spindles nas controladoras."""
    if not configs:
        raise ValueError("Deve haver ao menos uma controladora configurada.")

    seen_endpoints: set[tuple[str, int]] = set()
    for ctrl in configs:
        if not 0 <= ctrl.port <= 65535:
            raise ValueError(f"Porta inválida na controladora '{ctrl.name}': {ctrl.port} (esperado 0..65535).")
        if ctrl.port != 0:
            endpoint = (ctrl.host, ctrl.port)
            if endpoint in seen_endpoints:
                raise ValueError(f"Endpoint duplicado detectado: {ctrl.host}:{ctrl.port}.")
            seen_endpoints.add(endpoint)

        if not 1 <= ctrl.max_revision <= 6:
            raise ValueError(
                f"max_revision inválido na controladora '{ctrl.name}': {ctrl.max_revision} (esperado 1..6)."
            )
        if not 0 <= ctrl.cell_id <= 9999:
            raise ValueError(f"cell_id inválido na controladora '{ctrl.name}': {ctrl.cell_id} (esperado 0..9999).")
        if not 1 <= ctrl.channel_id <= 99:
            raise ValueError(
                f"channel_id inválido na controladora '{ctrl.name}': {ctrl.channel_id} (esperado 1..99)."
            )
        if not 10 <= ctrl.sample_count <= 4000:
            raise ValueError(
                f"sample_count inválido na controladora '{ctrl.name}': {ctrl.sample_count} (esperado 10..4000)."
            )
        if not 0.0 <= ctrl.nok_probability <= 1.0:
            raise ValueError(
                f"nok_probability inválido na controladora '{ctrl.name}': {ctrl.nok_probability} (esperado 0.0..1.0)."
            )
        if not 0.0 <= ctrl.alarm_probability <= 1.0:
            raise ValueError(
                f"alarm_probability inválido na controladora '{ctrl.name}': {ctrl.alarm_probability} (esperado 0.0..1.0)."
            )

        stations = ctrl.resolved_stations()
        seen_station_ids: set[int] = set()
        for station in stations:
            if not 1 <= station.station_id <= 99:
                raise ValueError(
                    f"station_id inválido na controladora '{ctrl.name}': {station.station_id} (esperado 1..99)."
                )
            if station.station_id in seen_station_ids:
                raise ValueError(
                    f"station_id duplicado ({station.station_id}) na controladora '{ctrl.name}'."
                )
            seen_station_ids.add(station.station_id)

            if not 0 <= station.cell_id <= 9999:
                raise ValueError(
                    f"cell_id inválido na estação {station.station_id} de '{ctrl.name}': {station.cell_id} (0..9999)."
                )

            seen_spindle_ids: set[int] = set()
            for spindle in station.spindles:
                if not 1 <= spindle.spindle_id <= 99:
                    raise ValueError(
                        f"spindle_id inválido na estação {station.station_id} de '{ctrl.name}': "
                        f"{spindle.spindle_id} (esperado 1..99)."
                    )
                if spindle.spindle_id in seen_spindle_ids:
                    raise ValueError(
                        f"spindle_id duplicado ({spindle.spindle_id}) na estação {station.station_id} de '{ctrl.name}'."
                    )
                seen_spindle_ids.add(spindle.spindle_id)

                if not 1 <= spindle.channel_id <= 99:
                    raise ValueError(
                        f"channel_id inválido no spindle {spindle.spindle_id} da estação {station.station_id} "
                        f"de '{ctrl.name}': {spindle.channel_id} (esperado 1..99)."
                    )
                if not 10 <= spindle.sample_count <= 4000:
                    raise ValueError(
                        f"sample_count inválido no spindle {spindle.spindle_id} da estação {station.station_id}: "
                        f"{spindle.sample_count} (esperado 10..4000)."
                    )
                if not 0.0 <= spindle.nok_probability <= 1.0:
                    raise ValueError(
                        f"nok_probability inválido no spindle {spindle.spindle_id}: "
                        f"{spindle.nok_probability} (esperado 0.0..1.0)."
                    )
                if not 0.0 <= spindle.alarm_probability <= 1.0:
                    raise ValueError(
                        f"alarm_probability inválido no spindle {spindle.spindle_id}: "
                        f"{spindle.alarm_probability} (esperado 0.0..1.0)."
                    )


def _parse_raw_document(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix == ".json":
        return json.loads(text)
    if suffix in (".yaml", ".yml"):
        return yaml.safe_load(text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return yaml.safe_load(text)


def load_configs_from_file(path: Path) -> list[ControllerConfig]:
    """Carrega e valida configurações de controladoras a partir de arquivo YAML ou JSON."""
    raw = _parse_raw_document(path)
    global_defaults: dict[str, Any] = {}

    if isinstance(raw, dict):
        _check_unknown_keys(raw, _ROOT_ALLOWED_KEYS, "raiz")
        if "controllers" not in raw:
            raise ValueError("O arquivo de configuração deve conter a chave 'controllers'.")
        if "defaults" in raw and raw["defaults"] is not None:
            if not isinstance(raw["defaults"], dict):
                raise ValueError("A seção 'defaults' deve ser um objeto/dicionário.")
            _check_unknown_keys(raw["defaults"], _DEFAULTS_KEYS, "defaults")
            global_defaults = dict(raw["defaults"])
        items = raw["controllers"]
    else:
        items = raw

    if not isinstance(items, list) or not items:
        raise ValueError("O arquivo de configuração deve conter uma lista não vazia de controladoras.")

    configs = [
        _parse_controller(item, index=index, global_defaults=global_defaults)
        for index, item in enumerate(items, start=1)
    ]
    validate_controller_configs(configs)
    return configs


def load_configs_from_json(path: Path) -> list[ControllerConfig]:
    """Alias retrocompatível para carregamento de configurações em JSON ou YAML."""
    return load_configs_from_file(path)


def apply_cli_overrides(configs: list[ControllerConfig], overrides: dict[str, Any]) -> list[ControllerConfig]:
    """Sobrescreve configurações carregadas com flags explicitamente informadas via CLI."""
    if not overrides:
        return configs

    ports_override: list[int] | None = overrides.get("ports")
    base_port_override: int | None = overrides.get("port")
    if ports_override is not None and len(ports_override) != len(configs):
        raise ValueError(
            f"--ports informa {len(ports_override)} porta(s), mas o arquivo define {len(configs)} controladora(s)."
        )

    station_mode_override = (
        _parse_station_mode(overrides["station_mode"], "CLI --station-mode")
        if "station_mode" in overrides
        else None
    )

    updated: list[ControllerConfig] = []
    for idx, ctrl in enumerate(configs):
        ctrl_kwargs: dict[str, Any] = {}
        if "host" in overrides:
            ctrl_kwargs["host"] = str(overrides["host"])
        if ports_override is not None:
            ctrl_kwargs["port"] = int(ports_override[idx])
        elif base_port_override is not None:
            ctrl_kwargs["port"] = int(base_port_override) + idx

        for field_name in (
            "max_revision",
            "require_subscription",
            "auto_stream_delay_seconds",
            "send_traces",
            "send_operation_results",
            "send_multi_spindle_status",
            "send_multi_spindle_results",
            "result_interval_seconds",
            "result_jitter_seconds",
            "torque_target",
            "angle_target",
            "sample_count",
            "nok_probability",
            "alarm_probability",
        ):
            if field_name in overrides:
                ctrl_kwargs[field_name] = overrides[field_name]

        base_seed_override = overrides.get("seed")
        if "seed" in overrides:
            ctrl_kwargs["seed"] = (base_seed_override + idx) if base_seed_override is not None else None

        stations = ctrl.resolved_stations()
        new_stations: list[StationConfig] = []
        for st_idx, station in enumerate(stations, start=1):
            st_kwargs: dict[str, Any] = {}
            if station_mode_override is not None:
                st_kwargs["mode"] = station_mode_override
            if "result_interval_seconds" in overrides:
                st_kwargs["result_interval_seconds"] = float(overrides["result_interval_seconds"])
            if "result_jitter_seconds" in overrides:
                st_kwargs["result_jitter_seconds"] = float(overrides["result_jitter_seconds"])

            new_spindles: list[SpindleConfig] = []
            for sp_idx, spindle in enumerate(station.spindles, start=1):
                sp_kwargs: dict[str, Any] = {}
                for sp_field in (
                    "result_interval_seconds",
                    "result_jitter_seconds",
                    "torque_target",
                    "angle_target",
                    "sample_count",
                    "nok_probability",
                    "alarm_probability",
                ):
                    if sp_field in overrides:
                        sp_kwargs[sp_field] = overrides[sp_field]
                if "seed" in overrides:
                    ctrl_seed = ctrl_kwargs["seed"]
                    sp_kwargs["seed"] = _derive_seed(
                        ctrl_seed,
                        st_idx,
                        sp_idx,
                        sum(len(s.spindles) for s in stations),
                    )
                new_spindles.append(replace(spindle, **sp_kwargs) if sp_kwargs else spindle)

            st_kwargs["spindles"] = tuple(new_spindles)
            new_stations.append(replace(station, **st_kwargs))

        ctrl_kwargs["stations"] = tuple(new_stations)
        updated.append(replace(ctrl, **ctrl_kwargs))

    validate_controller_configs(updated)
    return updated
