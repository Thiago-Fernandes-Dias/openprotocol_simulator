"""Servidor TCP assíncrono que simula controladoras Open Protocol 2.8.0."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import logging
import random
from typing import Awaitable, Callable

if __package__:
    from .config import ControllerConfig, SpindleConfig, StationConfig, StationMode
    from .generator import (
        MultiSpindleCycleResult,
        RandomTighteningGenerator,
        TighteningResult,
        generate_trace_curve,
    )
    from .protocol import (
        MultiSpindleEntry,
        OpenProtocolFrame,
        build_mid0002,
        build_mid0004,
        build_mid0005,
        build_mid0041,
        build_mid0061,
        build_mid0065,
        build_mid0071,
        build_mid0091,
        build_mid0101,
        build_mid0900,
        build_mid0901,
        build_mid1201,
        build_mid1202,
        build_mid9999,
        extract_frames,
    )
else:
    from config import ControllerConfig, SpindleConfig, StationConfig, StationMode
    from generator import (
        MultiSpindleCycleResult,
        RandomTighteningGenerator,
        TighteningResult,
        generate_trace_curve,
    )
    from protocol import (
        MultiSpindleEntry,
        OpenProtocolFrame,
        build_mid0002,
        build_mid0004,
        build_mid0005,
        build_mid0041,
        build_mid0061,
        build_mid0065,
        build_mid0071,
        build_mid0091,
        build_mid0101,
        build_mid0900,
        build_mid0901,
        build_mid1201,
        build_mid1202,
        build_mid9999,
        extract_frames,
    )


@dataclass(slots=True)
class _SpindleRuntime:
    station: StationConfig
    config: SpindleConfig
    generator: RandomTighteningGenerator
    rng: random.Random
    latest_result: TighteningResult | None = None
    total_tightenings: int = 1000


@dataclass(slots=True)
class _StationRuntime:
    config: StationConfig
    spindles: dict[int, _SpindleRuntime]
    rng: random.Random
    sync_tightening_id: int = 0
    batch_counter: int = 0

    def next_sync_tightening_id(self) -> int:
        self.sync_tightening_id = (self.sync_tightening_id % 65535) + 1
        return self.sync_tightening_id


@dataclass(slots=True)
class _SpindleSessionState:
    tool_enabled: bool = True
    results_subscribed: bool = False
    results_revision: int = 1
    results_no_ack: bool = False
    alarms_subscribed: bool = False
    alarms_revision: int = 1
    alarms_no_ack: bool = False
    trace_plot_params_subscribed: bool = False
    traces_subscribed: bool = False
    trace_revision: int = 1
    trace_no_ack: bool = False
    trace_types: list[int] = field(default_factory=lambda: [1, 2])
    operation_subscribed: bool = False
    operation_revision: int = 1
    operation_no_ack: bool = False
    operation_send_objects: bool = True

    def has_any_stream_subscription(self) -> bool:
        return (
            self.results_subscribed
            or self.traces_subscribed
            or self.trace_plot_params_subscribed
            or self.operation_subscribed
        )


@dataclass(slots=True)
class _StationSessionState:
    multi_spindle_status_subscribed: bool = False
    multi_spindle_status_revision: int = 1
    multi_spindle_status_no_ack: bool = False
    multi_spindle_result_subscribed: bool = False
    multi_spindle_result_revision: int = 1
    multi_spindle_result_no_ack: bool = False

    def has_any_multi_subscription(self) -> bool:
        return self.multi_spindle_status_subscribed or self.multi_spindle_result_subscribed


@dataclass(slots=True)
class _SessionState:
    stations: dict[int, _StationSessionState]
    spindles: dict[tuple[int, int], _SpindleSessionState]
    handshake_completed: bool = False
    negotiated_revision: int = 1
    controller_time: str | None = None
    sequence_number: int = 0
    explicit_subscription_received: bool = False

    def next_sequence_number(self) -> int:
        self.sequence_number = (self.sequence_number % 99) + 1
        return self.sequence_number


SendFramesFn = Callable[[list[bytes]], Awaitable[None]]


class SimulatedController:
    """Controladora Open Protocol simulada com múltiplas estações e spindles via TCP."""

    def __init__(self, config: ControllerConfig, *, logger: logging.Logger | None = None) -> None:
        self.config = config
        self._logger = logger or logging.getLogger(f"openprotocol_simulator.{config.name}")
        self._rng = random.Random(config.seed)
        self._tightening_id_seq = self._rng.randint(1000, 9999)

        resolved_stations = config.resolved_stations()
        self._stations: dict[int, _StationRuntime] = {}
        for station_cfg in resolved_stations:
            spindle_map: dict[int, _SpindleRuntime] = {}
            for spindle_cfg in station_cfg.spindles:
                effective_seed = spindle_cfg.seed if spindle_cfg.seed is not None else config.seed
                generator = RandomTighteningGenerator(
                    cell_id=station_cfg.cell_id,
                    channel_id=spindle_cfg.channel_id,
                    controller_name=config.name,
                    torque_target=spindle_cfg.torque_target,
                    torque_tolerance_ratio=spindle_cfg.torque_tolerance_ratio,
                    angle_target=spindle_cfg.angle_target,
                    angle_tolerance_ratio=spindle_cfg.angle_tolerance_ratio,
                    batch_size=spindle_cfg.batch_size,
                    sample_count=spindle_cfg.sample_count,
                    sample_time_ms=spindle_cfg.sample_time_ms,
                    nok_probability=spindle_cfg.nok_probability,
                    seed=effective_seed,
                    station_id=station_cfg.station_id,
                    station_name=station_cfg.name,
                    spindle_id=spindle_cfg.spindle_id,
                    tool_serial_number=spindle_cfg.tool_serial_number,
                    id_allocator=self._next_tightening_id,
                )
                spindle_map[spindle_cfg.spindle_id] = _SpindleRuntime(
                    station=station_cfg,
                    config=spindle_cfg,
                    generator=generator,
                    rng=random.Random(effective_seed),
                )
            station_seed = (config.seed + station_cfg.station_id * 17) if config.seed is not None else None
            self._stations[station_cfg.station_id] = _StationRuntime(
                config=station_cfg,
                spindles=spindle_map,
                rng=random.Random(station_seed),
            )

        self._primary_station = next(iter(self._stations.values()))
        self._primary_spindle = next(iter(self._primary_station.spindles.values()))

        self._history: deque[TighteningResult] = deque(maxlen=max(10, config.history_capacity))
        self._history_by_id: dict[int, TighteningResult] = {}
        self._server: asyncio.Server | None = None
        self._client_tasks: set[asyncio.Task[None]] = set()
        self._bound_port: int = config.port

    def _next_tightening_id(self) -> int:
        self._tightening_id_seq += 1
        return self._tightening_id_seq

    @property
    def bound_port(self) -> int:
        """Porta TCP efetivamente vinculada após inicialização do servidor."""
        return self._bound_port

    async def start(self) -> None:
        """Inicia o servidor TCP da controladora simulada."""
        self._server = await asyncio.start_server(
            self._handle_client,
            host=self.config.host,
            port=self.config.port,
        )
        sockets = self._server.sockets
        if sockets:
            self._bound_port = int(sockets[0].getsockname()[1])

        total_spindles = sum(len(station.spindles) for station in self._stations.values())
        self._logger.info(
            "[%s] Controladora Open Protocol ouvindo em %s:%d (Stations=%d, Spindles=%d, MaxRev=%d)",
            self.config.name,
            self.config.host,
            self._bound_port,
            len(self._stations),
            total_spindles,
            self.config.max_revision,
        )

    async def serve_forever(self) -> None:
        """Mantém o servidor em execução até cancelamento."""
        if self._server is None:
            await self.start()
        assert self._server is not None
        async with self._server:
            await self._server.serve_forever()

    async def stop(self) -> None:
        """Encerra o servidor TCP e todas as sessões de clientes ativas."""
        for task in list(self._client_tasks):
            task.cancel()
        if self._client_tasks:
            await asyncio.gather(*self._client_tasks, return_exceptions=True)

        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

        self._logger.info("[%s] Servidor encerrado.", self.config.name)

    def _new_session_state(self) -> _SessionState:
        stations_state = {
            station_id: _StationSessionState() for station_id in self._stations
        }
        spindles_state = {
            (station_id, spindle_id): _SpindleSessionState()
            for station_id, station in self._stations.items()
            for spindle_id in station.spindles
        }
        return _SessionState(stations=stations_state, spindles=spindles_state)

    def _resolve_target_stations(self, station_id: int) -> list[_StationRuntime]:
        if station_id == 0:
            return list(self._stations.values())
        station = self._stations.get(station_id)
        return [station] if station is not None else []

    def _resolve_target_spindles(self, station_id: int, spindle_id: int) -> list[_SpindleRuntime]:
        target_stations = self._resolve_target_stations(station_id)
        if not target_stations:
            return []
        targets: list[_SpindleRuntime] = []
        for station in target_stations:
            if spindle_id == 0:
                targets.extend(station.spindles.values())
            else:
                spindle = station.spindles.get(spindle_id)
                if spindle is not None:
                    targets.append(spindle)
        return targets

    def _reply_station_spindle(self, station_id: int, spindle_id: int) -> tuple[int, int]:
        hdr_station = station_id if station_id in self._stations else self._primary_station.config.station_id
        if spindle_id > 0:
            station = self._stations[hdr_station]
            if spindle_id in station.spindles:
                return hdr_station, spindle_id
        return hdr_station, self._primary_spindle.config.spindle_id

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        current_task = asyncio.current_task()
        if current_task is not None:
            self._client_tasks.add(current_task)

        peer = writer.get_extra_info("peername")
        self._logger.info("[%s] Conexão TCP recebida de %s", self.config.name, peer)

        session = self._new_session_state()
        write_lock = asyncio.Lock()
        stop_event = asyncio.Event()
        wake_events: dict[tuple[int, int | None], asyncio.Event] = {}
        for station in self._stations.values():
            if station.config.mode == StationMode.SYNCHRONIZED:
                wake_events[(station.config.station_id, None)] = asyncio.Event()
            else:
                for spindle_id in station.spindles:
                    wake_events[(station.config.station_id, spindle_id)] = asyncio.Event()

        buffer = bytearray()

        async def send_frames(frames: list[bytes]) -> None:
            if not frames:
                return
            payload = b"".join(frames)
            async with write_lock:
                if writer.is_closing():
                    return
                writer.write(payload)
                await writer.drain()

        def notify_loops(station_ids: set[int] | None = None) -> None:
            for (st_id, _), event in wake_events.items():
                if station_ids is None or st_id in station_ids:
                    event.set()

        async def auto_stream_watcher() -> None:
            if self.config.require_subscription:
                return
            await asyncio.sleep(max(0.0, self.config.auto_stream_delay_seconds))
            if stop_event.is_set() or not session.handshake_completed:
                return
            if not session.explicit_subscription_received:
                for spindle_state in session.spindles.values():
                    spindle_state.results_subscribed = True
                    if self.config.send_traces:
                        spindle_state.traces_subscribed = True
                        spindle_state.trace_types = [1, 2]
                    if self.config.send_operation_results:
                        spindle_state.operation_subscribed = True

                for station_state in session.stations.values():
                    if self.config.send_multi_spindle_status:
                        station_state.multi_spindle_status_subscribed = True
                    if self.config.send_multi_spindle_results:
                        station_state.multi_spindle_result_subscribed = True

                self._logger.info(
                    "[%s] Nenhuma subscrição recebida de %s; iniciando auto-stream em %d estação(ões).",
                    self.config.name,
                    peer,
                    len(self._stations),
                )
                notify_loops()

        auto_task: asyncio.Task[None] | None = None
        stream_tasks: list[asyncio.Task[None]] = []
        for station in self._stations.values():
            if station.config.mode == StationMode.SYNCHRONIZED:
                stream_tasks.append(
                    asyncio.create_task(
                        self._stream_synchronized_station_loop(
                            station,
                            session,
                            send_frames,
                            stop_event,
                            wake_events[(station.config.station_id, None)],
                            peer,
                        )
                    )
                )
            else:
                for spindle in station.spindles.values():
                    stream_tasks.append(
                        asyncio.create_task(
                            self._stream_independent_spindle_loop(
                                station,
                                spindle,
                                session,
                                send_frames,
                                stop_event,
                                wake_events[(station.config.station_id, spindle.config.spindle_id)],
                                peer,
                            )
                        )
                    )

        try:
            while not stop_event.is_set():
                chunk = await reader.read(4096)
                if not chunk:
                    self._logger.info("[%s] Cliente %s desconectou.", self.config.name, peer)
                    break

                buffer.extend(chunk)
                frames, errors = extract_frames(buffer)
                for err in errors:
                    self._logger.warning("[%s] Frame inválido de %s: %s", self.config.name, peer, err)

                for frame in frames:
                    should_close, start_auto = await self._process_frame(
                        frame,
                        session,
                        send_frames,
                        notify_loops,
                        peer,
                    )
                    if start_auto and auto_task is None:
                        auto_task = asyncio.create_task(auto_stream_watcher())
                    if should_close:
                        stop_event.set()
                        break
        except asyncio.CancelledError:
            raise
        except (ConnectionResetError, BrokenPipeError, OSError) as exc:
            self._logger.warning("[%s] Erro de rede com %s: %s", self.config.name, peer, exc)
        finally:
            stop_event.set()
            notify_loops()
            if auto_task is not None:
                auto_task.cancel()
            for task in stream_tasks:
                task.cancel()
            await asyncio.gather(
                *(t for t in (auto_task, *stream_tasks) if t is not None),
                return_exceptions=True,
            )
            if not writer.is_closing():
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass
            if current_task is not None:
                self._client_tasks.discard(current_task)

    async def _process_frame(
        self,
        frame: OpenProtocolFrame,
        session: _SessionState,
        send_frames: SendFramesFn,
        notify_loops: Callable[[set[int] | None], None],
        peer: object,
    ) -> tuple[bool, bool]:
        mid = frame.header.mid
        rev = frame.header.revision
        no_ack = frame.header.no_ack_flag == "1"
        req_station = frame.header.station_id
        req_spindle = frame.header.spindle_id

        self._logger.debug(
            "[%s] <- MID %04d Rev %d (Station=%d, Spindle=%d) de %s",
            self.config.name,
            mid,
            rev,
            req_station,
            req_spindle,
            peer,
        )

        if mid == 1:
            if rev > self.config.max_revision:
                self._logger.info(
                    "[%s] MID 0001 Rev %d não suportada (máx=%d); respondendo MID 0004 erro 97.",
                    self.config.name,
                    rev,
                    self.config.max_revision,
                )
                await send_frames(
                    [
                        build_mid0004(
                            1,
                            97,
                            station_id=self._primary_station.config.station_id,
                            spindle_id=self._primary_spindle.config.spindle_id,
                        )
                    ]
                )
                return False, False

            station = self._stations.get(req_station, self._primary_station)
            spindle = (
                station.spindles.get(req_spindle)
                if req_spindle > 0
                else next(iter(station.spindles.values()))
            ) or self._primary_spindle

            session.handshake_completed = True
            session.negotiated_revision = rev
            response = build_mid0002(
                revision=rev,
                cell_id=station.config.cell_id,
                channel_id=spindle.config.channel_id,
                controller_name=self.config.name,
                serial_number=self.config.serial_number,
                station_id=station.config.station_id,
                station_name=station.config.name,
                spindle_id=spindle.config.spindle_id,
            )
            await send_frames([response])
            self._logger.info("[%s] Handshake concluído com %s (MID 0002 Rev %d).", self.config.name, peer, rev)
            return False, True

        if mid == 3:
            self._logger.info("[%s] MID 0003 Communication Stop recebido de %s.", self.config.name, peer)
            return True, False

        if not session.handshake_completed:
            if not no_ack:
                await send_frames(
                    [
                        build_mid0004(
                            mid,
                            96,
                            station_id=self._primary_station.config.station_id,
                            spindle_id=self._primary_spindle.config.spindle_id,
                        )
                    ]
                )
            return False, False

        if mid == 40:
            targets = self._resolve_target_spindles(req_station, req_spindle)
            if not targets:
                if not no_ack:
                    st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                    await send_frames([build_mid0004(40, 1, station_id=st_id, spindle_id=sp_id)])
                return False, False

            target_spindle = targets[0]
            reply = build_mid0041(
                revision=min(max(1, rev), 5),
                tool_serial_number=target_spindle.config.tool_serial_number,
                number_of_tightenings=target_spindle.total_tightenings,
                controller_serial_number=self.config.serial_number,
                tool_model=target_spindle.config.tool_model,
                station_id=target_spindle.station.station_id,
                spindle_id=target_spindle.config.spindle_id,
            )
            await send_frames([reply])
            return False, False

        if mid in (42, 43):
            targets = self._resolve_target_spindles(req_station, req_spindle)
            if not targets:
                if not no_ack:
                    st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                    await send_frames([build_mid0004(mid, 1, station_id=st_id, spindle_id=sp_id)])
                return False, False

            enabled = mid == 43
            affected_stations: set[int] = set()
            for target in targets:
                key = (target.station.station_id, target.config.spindle_id)
                session.spindles[key].tool_enabled = enabled
                affected_stations.add(target.station.station_id)
            if enabled:
                notify_loops(affected_stations)

            if not no_ack:
                st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                await send_frames([build_mid0005(mid, station_id=st_id, spindle_id=sp_id)])
            self._logger.info(
                "[%s] Ferramenta %s via MID %04d (Station=%d, Spindle=%d) para %s.",
                self.config.name,
                "habilitada" if enabled else "desabilitada",
                mid,
                req_station,
                req_spindle,
                peer,
            )
            return False, False

        if mid == 60:
            targets = self._resolve_target_spindles(req_station, req_spindle)
            if not targets:
                if not no_ack:
                    st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                    await send_frames([build_mid0004(60, 1, station_id=st_id, spindle_id=sp_id)])
                return False, False

            session.explicit_subscription_received = True
            effective_rev = rev if rev in (1, 2, 3, 4, 5, 6, 7, 999) else 1
            affected_stations = set()
            for target in targets:
                st_id = target.station.station_id
                sp_state = session.spindles[(st_id, target.config.spindle_id)]
                sp_state.results_subscribed = True
                sp_state.results_revision = effective_rev
                sp_state.results_no_ack = no_ack
                affected_stations.add(st_id)
            notify_loops(affected_stations)
            if not no_ack:
                st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                await send_frames([build_mid0005(60, station_id=st_id, spindle_id=sp_id)])
            return False, False

        if mid == 63:
            targets = self._resolve_target_spindles(req_station, req_spindle)
            if not targets:
                if not no_ack:
                    st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                    await send_frames([build_mid0004(63, 1, station_id=st_id, spindle_id=sp_id)])
                return False, False
            for target in targets:
                session.spindles[(target.station.station_id, target.config.spindle_id)].results_subscribed = False
            if not no_ack:
                st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                await send_frames([build_mid0005(63, station_id=st_id, spindle_id=sp_id)])
            return False, False

        if mid == 64:
            await self._handle_mid0064(frame, send_frames)
            return False, False

        if mid == 70:
            targets = self._resolve_target_spindles(req_station, req_spindle)
            if not targets:
                if not no_ack:
                    st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                    await send_frames([build_mid0004(70, 1, station_id=st_id, spindle_id=sp_id)])
                return False, False

            alarm_rev = 2 if rev >= 2 else 1
            for target in targets:
                sp_state = session.spindles[(target.station.station_id, target.config.spindle_id)]
                sp_state.alarms_subscribed = True
                sp_state.alarms_revision = alarm_rev
                sp_state.alarms_no_ack = no_ack
            if not no_ack:
                st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                await send_frames([build_mid0005(70, station_id=st_id, spindle_id=sp_id)])
            return False, False

        if mid == 73:
            targets = self._resolve_target_spindles(req_station, req_spindle)
            if not targets:
                if not no_ack:
                    st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                    await send_frames([build_mid0004(73, 1, station_id=st_id, spindle_id=sp_id)])
                return False, False
            for target in targets:
                session.spindles[(target.station.station_id, target.config.spindle_id)].alarms_subscribed = False
            if not no_ack:
                st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                await send_frames([build_mid0005(73, station_id=st_id, spindle_id=sp_id)])
            return False, False

        if mid == 90:
            target_stations = self._resolve_target_stations(req_station)
            if not target_stations:
                if not no_ack:
                    st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                    await send_frames([build_mid0004(90, 1, station_id=st_id, spindle_id=sp_id)])
                return False, False

            session.explicit_subscription_received = True
            affected_stations = set()
            for station in target_stations:
                st_state = session.stations[station.config.station_id]
                st_state.multi_spindle_status_subscribed = True
                st_state.multi_spindle_status_revision = 1
                st_state.multi_spindle_status_no_ack = no_ack
                affected_stations.add(station.config.station_id)
            notify_loops(affected_stations)
            if not no_ack:
                st_id, _ = self._reply_station_spindle(req_station, 0)
                await send_frames([build_mid0005(90, station_id=st_id, spindle_id=0)])
            return False, False

        if mid == 93:
            target_stations = self._resolve_target_stations(req_station)
            if not target_stations:
                if not no_ack:
                    st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                    await send_frames([build_mid0004(93, 1, station_id=st_id, spindle_id=sp_id)])
                return False, False
            for station in target_stations:
                session.stations[station.config.station_id].multi_spindle_status_subscribed = False
            if not no_ack:
                st_id, _ = self._reply_station_spindle(req_station, 0)
                await send_frames([build_mid0005(93, station_id=st_id, spindle_id=0)])
            return False, False

        if mid == 100:
            target_stations = self._resolve_target_stations(req_station)
            if not target_stations:
                if not no_ack:
                    st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                    await send_frames([build_mid0004(100, 1, station_id=st_id, spindle_id=sp_id)])
                return False, False

            session.explicit_subscription_received = True
            effective_rev = max(1, min(4, rev))
            affected_stations = set()
            for station in target_stations:
                st_state = session.stations[station.config.station_id]
                st_state.multi_spindle_result_subscribed = True
                st_state.multi_spindle_result_revision = effective_rev
                st_state.multi_spindle_result_no_ack = no_ack
                affected_stations.add(station.config.station_id)
            notify_loops(affected_stations)
            if not no_ack:
                st_id, _ = self._reply_station_spindle(req_station, 0)
                await send_frames([build_mid0005(100, station_id=st_id, spindle_id=0)])
            return False, False

        if mid == 103:
            target_stations = self._resolve_target_stations(req_station)
            if not target_stations:
                if not no_ack:
                    st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                    await send_frames([build_mid0004(103, 1, station_id=st_id, spindle_id=sp_id)])
                return False, False
            for station in target_stations:
                session.stations[station.config.station_id].multi_spindle_result_subscribed = False
            if not no_ack:
                st_id, _ = self._reply_station_spindle(req_station, 0)
                await send_frames([build_mid0005(103, station_id=st_id, spindle_id=0)])
            return False, False

        if mid == 8:
            await self._handle_mid0008(
                frame,
                no_ack,
                session,
                send_frames,
                notify_loops,
                peer,
            )
            return False, False

        if mid == 9:
            await self._handle_mid0009(frame, no_ack, session, send_frames)
            return False, False

        if mid in (5, 62, 72, 92, 102, 1203, 9997, 9998):
            self._logger.debug("[%s] ACK/Link MID %04d confirmado por %s.", self.config.name, mid, peer)
            return False, False

        if mid == 9999:
            await send_frames(
                [
                    build_mid9999(
                        station_id=self._primary_station.config.station_id,
                        spindle_id=self._primary_spindle.config.spindle_id,
                    )
                ]
            )
            return False, False

        if mid == 82:
            session.controller_time = frame.ascii_payload.strip() or None
            if not no_ack:
                st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
                await send_frames([build_mid0005(82, station_id=st_id, spindle_id=sp_id)])
            self._logger.info(
                "[%s] Relógio ajustado via MID 0082 (%s) para %s.",
                self.config.name,
                session.controller_time or "sem payload",
                peer,
            )
            return False, False

        if not no_ack:
            st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)
            await send_frames([build_mid0004(mid, 99, station_id=st_id, spindle_id=sp_id)])
        return False, False

    async def _handle_mid0008(
        self,
        frame: OpenProtocolFrame,
        no_ack: bool,
        session: _SessionState,
        send_frames: SendFramesFn,
        notify_loops: Callable[[set[int] | None], None],
        peer: object,
    ) -> None:
        payload = frame.ascii_payload
        req_station = frame.header.station_id
        req_spindle = frame.header.spindle_id
        st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)

        if len(payload) < 9:
            if not no_ack:
                await send_frames([build_mid0004(8, 1, station_id=st_id, spindle_id=sp_id)])
            return

        try:
            subscribed_mid = int(payload[0:4])
            subscribed_rev = int(payload[4:7])
            extra_len = int(payload[7:9])
            extra_data = payload[9 : 9 + extra_len]
        except ValueError:
            if not no_ack:
                await send_frames([build_mid0004(8, 1, station_id=st_id, spindle_id=sp_id)])
            return

        if subscribed_mid in (91, 101):
            target_stations = self._resolve_target_stations(req_station)
            if not target_stations:
                if not no_ack:
                    await send_frames([build_mid0004(8, 1, station_id=st_id, spindle_id=sp_id)])
                return
            session.explicit_subscription_received = True
            affected_stations = set()
            for station in target_stations:
                st_state = session.stations[station.config.station_id]
                if subscribed_mid == 91:
                    st_state.multi_spindle_status_subscribed = True
                    st_state.multi_spindle_status_revision = 1
                    st_state.multi_spindle_status_no_ack = no_ack
                else:
                    st_state.multi_spindle_result_subscribed = True
                    st_state.multi_spindle_result_revision = max(1, min(4, subscribed_rev))
                    st_state.multi_spindle_result_no_ack = no_ack
                affected_stations.add(station.config.station_id)
            notify_loops(affected_stations)
            if not no_ack:
                await send_frames([build_mid0005(subscribed_mid, station_id=st_id, spindle_id=0)])
            return

        targets = self._resolve_target_spindles(req_station, req_spindle)
        if not targets:
            if not no_ack:
                await send_frames([build_mid0004(8, 1, station_id=st_id, spindle_id=sp_id)])
            return

        if subscribed_mid == 900:
            if not self.config.send_traces:
                if not no_ack:
                    await send_frames([build_mid0004(8, 99, station_id=st_id, spindle_id=sp_id)])
                return

            requested_types = _parse_trace_types(extra_data)
            session.explicit_subscription_received = True
            affected_stations = set()
            for target in targets:
                sp_state = session.spindles[(target.station.station_id, target.config.spindle_id)]
                sp_state.trace_revision = max(1, subscribed_rev)
                sp_state.trace_no_ack = no_ack
                if sp_state.traces_subscribed:
                    merged_types = list(sp_state.trace_types)
                    for trace_type in requested_types:
                        if trace_type not in merged_types:
                            merged_types.append(trace_type)
                    sp_state.trace_types = merged_types
                else:
                    sp_state.trace_types = list(requested_types)
                sp_state.traces_subscribed = True
                affected_stations.add(target.station.station_id)

            if not no_ack:
                await send_frames([build_mid0005(900, station_id=st_id, spindle_id=sp_id)])
            notify_loops(affected_stations)
            self._logger.info(
                "[%s] Subscrição MID 0900 ativa (TraceTypes=%s, Station=%d, Spindle=%d) para %s.",
                self.config.name,
                requested_types,
                req_station,
                req_spindle,
                peer,
            )
            return

        if subscribed_mid == 901:
            if not self.config.send_traces:
                if not no_ack:
                    await send_frames([build_mid0004(8, 99, station_id=st_id, spindle_id=sp_id)])
                return

            session.explicit_subscription_received = True
            affected_stations = set()
            for target in targets:
                sp_state = session.spindles[(target.station.station_id, target.config.spindle_id)]
                sp_state.trace_plot_params_subscribed = True
                sp_state.trace_no_ack = no_ack
                affected_stations.add(target.station.station_id)
            if not no_ack:
                await send_frames([build_mid0005(901, station_id=st_id, spindle_id=sp_id)])
            notify_loops(affected_stations)
            self._logger.info("[%s] Subscrição MID 0901 ativa para %s.", self.config.name, peer)
            return

        if subscribed_mid == 1201:
            session.explicit_subscription_received = True
            send_objects = len(extra_data) < 31 or extra_data[30] == "1"
            affected_stations = set()
            for target in targets:
                sp_state = session.spindles[(target.station.station_id, target.config.spindle_id)]
                sp_state.operation_subscribed = True
                sp_state.operation_revision = max(1, subscribed_rev)
                sp_state.operation_no_ack = no_ack
                sp_state.operation_send_objects = send_objects
                affected_stations.add(target.station.station_id)
            if not no_ack:
                await send_frames([build_mid0005(1201, station_id=st_id, spindle_id=sp_id)])
            notify_loops(affected_stations)
            self._logger.info("[%s] Subscrição MID 1201 ativa para %s.", self.config.name, peer)
            return

        if not no_ack:
            await send_frames([build_mid0004(8, 99, station_id=st_id, spindle_id=sp_id)])

    async def _handle_mid0009(
        self,
        frame: OpenProtocolFrame,
        no_ack: bool,
        session: _SessionState,
        send_frames: SendFramesFn,
    ) -> None:
        payload = frame.ascii_payload
        req_station = frame.header.station_id
        req_spindle = frame.header.spindle_id
        st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)

        if len(payload) < 4:
            if not no_ack:
                await send_frames([build_mid0004(9, 1, station_id=st_id, spindle_id=sp_id)])
            return
        try:
            unsubscribed_mid = int(payload[0:4])
            if len(payload) >= 9:
                extra_len = int(payload[7:9])
                extra_data = payload[9 : 9 + extra_len]
            else:
                extra_data = ""
        except ValueError:
            if not no_ack:
                await send_frames([build_mid0004(9, 1, station_id=st_id, spindle_id=sp_id)])
            return

        if unsubscribed_mid in (91, 101):
            target_stations = self._resolve_target_stations(req_station)
            if not target_stations:
                if not no_ack:
                    await send_frames([build_mid0004(9, 1, station_id=st_id, spindle_id=sp_id)])
                return
            for station in target_stations:
                st_state = session.stations[station.config.station_id]
                if unsubscribed_mid == 91:
                    st_state.multi_spindle_status_subscribed = False
                else:
                    st_state.multi_spindle_result_subscribed = False
            if not no_ack:
                await send_frames([build_mid0005(unsubscribed_mid, station_id=st_id, spindle_id=0)])
            return

        targets = self._resolve_target_spindles(req_station, req_spindle)
        if not targets:
            if not no_ack:
                await send_frames([build_mid0004(9, 1, station_id=st_id, spindle_id=sp_id)])
            return

        if unsubscribed_mid == 900:
            to_remove = _parse_unsubscribe_trace_types(extra_data)
            for target in targets:
                sp_state = session.spindles[(target.station.station_id, target.config.spindle_id)]
                if to_remove is None:
                    sp_state.trace_types = []
                    sp_state.traces_subscribed = False
                else:
                    sp_state.trace_types = [t for t in sp_state.trace_types if t not in to_remove]
                    sp_state.traces_subscribed = bool(sp_state.trace_types)
        elif unsubscribed_mid == 901:
            for target in targets:
                session.spindles[(target.station.station_id, target.config.spindle_id)].trace_plot_params_subscribed = False
        elif unsubscribed_mid == 1201:
            for target in targets:
                session.spindles[(target.station.station_id, target.config.spindle_id)].operation_subscribed = False

        if not no_ack:
            await send_frames([build_mid0005(unsubscribed_mid, station_id=st_id, spindle_id=sp_id)])

    async def _handle_mid0064(self, frame: OpenProtocolFrame, send_frames: SendFramesFn) -> None:
        req_station = frame.header.station_id
        req_spindle = frame.header.spindle_id
        st_id, sp_id = self._reply_station_spindle(req_station, req_spindle)

        if len(frame.ascii_payload) < 10:
            await send_frames([build_mid0004(64, 1, station_id=st_id, spindle_id=sp_id)])
            return

        try:
            requested_id = int(frame.ascii_payload[0:10])
        except ValueError:
            await send_frames([build_mid0004(64, 1, station_id=st_id, spindle_id=sp_id)])
            return

        target: TighteningResult | None = None
        if requested_id == 0:
            for item in reversed(self._history):
                if (req_station == 0 or item.station_id == req_station) and (
                    req_spindle == 0 or item.spindle_id == req_spindle
                ):
                    target = item
                    break
        else:
            candidate = self._history_by_id.get(requested_id)
            if candidate is not None and (req_station == 0 or candidate.station_id == req_station) and (
                req_spindle == 0 or candidate.spindle_id == req_spindle
            ):
                target = candidate

        if target is None:
            await send_frames([build_mid0004(64, 4, station_id=st_id, spindle_id=sp_id)])
            return

        reply = build_mid0065(
            revision=frame.header.revision,
            tightening_id=target.tightening_id,
            vin=target.vin,
            job_id=target.job_id,
            parameter_set_id=target.parameter_set_id,
            batch_size=target.batch_size,
            batch_counter=target.batch_counter,
            tightening_status=target.tightening_status,
            torque_status=target.torque_status,
            angle_status=target.angle_status,
            final_torque=target.final_torque,
            final_angle=target.final_angle,
            timestamp=target.timestamp,
            batch_status=target.batch_status,
            tool_serial_number=target.tool_serial_number,
            station_id=target.station_id,
            station_name=target.station_name,
            channel_id=target.channel_id,
            spindle_id=target.spindle_id,
        )
        await send_frames([reply])

    def _build_spindle_cycle_frames(
        self,
        result: TighteningResult,
        spindle_state: _SpindleSessionState,
        spindle_runtime: _SpindleRuntime,
        session: _SessionState,
        *,
        include_operation_msgs: bool = True,
    ) -> list[bytes]:
        frames: list[bytes] = []

        if spindle_state.results_subscribed:
            frames.append(
                build_mid0061(
                    revision=spindle_state.results_revision,
                    cell_id=result.cell_id,
                    channel_id=result.channel_id,
                    controller_name=result.controller_name,
                    vin=result.vin,
                    job_id=result.job_id,
                    parameter_set_id=result.parameter_set_id,
                    batch_size=result.batch_size,
                    batch_counter=result.batch_counter,
                    tightening_status=result.tightening_status,
                    torque_status=result.torque_status,
                    angle_status=result.angle_status,
                    torque_min_limit=result.torque_min_limit,
                    torque_max_limit=result.torque_max_limit,
                    torque_target=result.torque_target,
                    final_torque=result.final_torque,
                    angle_min_limit=result.angle_min_limit,
                    angle_max_limit=result.angle_max_limit,
                    angle_target=result.angle_target,
                    final_angle=result.final_angle,
                    timestamp=result.timestamp,
                    pset_change_date=result.pset_change_date,
                    batch_status=result.batch_status,
                    tightening_id=result.tightening_id,
                    tool_serial_number=result.tool_serial_number,
                    no_ack=spindle_state.results_no_ack,
                    sequence_number=session.next_sequence_number(),
                    station_id=result.station_id,
                    spindle_id=result.spindle_id,
                )
            )

        if (spindle_state.traces_subscribed or spindle_state.trace_plot_params_subscribed) and self.config.send_traces:
            frames.append(
                build_mid0901(
                    result_data_identifier=result.tightening_id,
                    timestamp=result.timestamp,
                    torque_min_limit=result.torque_min_limit,
                    torque_max_limit=result.torque_max_limit,
                    angle_min_limit=result.angle_min_limit,
                    angle_max_limit=result.angle_max_limit,
                    station_id=result.station_id,
                    spindle_id=result.spindle_id,
                    no_ack=spindle_state.trace_no_ack,
                )
            )

        if spindle_state.traces_subscribed and self.config.send_traces:
            for trace_type in spindle_state.trace_types:
                curve = generate_trace_curve(result, trace_type)
                frames.append(
                    build_mid0900(
                        result_data_identifier=result.tightening_id,
                        timestamp=result.timestamp,
                        trace_type=curve.trace_type,
                        samples=curve.samples,
                        sample_time_ms=result.sample_time_ms,
                        coefficient_division=curve.coefficient_division,
                        unit_id=curve.unit_id,
                        revision=spindle_state.trace_revision,
                        station_id=result.station_id,
                        spindle_id=result.spindle_id,
                        no_ack=spindle_state.trace_no_ack,
                    )
                )

        if include_operation_msgs and spindle_state.operation_subscribed:
            total_msgs = 2 if spindle_state.operation_send_objects else 1
            frames.append(
                build_mid1201(
                    result_data_identifier=result.tightening_id,
                    timestamp=result.timestamp,
                    tightening_status=result.tightening_status,
                    vin=result.vin,
                    parameter_set_id=result.parameter_set_id,
                    total_messages=total_msgs,
                    message_number=1,
                    object_id=result.spindle_id,
                    revision=spindle_state.operation_revision,
                    station_id=result.station_id,
                    spindle_id=result.spindle_id,
                    no_ack=spindle_state.operation_no_ack,
                )
            )
            if spindle_state.operation_send_objects:
                frames.append(
                    build_mid1202(
                        result_data_identifier=result.tightening_id,
                        final_torque=result.final_torque,
                        final_angle=result.final_angle,
                        tightening_status=result.tightening_status,
                        total_messages=total_msgs,
                        message_number=2,
                        object_id=result.spindle_id,
                        revision=spindle_state.operation_revision,
                        station_id=result.station_id,
                        spindle_id=result.spindle_id,
                        no_ack=spindle_state.operation_no_ack,
                    )
                )

        if spindle_state.alarms_subscribed and spindle_runtime.rng.random() < spindle_runtime.config.alarm_probability:
            alarm = spindle_runtime.generator.next_alarm()
            frames.append(
                build_mid0071(
                    revision=spindle_state.alarms_revision,
                    error_code=alarm.error_code,
                    controller_ready=alarm.controller_ready,
                    tool_ready=alarm.tool_ready,
                    timestamp=alarm.timestamp,
                    alarm_text=alarm.alarm_text,
                    station_id=result.station_id,
                    spindle_id=result.spindle_id,
                    no_ack=spindle_state.alarms_no_ack,
                )
            )

        return frames

    def _build_multi_spindle_frames(
        self,
        station: _StationRuntime,
        station_state: _StationSessionState,
        entries: list[MultiSpindleEntry],
        *,
        sync_tightening_id: int,
        sync_overall_status: int,
        timestamp: datetime,
        pset_change_date: datetime,
        vin: str,
        job_id: int,
        parameter_set_id: int,
        batch_size: int,
        batch_counter: int,
        batch_status: int,
        torque_min_limit: float,
        torque_max_limit: float,
        torque_target: float,
        angle_min_limit: float,
        angle_max_limit: float,
        angle_target: float,
        session: _SessionState,
    ) -> list[bytes]:
        frames: list[bytes] = []
        if station_state.multi_spindle_status_subscribed:
            frames.append(
                build_mid0091(
                    sync_tightening_id=sync_tightening_id,
                    timestamp=timestamp,
                    sync_overall_status=sync_overall_status,
                    spindles=entries,
                    revision=station_state.multi_spindle_status_revision,
                    station_id=station.config.station_id,
                    spindle_id=0,
                    no_ack=station_state.multi_spindle_status_no_ack,
                    sequence_number=session.next_sequence_number(),
                )
            )
        if station_state.multi_spindle_result_subscribed:
            frames.append(
                build_mid0101(
                    revision=station_state.multi_spindle_result_revision,
                    vin=vin,
                    job_id=job_id,
                    parameter_set_id=parameter_set_id,
                    batch_size=batch_size,
                    batch_counter=batch_counter,
                    batch_status=batch_status,
                    torque_min_limit=torque_min_limit,
                    torque_max_limit=torque_max_limit,
                    torque_target=torque_target,
                    angle_min_limit=angle_min_limit,
                    angle_max_limit=angle_max_limit,
                    angle_target=angle_target,
                    pset_change_date=pset_change_date,
                    timestamp=timestamp,
                    sync_tightening_id=sync_tightening_id,
                    sync_overall_status=sync_overall_status,
                    spindles=entries,
                    station_id=station.config.station_id,
                    spindle_id=0,
                    no_ack=station_state.multi_spindle_result_no_ack,
                    sequence_number=session.next_sequence_number(),
                )
            )
        return frames

    async def _stream_independent_spindle_loop(
        self,
        station: _StationRuntime,
        spindle: _SpindleRuntime,
        session: _SessionState,
        send_frames: SendFramesFn,
        stop_event: asyncio.Event,
        wake_event: asyncio.Event,
        peer: object,
    ) -> None:
        station_id = station.config.station_id
        spindle_id = spindle.config.spindle_id
        station_state = session.stations[station_id]
        spindle_state = session.spindles[(station_id, spindle_id)]

        while not stop_event.is_set():
            wake_event.clear()
            if not (
                spindle_state.tool_enabled
                and (spindle_state.has_any_stream_subscription() or station_state.has_any_multi_subscription())
            ):
                await wake_event.wait()
                continue

            result = spindle.generator.next_result()
            spindle.latest_result = result
            spindle.total_tightenings += 1
            self._remember_result(result)

            frames = self._build_spindle_cycle_frames(result, spindle_state, spindle, session)

            if station_state.has_any_multi_subscription():
                sync_id = station.next_sync_tightening_id()
                entries: list[MultiSpindleEntry] = []
                for sp in station.spindles.values():
                    snap = sp.latest_result
                    if snap is not None:
                        entries.append(
                            MultiSpindleEntry(
                                spindle_number=sp.config.spindle_id,
                                channel_id=sp.config.channel_id,
                                overall_status=snap.tightening_status,
                                torque_status=snap.torque_status,
                                final_torque=snap.final_torque,
                                angle_status=snap.angle_status,
                                final_angle=snap.final_angle,
                            )
                        )
                    else:
                        entries.append(
                            MultiSpindleEntry(
                                spindle_number=sp.config.spindle_id,
                                channel_id=sp.config.channel_id,
                                overall_status=1,
                            )
                        )
                sync_overall = 1 if all(entry.overall_status == 1 for entry in entries) else 0
                frames.extend(
                    self._build_multi_spindle_frames(
                        station,
                        station_state,
                        entries,
                        sync_tightening_id=sync_id,
                        sync_overall_status=sync_overall,
                        timestamp=result.timestamp,
                        pset_change_date=result.pset_change_date,
                        vin=result.vin,
                        job_id=result.job_id,
                        parameter_set_id=result.parameter_set_id,
                        batch_size=result.batch_size,
                        batch_counter=result.batch_counter,
                        batch_status=result.batch_status,
                        torque_min_limit=result.torque_min_limit,
                        torque_max_limit=result.torque_max_limit,
                        torque_target=result.torque_target,
                        angle_min_limit=result.angle_min_limit,
                        angle_max_limit=result.angle_max_limit,
                        angle_target=result.angle_target,
                        session=session,
                    )
                )

            await send_frames(frames)

            status_label = "OK" if result.tightening_status == 1 else "NOK"
            self._logger.info(
                "[%s][S%d/P%d] -> Resultado #%d (%s): Torque=%.2f Nm, Ângulo=%.1f deg (curvas=%s)",
                self.config.name,
                station_id,
                spindle_id,
                result.tightening_id,
                status_label,
                result.final_torque,
                result.final_angle,
                spindle_state.trace_types if spindle_state.traces_subscribed and self.config.send_traces else "off",
            )

            jitter = spindle.rng.uniform(
                -spindle.config.result_jitter_seconds,
                spindle.config.result_jitter_seconds,
            )
            delay = max(0.05, spindle.config.result_interval_seconds + jitter)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _stream_synchronized_station_loop(
        self,
        station: _StationRuntime,
        session: _SessionState,
        send_frames: SendFramesFn,
        stop_event: asyncio.Event,
        wake_event: asyncio.Event,
        peer: object,
    ) -> None:
        station_id = station.config.station_id
        station_state = session.stations[station_id]

        while not stop_event.is_set():
            wake_event.clear()
            enabled_spindles = [
                spindle
                for spindle in station.spindles.values()
                if session.spindles[(station_id, spindle.config.spindle_id)].tool_enabled
            ]
            has_spindle_sub = any(
                session.spindles[(station_id, spindle.config.spindle_id)].has_any_stream_subscription()
                for spindle in enabled_spindles
            )
            if not enabled_spindles or not (has_spindle_sub or station_state.has_any_multi_subscription()):
                await wake_event.wait()
                continue

            now = datetime.now()
            sync_id = station.next_sync_tightening_id()
            job_id = station.rng.randint(1, 3)
            pset_id = station.rng.randint(1, 5)
            vin = f"SYNC{station_id:02d}{station.config.cell_id:02d}{sync_id:08d}"

            provisional_results: list[tuple[_SpindleRuntime, TighteningResult]] = []
            for spindle in enabled_spindles:
                res = spindle.generator.next_result(
                    timestamp=now,
                    vin=vin,
                    job_id=job_id,
                    parameter_set_id=pset_id,
                    batch_counter=station.batch_counter,
                    sync_tightening_id=sync_id,
                )
                spindle.latest_result = res
                spindle.total_tightenings += 1
                self._remember_result(res)
                provisional_results.append((spindle, res))

            sync_overall = 1 if all(res.tightening_status == 1 for _, res in provisional_results) else 0
            if sync_overall == 1:
                station.batch_counter = (station.batch_counter % max(1, station.config.batch_size)) + 1
            batch_status = 1 if sync_overall == 1 else 0

            # Atualiza batch_counter/status nos resultados gerados para coerência do ciclo sincronizado
            finalized_results: list[tuple[_SpindleRuntime, TighteningResult]] = []
            for spindle, res in provisional_results:
                updated_res = TighteningResult(
                    tightening_id=res.tightening_id,
                    timestamp=res.timestamp,
                    pset_change_date=res.pset_change_date,
                    cell_id=res.cell_id,
                    channel_id=res.channel_id,
                    controller_name=res.controller_name,
                    vin=res.vin,
                    job_id=res.job_id,
                    parameter_set_id=res.parameter_set_id,
                    batch_size=station.config.batch_size,
                    batch_counter=station.batch_counter,
                    batch_status=batch_status,
                    tightening_status=res.tightening_status,
                    torque_status=res.torque_status,
                    angle_status=res.angle_status,
                    torque_min_limit=res.torque_min_limit,
                    torque_max_limit=res.torque_max_limit,
                    torque_target=res.torque_target,
                    final_torque=res.final_torque,
                    angle_min_limit=res.angle_min_limit,
                    angle_max_limit=res.angle_max_limit,
                    angle_target=res.angle_target,
                    final_angle=res.final_angle,
                    torque_samples=res.torque_samples,
                    angle_samples=res.angle_samples,
                    torque_coefficient_division=res.torque_coefficient_division,
                    angle_coefficient_division=res.angle_coefficient_division,
                    sample_time_ms=res.sample_time_ms,
                    station_id=res.station_id,
                    station_name=res.station_name,
                    spindle_id=res.spindle_id,
                    tool_serial_number=res.tool_serial_number,
                    sync_tightening_id=res.sync_tightening_id,
                )
                spindle.latest_result = updated_res
                self._history_by_id[updated_res.tightening_id] = updated_res
                finalized_results.append((spindle, updated_res))

            cycle = MultiSpindleCycleResult(
                station_id=station_id,
                station_name=station.config.name,
                cell_id=station.config.cell_id,
                sync_tightening_id=sync_id,
                timestamp=now,
                pset_change_date=finalized_results[0][1].pset_change_date,
                vin=vin,
                job_id=job_id,
                parameter_set_id=pset_id,
                batch_size=station.config.batch_size,
                batch_counter=station.batch_counter,
                batch_status=batch_status,
                sync_overall_status=sync_overall,
                spindle_results=tuple(res for _, res in finalized_results),
            )

            frames: list[bytes] = []
            for spindle, res in finalized_results:
                sp_state = session.spindles[(station_id, spindle.config.spindle_id)]
                frames.extend(
                    self._build_spindle_cycle_frames(
                        res,
                        sp_state,
                        spindle,
                        session,
                        include_operation_msgs=False,
                    )
                )

            op_pairs = [
                (spindle, res)
                for spindle, res in finalized_results
                if session.spindles[(station_id, spindle.config.spindle_id)].operation_subscribed
            ]
            if op_pairs:
                first_sp, first_res = op_pairs[0]
                first_state = session.spindles[(station_id, first_sp.config.spindle_id)]
                send_objects = any(
                    session.spindles[(station_id, sp.config.spindle_id)].operation_send_objects
                    for sp, _ in op_pairs
                )
                total_msgs = (1 + len(op_pairs)) if send_objects else 1
                frames.append(
                    build_mid1201(
                        result_data_identifier=first_res.tightening_id,
                        timestamp=cycle.timestamp,
                        tightening_status=cycle.sync_overall_status,
                        vin=cycle.vin,
                        parameter_set_id=cycle.parameter_set_id,
                        total_messages=total_msgs,
                        message_number=1,
                        revision=first_state.operation_revision,
                        station_id=station_id,
                        spindle_id=0,
                        no_ack=first_state.operation_no_ack,
                        object_statuses=[
                            (res.spindle_id, res.tightening_status) for _, res in op_pairs
                        ],
                    )
                )
                if send_objects:
                    for msg_idx, (spindle, res) in enumerate(op_pairs, start=2):
                        sp_state = session.spindles[(station_id, spindle.config.spindle_id)]
                        frames.append(
                            build_mid1202(
                                result_data_identifier=res.tightening_id,
                                final_torque=res.final_torque,
                                final_angle=res.final_angle,
                                tightening_status=res.tightening_status,
                                total_messages=total_msgs,
                                message_number=msg_idx,
                                object_id=res.spindle_id,
                                revision=sp_state.operation_revision,
                                station_id=station_id,
                                spindle_id=res.spindle_id,
                                no_ack=sp_state.operation_no_ack,
                            )
                        )

            if station_state.has_any_multi_subscription():
                entries = [
                    MultiSpindleEntry(
                        spindle_number=res.spindle_id,
                        channel_id=res.channel_id,
                        overall_status=res.tightening_status,
                        torque_status=res.torque_status,
                        final_torque=res.final_torque,
                        angle_status=res.angle_status,
                        final_angle=res.final_angle,
                    )
                    for _, res in finalized_results
                ]
                lead_res = finalized_results[0][1]
                frames.extend(
                    self._build_multi_spindle_frames(
                        station,
                        station_state,
                        entries,
                        sync_tightening_id=cycle.sync_tightening_id,
                        sync_overall_status=cycle.sync_overall_status,
                        timestamp=cycle.timestamp,
                        pset_change_date=cycle.pset_change_date,
                        vin=cycle.vin,
                        job_id=cycle.job_id,
                        parameter_set_id=cycle.parameter_set_id,
                        batch_size=cycle.batch_size,
                        batch_counter=cycle.batch_counter,
                        batch_status=cycle.batch_status,
                        torque_min_limit=lead_res.torque_min_limit,
                        torque_max_limit=lead_res.torque_max_limit,
                        torque_target=lead_res.torque_target,
                        angle_min_limit=lead_res.angle_min_limit,
                        angle_max_limit=lead_res.angle_max_limit,
                        angle_target=lead_res.angle_target,
                        session=session,
                    )
                )

            await send_frames(frames)

            status_label = "OK" if cycle.sync_overall_status == 1 else "NOK"
            self._logger.info(
                "[%s][S%d] -> Ciclo sincronizado #%d (%s, %d spindles) enviado para %s",
                self.config.name,
                station_id,
                cycle.sync_tightening_id,
                status_label,
                len(finalized_results),
                peer,
            )

            jitter = station.rng.uniform(
                -station.config.result_jitter_seconds,
                station.config.result_jitter_seconds,
            )
            delay = max(0.05, station.config.result_interval_seconds + jitter)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    def _remember_result(self, result: TighteningResult) -> None:
        if len(self._history) == self._history.maxlen and self._history:
            oldest = self._history[0]
            self._history_by_id.pop(oldest.tightening_id, None)
        self._history.append(result)
        self._history_by_id[result.tightening_id] = result


def _parse_trace_types(extra_data: str) -> list[int]:
    """Extrai códigos de TraceType (1..6) do payload extra do MID 0008 (MID 0900)."""
    # Layout (Tabela 158 do Open Protocol 2.8.0): 1 char de alternativa + 19 chars de time stamp
    # + 10 chars de índice + 2 dígitos de contagem + N*3 dígitos com os TraceTypes.
    if len(extra_data) < 32:
        return [1, 2]
    try:
        count = int(extra_data[30:32])
    except ValueError:
        return [1, 2]
    if count <= 0:
        return [1, 2]
    trace_types: list[int] = []
    offset = 32
    for _ in range(count):
        if offset + 3 > len(extra_data):
            break
        try:
            trace_type = int(extra_data[offset : offset + 3])
            if trace_type == 999:
                return [1, 2]
            if 1 <= trace_type <= 6 and trace_type not in trace_types:
                trace_types.append(trace_type)
        except ValueError:
            pass
        offset += 3
    return trace_types or [1, 2]


def _parse_unsubscribe_trace_types(extra_data: str) -> list[int] | None:
    """Extrai códigos de TraceType do payload extra do MID 0009 (MID 0900); None indica cancelamento total."""
    if len(extra_data) < 2:
        return None
    try:
        count = int(extra_data[0:2])
    except ValueError:
        return None
    if count <= 0:
        return None
    trace_types: list[int] = []
    offset = 2
    for _ in range(count):
        if offset + 3 > len(extra_data):
            break
        try:
            trace_type = int(extra_data[offset : offset + 3])
            if trace_type == 999:
                return None
            if 1 <= trace_type <= 6 and trace_type not in trace_types:
                trace_types.append(trace_type)
        except ValueError:
            pass
        offset += 3
    return trace_types or None
