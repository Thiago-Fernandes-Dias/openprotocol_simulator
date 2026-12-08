"""Gerador de resultados aleatórios de aperto (torque, ângulo, curvas e alarmes)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
import random
from typing import Callable


@dataclass(frozen=True, slots=True)
class TighteningResult:
    """Resultado completo de um ciclo de aperto simulado com medições e curvas de torque e ângulo."""

    tightening_id: int
    timestamp: datetime
    pset_change_date: datetime
    cell_id: int
    channel_id: int
    controller_name: str
    vin: str
    job_id: int
    parameter_set_id: int
    batch_size: int
    batch_counter: int
    batch_status: int
    tightening_status: int
    torque_status: int
    angle_status: int
    torque_min_limit: float
    torque_max_limit: float
    torque_target: float
    final_torque: float
    angle_min_limit: float
    angle_max_limit: float
    angle_target: float
    final_angle: float
    torque_samples: tuple[int, ...]
    angle_samples: tuple[int, ...]
    torque_coefficient_division: int
    angle_coefficient_division: int
    sample_time_ms: int
    station_id: int = 1
    station_name: str = "Station 1"
    spindle_id: int = 1
    tool_serial_number: str = "SIMTOOL0001"
    sync_tightening_id: int | None = None


@dataclass(frozen=True, slots=True)
class MultiSpindleCycleResult:
    """Resultado consolidado de um ciclo multi-spindle de uma estação."""

    station_id: int
    station_name: str
    cell_id: int
    sync_tightening_id: int
    timestamp: datetime
    pset_change_date: datetime
    vin: str
    job_id: int
    parameter_set_id: int
    batch_size: int
    batch_counter: int
    batch_status: int
    sync_overall_status: int
    spindle_results: tuple[TighteningResult, ...]


@dataclass(frozen=True, slots=True)
class TraceCurveData:
    """Curva de traço sintética pronta para serialização no MID 0900."""

    trace_type: int
    unit_id: int
    coefficient_division: int
    samples: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class AlarmEvent:
    """Evento de alarme simulado para emissão via MID 0071."""

    error_code: str
    alarm_text: str
    controller_ready: bool
    tool_ready: bool
    timestamp: datetime


_ALARM_CATALOG: tuple[tuple[str, str], ...] = (
    ("E102", "Rundown angle exceeded threshold"),
    ("E204", "Torque transducer offset warning"),
    ("E311", "Tool temperature high warning"),
    ("E404", "Tightening NOK consecutive limit"),
    ("E510", "Batch incomplete timeout"),
)


class RandomTighteningGenerator:
    """Gera ciclos de aperto aleatórios coerentes com curvas físicas de torque e ângulo."""

    def __init__(
        self,
        *,
        cell_id: int = 1,
        channel_id: int = 1,
        controller_name: str = "PythonPF6000",
        torque_target: float = 25.0,
        torque_tolerance_ratio: float = 0.15,
        angle_target: float = 120.0,
        angle_tolerance_ratio: float = 0.25,
        batch_size: int = 10,
        sample_count: int = 100,
        sample_time_ms: int = 1,
        nok_probability: float = 0.15,
        seed: int | None = None,
        station_id: int | None = None,
        station_name: str | None = None,
        spindle_id: int | None = None,
        tool_serial_number: str = "SIMTOOL0001",
        id_allocator: Callable[[], int] | None = None,
    ) -> None:
        self._cell_id = cell_id
        self._channel_id = channel_id
        self._station_id = station_id if station_id is not None else max(1, min(99, cell_id))
        self._station_name = station_name or f"Station {cell_id}"
        self._spindle_id = spindle_id if spindle_id is not None else max(1, min(99, channel_id))
        self._tool_serial_number = tool_serial_number
        self._controller_name = controller_name
        self._torque_target = max(1.0, torque_target)
        self._torque_tolerance_ratio = max(0.05, torque_tolerance_ratio)
        self._angle_target = max(10.0, angle_target)
        self._angle_tolerance_ratio = max(0.05, angle_tolerance_ratio)
        self._batch_size = max(1, batch_size)
        self._sample_count = max(10, min(4000, sample_count))
        self._sample_time_ms = max(1, sample_time_ms)
        self._nok_probability = max(0.0, min(1.0, nok_probability))
        self._rng = random.Random(seed)
        self._id_allocator = id_allocator
        self._tightening_id = self._rng.randint(1000, 9999)
        self._batch_counter = 0
        self._pset_change_date = datetime.now()
        self._vin_prefix = f"CH{self._station_id:02d}{self._spindle_id:02d}{cell_id:02d}{channel_id:02d}"

    def next_result(
        self,
        *,
        timestamp: datetime | None = None,
        vin: str | None = None,
        job_id: int | None = None,
        parameter_set_id: int | None = None,
        batch_counter: int | None = None,
        batch_status: int | None = None,
        sync_tightening_id: int | None = None,
    ) -> TighteningResult:
        """Gera o próximo resultado aleatório de aperto incluindo curvas de torque e ângulo."""
        if self._id_allocator is not None:
            tightening_id = self._id_allocator()
            self._tightening_id = tightening_id
        else:
            self._tightening_id += 1
            tightening_id = self._tightening_id

        now = timestamp or datetime.now()

        effective_pset_id = parameter_set_id if parameter_set_id is not None else self._rng.randint(1, 5)
        effective_job_id = job_id if job_id is not None else self._rng.randint(1, 3)

        torque_target = round(self._torque_target * self._rng.uniform(0.9, 1.1), 2)
        torque_min = round(torque_target * (1.0 - self._torque_tolerance_ratio), 2)
        torque_max = round(torque_target * (1.0 + self._torque_tolerance_ratio), 2)

        angle_target = round(self._angle_target * self._rng.uniform(0.9, 1.1), 1)
        angle_min = round(angle_target * (1.0 - self._angle_tolerance_ratio), 1)
        angle_max = round(angle_target * (1.0 + self._angle_tolerance_ratio), 1)

        is_nok = self._rng.random() < self._nok_probability
        if not is_nok:
            final_torque = round(self._rng.uniform(torque_min + 0.1, torque_max - 0.1), 2)
            final_angle = round(self._rng.uniform(angle_min + 1.0, angle_max - 1.0), 1)
        else:
            failure_mode = self._rng.choice(("low_torque", "high_torque", "low_angle", "high_angle"))
            if failure_mode == "low_torque":
                final_torque = round(torque_min * self._rng.uniform(0.55, 0.92), 2)
                final_angle = round(self._rng.uniform(angle_min, angle_max), 1)
            elif failure_mode == "high_torque":
                final_torque = round(torque_max * self._rng.uniform(1.06, 1.30), 2)
                final_angle = round(self._rng.uniform(angle_min, angle_max), 1)
            elif failure_mode == "low_angle":
                final_torque = round(self._rng.uniform(torque_min, torque_max), 2)
                final_angle = round(angle_min * self._rng.uniform(0.45, 0.90), 1)
            else:
                final_torque = round(self._rng.uniform(torque_min, torque_max), 2)
                final_angle = round(angle_max * self._rng.uniform(1.06, 1.35), 1)

        torque_status = _evaluate_status(final_torque, torque_min, torque_max)
        angle_status = _evaluate_status(final_angle, angle_min, angle_max)
        tightening_status = 1 if (torque_status == 1 and angle_status == 1) else 0

        if batch_counter is not None:
            effective_batch_counter = batch_counter
        else:
            if tightening_status == 1:
                self._batch_counter += 1
                if self._batch_counter > self._batch_size:
                    self._batch_counter = 1
            effective_batch_counter = self._batch_counter

        effective_batch_status = (
            batch_status
            if batch_status is not None
            else (1 if tightening_status == 1 else 0)
        )

        effective_vin = vin if vin is not None else f"{self._vin_prefix}{tightening_id:08d}"
        torque_coeff = 100
        angle_coeff = 10
        torque_samples, angle_samples = self._generate_curves(
            final_torque=final_torque,
            final_angle=final_angle,
            torque_coeff=torque_coeff,
            angle_coeff=angle_coeff,
        )

        return TighteningResult(
            tightening_id=tightening_id,
            timestamp=now,
            pset_change_date=self._pset_change_date,
            cell_id=self._cell_id,
            channel_id=self._channel_id,
            controller_name=self._controller_name,
            vin=effective_vin,
            job_id=effective_job_id,
            parameter_set_id=effective_pset_id,
            batch_size=self._batch_size,
            batch_counter=effective_batch_counter,
            batch_status=effective_batch_status,
            tightening_status=tightening_status,
            torque_status=torque_status,
            angle_status=angle_status,
            torque_min_limit=torque_min,
            torque_max_limit=torque_max,
            torque_target=torque_target,
            final_torque=final_torque,
            angle_min_limit=angle_min,
            angle_max_limit=angle_max,
            angle_target=angle_target,
            final_angle=final_angle,
            torque_samples=torque_samples,
            angle_samples=angle_samples,
            torque_coefficient_division=torque_coeff,
            angle_coefficient_division=angle_coeff,
            sample_time_ms=self._sample_time_ms,
            station_id=self._station_id,
            station_name=self._station_name,
            spindle_id=self._spindle_id,
            tool_serial_number=self._tool_serial_number,
            sync_tightening_id=sync_tightening_id,
        )

    def next_alarm(self) -> AlarmEvent:
        """Gera um evento aleatório de alarme."""
        code, text = self._rng.choice(_ALARM_CATALOG)
        return AlarmEvent(
            error_code=code,
            alarm_text=text,
            controller_ready=True,
            tool_ready=True,
            timestamp=datetime.now(),
        )

    def _generate_curves(
        self,
        *,
        final_torque: float,
        final_angle: float,
        torque_coeff: int,
        angle_coeff: int,
    ) -> tuple[tuple[int, ...], tuple[int, ...]]:
        n = self._sample_count
        seating_idx = int(n * self._rng.uniform(0.50, 0.65))
        peak_idx = max(seating_idx + 2, n - max(2, n // 20))
        rundown_torque = final_torque * self._rng.uniform(0.06, 0.14)
        seating_angle = final_angle * self._rng.uniform(0.45, 0.65)

        torque_samples: list[int] = []
        angle_samples: list[int] = []

        for idx in range(n):
            if idx <= seating_idx:
                progress = idx / max(1, seating_idx)
                ripple = math.sin(progress * math.pi * 4.0) * rundown_torque * 0.15
                tq = max(0.0, rundown_torque * (0.2 + 0.8 * progress) + ripple + self._rng.gauss(0.0, 0.04))
                ang = seating_angle * progress
            elif idx <= peak_idx:
                progress = (idx - seating_idx) / max(1, peak_idx - seating_idx)
                tq = rundown_torque + (final_torque - rundown_torque) * (progress ** 1.45) + self._rng.gauss(0.0, 0.05)
                ang = seating_angle + (final_angle - seating_angle) * progress
            else:
                decay = (idx - peak_idx) / max(1, n - 1 - peak_idx)
                tq = final_torque * (1.0 - 0.08 * decay)
                ang = final_angle

            torque_raw = max(-32768, min(32767, round(tq * torque_coeff)))
            angle_raw = max(-32768, min(32767, round(ang * angle_coeff)))
            torque_samples.append(torque_raw)
            angle_samples.append(angle_raw)

        return tuple(torque_samples), tuple(angle_samples)


def generate_trace_curve(result: TighteningResult, trace_type: int) -> TraceCurveData:
    """Gera amostras sintéticas coerentes para qualquer TraceType Open Protocol (1 a 6)."""
    if trace_type == 1:
        return TraceCurveData(
            trace_type=1,
            unit_id=3,
            coefficient_division=result.angle_coefficient_division,
            samples=result.angle_samples,
        )

    if trace_type == 2:
        return TraceCurveData(
            trace_type=2,
            unit_id=1,
            coefficient_division=result.torque_coefficient_division,
            samples=result.torque_samples,
        )

    torque_coeff = max(1, result.torque_coefficient_division)
    angle_coeff = max(1, result.angle_coefficient_division)

    if trace_type == 3:
        sample_count = len(result.torque_samples)
        decay_scale = max(1.0, sample_count * 0.12)
        samples = tuple(
            _clamp_int16(
                (1.8 * math.exp(-index / decay_scale) + 0.35 * max(0.0, tq_raw / torque_coeff) + 0.4) * 100
            )
            for index, tq_raw in enumerate(result.torque_samples)
        )
        return TraceCurveData(
            trace_type=3,
            unit_id=100,
            coefficient_division=100,
            samples=samples,
        )

    if trace_type == 4:
        gradient_samples: list[int] = []
        for index in range(len(result.torque_samples)):
            if index == 0:
                gradient_samples.append(0)
                continue
            delta_torque = (result.torque_samples[index] - result.torque_samples[index - 1]) / torque_coeff
            delta_angle = (result.angle_samples[index] - result.angle_samples[index - 1]) / angle_coeff
            gradient = 0.0 if abs(delta_angle) < 1e-3 else (delta_torque / delta_angle)
            gradient_samples.append(_clamp_int16(gradient * 100))
        return TraceCurveData(
            trace_type=4,
            unit_id=1,
            coefficient_division=100,
            samples=tuple(gradient_samples),
        )

    if trace_type == 5:
        stroke_samples: list[int] = []
        last_stroke = 0
        for ang_raw in result.angle_samples:
            ang_deg = max(0.0, ang_raw / angle_coeff)
            raw_stroke = _clamp_int16(((ang_deg / 360.0) * 1.5) * 100)
            last_stroke = max(last_stroke, raw_stroke)
            stroke_samples.append(last_stroke)
        return TraceCurveData(
            trace_type=5,
            unit_id=30,
            coefficient_division=100,
            samples=tuple(stroke_samples),
        )

    if trace_type == 6:
        seating_threshold = max(0.5, result.final_torque * 0.15)
        samples = tuple(
            _clamp_int16(max(0.0, max(0.0, tq_raw / torque_coeff) - seating_threshold) * 0.45 * 100)
            for tq_raw in result.torque_samples
        )
        return TraceCurveData(
            trace_type=6,
            unit_id=20,
            coefficient_division=100,
            samples=samples,
        )

    raise ValueError(f"TraceType não suportado: {trace_type}. Esperado valor entre 1 e 6.")


def _clamp_int16(value: float | int) -> int:
    return max(-32768, min(32767, round(value)))


def _evaluate_status(value: float, minimum: float, maximum: float) -> int:
    if value < minimum:
        return 0
    if value > maximum:
        return 2
    return 1
