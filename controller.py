"""Servidor TCP assíncrono que simula controladoras Open Protocol 2.8.0."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import logging
import random

if __package__:
    from .generator import RandomTighteningGenerator, TighteningResult, generate_trace_curve
    from .protocol import (
        OpenProtocolFrame,
        build_mid0002,
        build_mid0004,
        build_mid0005,
        build_mid0041,
        build_mid0061,
        build_mid0065,
        build_mid0071,
        build_mid0900,
        build_mid0901,
        build_mid1201,
        build_mid1202,
        build_mid9999,
        extract_frames,
    )
else:
    from generator import RandomTighteningGenerator, TighteningResult, generate_trace_curve
    from protocol import (
        OpenProtocolFrame,
        build_mid0002,
        build_mid0004,
        build_mid0005,
        build_mid0041,
        build_mid0061,
        build_mid0065,
        build_mid0071,
        build_mid0900,
        build_mid0901,
        build_mid1201,
        build_mid1202,
        build_mid9999,
        extract_frames,
    )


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


@dataclass(slots=True)
class _SessionState:
    handshake_completed: bool = False
    negotiated_revision: int = 1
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
    tool_enabled: bool = True
    controller_time: str | None = None
    sequence_number: int = 0
    explicit_subscription_received: bool = False

    def next_sequence_number(self) -> int:
        self.sequence_number = (self.sequence_number % 99) + 1
        return self.sequence_number

    def has_any_stream_subscription(self) -> bool:
        return (
            self.results_subscribed
            or self.traces_subscribed
            or self.trace_plot_params_subscribed
            or self.operation_subscribed
        )


class SimulatedController:
    """Controladora Open Protocol simulada que aceita conexões TCP e envia resultados aleatórios."""

    def __init__(self, config: ControllerConfig, *, logger: logging.Logger | None = None) -> None:
        self.config = config
        self._logger = logger or logging.getLogger(f"openprotocol_simulator.{config.name}")
        self._generator = RandomTighteningGenerator(
            cell_id=config.cell_id,
            channel_id=config.channel_id,
            controller_name=config.name,
            torque_target=config.torque_target,
            angle_target=config.angle_target,
            batch_size=config.batch_size,
            sample_count=config.sample_count,
            sample_time_ms=config.sample_time_ms,
            nok_probability=config.nok_probability,
            seed=config.seed,
        )
        self._rng = random.Random(config.seed)
        self._history: deque[TighteningResult] = deque(maxlen=max(10, config.history_capacity))
        self._history_by_id: dict[int, TighteningResult] = {}
        self._server: asyncio.Server | None = None
        self._client_tasks: set[asyncio.Task[None]] = set()
        self._bound_port: int = config.port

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

        self._logger.info(
            "[%s] Controladora Open Protocol ouvindo em %s:%d (Cell=%d, Channel=%d, MaxRev=%d)",
            self.config.name,
            self.config.host,
            self._bound_port,
            self.config.cell_id,
            self.config.channel_id,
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

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        current_task = asyncio.current_task()
        if current_task is not None:
            self._client_tasks.add(current_task)

        peer = writer.get_extra_info("peername")
        self._logger.info("[%s] Conexão TCP recebida de %s", self.config.name, peer)

        session = _SessionState()
        write_lock = asyncio.Lock()
        stop_event = asyncio.Event()
        stream_ready_event = asyncio.Event()
        buffer = bytearray()

        async def send_bytes(data: bytes) -> None:
            async with write_lock:
                if writer.is_closing():
                    return
                writer.write(data)
                await writer.drain()

        async def auto_stream_watcher() -> None:
            if self.config.require_subscription:
                return
            await asyncio.sleep(max(0.0, self.config.auto_stream_delay_seconds))
            if stop_event.is_set() or not session.handshake_completed:
                return
            if not session.explicit_subscription_received:
                session.results_subscribed = True
                if self.config.send_traces:
                    session.traces_subscribed = True
                    session.trace_types = [1, 2]
                if self.config.send_operation_results:
                    session.operation_subscribed = True
                self._logger.info(
                    "[%s] Nenhuma subscrição recebida de %s; iniciando envio automático de resultados (torque + ângulo).",
                    self.config.name,
                    peer,
                )
                stream_ready_event.set()

        auto_task: asyncio.Task[None] | None = None
        stream_task = asyncio.create_task(
            self._stream_results_loop(session, send_bytes, stop_event, stream_ready_event, peer)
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
                        send_bytes,
                        stream_ready_event,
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
            stream_ready_event.set()
            if auto_task is not None:
                auto_task.cancel()
            stream_task.cancel()
            await asyncio.gather(
                *(t for t in (auto_task, stream_task) if t is not None),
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
        send_bytes: object,
        stream_ready_event: asyncio.Event,
        peer: object,
    ) -> tuple[bool, bool]:
        mid = frame.header.mid
        rev = frame.header.revision
        no_ack = frame.header.no_ack_flag == "1"
        start_auto_watcher = False

        self._logger.debug("[%s] <- MID %04d Rev %d de %s", self.config.name, mid, rev, peer)

        if mid == 1:
            if rev > self.config.max_revision:
                self._logger.info(
                    "[%s] MID 0001 Rev %d não suportada (máx=%d); respondendo MID 0004 erro 97.",
                    self.config.name,
                    rev,
                    self.config.max_revision,
                )
                await send_bytes(build_mid0004(1, 97, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
                return False, False

            session.handshake_completed = True
            session.negotiated_revision = rev
            response = build_mid0002(
                revision=rev,
                cell_id=self.config.cell_id,
                channel_id=self.config.channel_id,
                controller_name=self.config.name,
                serial_number=self.config.serial_number,
                station_id=self.config.cell_id,
                station_name=f"Station {self.config.cell_id}",
            )
            await send_bytes(response)
            self._logger.info("[%s] Handshake concluído com %s (MID 0002 Rev %d).", self.config.name, peer, rev)
            start_auto_watcher = True
            return False, start_auto_watcher

        if mid == 3:
            self._logger.info("[%s] MID 0003 Communication Stop recebido de %s.", self.config.name, peer)
            return True, False

        if not session.handshake_completed:
            if not no_ack:
                await send_bytes(build_mid0004(mid, 96, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            return False, False

        if mid == 40:
            reply = build_mid0041(
                revision=min(max(1, rev), 5),
                tool_serial_number=self.config.tool_serial_number,
                controller_serial_number=self.config.serial_number,
                tool_model=self.config.tool_model,
                station_id=self.config.cell_id,
                spindle_id=self.config.channel_id,
            )
            await send_bytes(reply)
            return False, False

        if mid in (42, 43):
            session.tool_enabled = mid == 43
            if session.tool_enabled:
                stream_ready_event.set()
            else:
                stream_ready_event.clear()
            if not no_ack:
                await send_bytes(build_mid0005(mid, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            self._logger.info(
                "[%s] Ferramenta %s via MID %04d para %s.",
                self.config.name,
                "habilitada" if session.tool_enabled else "desabilitada",
                mid,
                peer,
            )
            return False, False

        if mid == 60:
            session.explicit_subscription_received = True
            session.results_subscribed = True
            session.results_revision = rev if rev in (1, 2, 3, 4, 5, 6, 7, 999) else 1
            session.results_no_ack = no_ack
            if not no_ack:
                await send_bytes(build_mid0005(60, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            stream_ready_event.set()
            self._logger.info(
                "[%s] Subscrição MID 0060 ativa (Rev %d, NoAck=%s) para %s.",
                self.config.name,
                session.results_revision,
                session.results_no_ack,
                peer,
            )
            return False, False

        if mid == 63:
            session.results_subscribed = False
            if not no_ack:
                await send_bytes(build_mid0005(63, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            return False, False

        if mid == 64:
            await self._handle_mid0064(frame, send_bytes)
            return False, False

        if mid == 70:
            session.alarms_subscribed = True
            session.alarms_revision = 2 if rev >= 2 else 1
            session.alarms_no_ack = no_ack
            if not no_ack:
                await send_bytes(build_mid0005(70, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            return False, False

        if mid == 73:
            session.alarms_subscribed = False
            if not no_ack:
                await send_bytes(build_mid0005(73, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            return False, False

        if mid == 8:
            await self._handle_mid0008(frame.ascii_payload, no_ack, session, send_bytes, stream_ready_event, peer)
            return False, False

        if mid == 9:
            await self._handle_mid0009(frame.ascii_payload, no_ack, session, send_bytes)
            return False, False

        if mid in (5, 62, 72, 1203, 9997, 9998):
            self._logger.debug("[%s] ACK/Link MID %04d confirmado por %s.", self.config.name, mid, peer)
            return False, False

        if mid == 9999:
            await send_bytes(build_mid9999(station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            return False, False

        if mid == 82:
            # MID 0082 (Set Time): payload no formato yyyy-MM-dd:HH:mm:ss.
            session.controller_time = frame.ascii_payload.strip() or None
            if not no_ack:
                await send_bytes(build_mid0005(82, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            self._logger.info(
                "[%s] Relógio ajustado via MID 0082 (%s) para %s.",
                self.config.name,
                session.controller_time or "sem payload",
                peer,
            )
            return False, False

        if not no_ack:
            await send_bytes(build_mid0004(mid, 99, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
        return False, False

    async def _handle_mid0008(
        self,
        payload: str,
        no_ack: bool,
        session: _SessionState,
        send_bytes: object,
        stream_ready_event: asyncio.Event,
        peer: object,
    ) -> None:
        if len(payload) < 9:
            if not no_ack:
                await send_bytes(build_mid0004(8, 1, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            return

        try:
            subscribed_mid = int(payload[0:4])
            subscribed_rev = int(payload[4:7])
            extra_len = int(payload[7:9])
            extra_data = payload[9 : 9 + extra_len]
        except ValueError:
            if not no_ack:
                await send_bytes(build_mid0004(8, 1, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            return

        if subscribed_mid == 900:
            if not self.config.send_traces:
                if not no_ack:
                    await send_bytes(build_mid0004(8, 99, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
                return

            requested_types = _parse_trace_types(extra_data)
            session.explicit_subscription_received = True
            session.trace_revision = max(1, subscribed_rev)
            session.trace_no_ack = no_ack
            if session.traces_subscribed:
                merged_types = list(session.trace_types)
                for trace_type in requested_types:
                    if trace_type not in merged_types:
                        merged_types.append(trace_type)
                session.trace_types = merged_types
            else:
                session.trace_types = requested_types
            session.traces_subscribed = True
            if not no_ack:
                await send_bytes(build_mid0005(900, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            stream_ready_event.set()
            self._logger.info(
                "[%s] Subscrição MID 0900 ativa (TraceTypes=%s) para %s.",
                self.config.name,
                session.trace_types,
                peer,
            )
            return

        if subscribed_mid == 901:
            if not self.config.send_traces:
                if not no_ack:
                    await send_bytes(build_mid0004(8, 99, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
                return

            session.explicit_subscription_received = True
            session.trace_plot_params_subscribed = True
            session.trace_no_ack = no_ack
            if not no_ack:
                await send_bytes(build_mid0005(901, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            stream_ready_event.set()
            self._logger.info("[%s] Subscrição MID 0901 ativa para %s.", self.config.name, peer)
            return

        if subscribed_mid == 1201:
            session.explicit_subscription_received = True
            session.operation_subscribed = True
            session.operation_revision = max(1, subscribed_rev)
            session.operation_no_ack = no_ack
            session.operation_send_objects = len(extra_data) < 31 or extra_data[30] == "1"
            if not no_ack:
                await send_bytes(build_mid0005(1201, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            stream_ready_event.set()
            self._logger.info("[%s] Subscrição MID 1201 ativa para %s.", self.config.name, peer)
            return

        if not no_ack:
            await send_bytes(build_mid0004(8, 99, station_id=self.config.cell_id, spindle_id=self.config.channel_id))

    async def _handle_mid0009(
        self,
        payload: str,
        no_ack: bool,
        session: _SessionState,
        send_bytes: object,
    ) -> None:
        if len(payload) < 4:
            if not no_ack:
                await send_bytes(build_mid0004(9, 1, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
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
                await send_bytes(build_mid0004(9, 1, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            return

        if unsubscribed_mid == 900:
            to_remove = _parse_unsubscribe_trace_types(extra_data)
            if to_remove is None:
                session.trace_types = []
                session.traces_subscribed = False
            else:
                session.trace_types = [t for t in session.trace_types if t not in to_remove]
                session.traces_subscribed = bool(session.trace_types)
        elif unsubscribed_mid == 901:
            session.trace_plot_params_subscribed = False
        elif unsubscribed_mid == 1201:
            session.operation_subscribed = False

        if not no_ack:
            await send_bytes(
                build_mid0005(unsubscribed_mid, station_id=self.config.cell_id, spindle_id=self.config.channel_id)
            )

    async def _handle_mid0064(self, frame: OpenProtocolFrame, send_bytes: object) -> None:
        if len(frame.ascii_payload) < 10:
            await send_bytes(build_mid0004(64, 1, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            return

        try:
            requested_id = int(frame.ascii_payload[0:10])
        except ValueError:
            await send_bytes(build_mid0004(64, 1, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
            return

        target: TighteningResult | None
        if requested_id == 0:
            target = self._history[-1] if self._history else None
        else:
            target = self._history_by_id.get(requested_id)

        if target is None:
            await send_bytes(build_mid0004(64, 4, station_id=self.config.cell_id, spindle_id=self.config.channel_id))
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
            tool_serial_number=self.config.tool_serial_number,
            station_id=self.config.cell_id,
            station_name=f"Station {self.config.cell_id}",
            channel_id=self.config.channel_id,
        )
        await send_bytes(reply)

    async def _stream_results_loop(
        self,
        session: _SessionState,
        send_bytes: object,
        stop_event: asyncio.Event,
        stream_ready_event: asyncio.Event,
        peer: object,
    ) -> None:
        while not stop_event.is_set():
            await stream_ready_event.wait()
            if stop_event.is_set():
                break

            if not session.tool_enabled:
                stream_ready_event.clear()
                continue

            if not session.has_any_stream_subscription():
                stream_ready_event.clear()
                continue

            result = self._generator.next_result()
            self._remember_result(result)

            if session.results_subscribed:
                mid61 = build_mid0061(
                    revision=session.results_revision,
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
                    tool_serial_number=self.config.tool_serial_number,
                    no_ack=session.results_no_ack,
                    sequence_number=session.next_sequence_number(),
                )
                await send_bytes(mid61)

            if (session.traces_subscribed or session.trace_plot_params_subscribed) and self.config.send_traces:
                mid901 = build_mid0901(
                    result_data_identifier=result.tightening_id,
                    timestamp=result.timestamp,
                    torque_min_limit=result.torque_min_limit,
                    torque_max_limit=result.torque_max_limit,
                    angle_min_limit=result.angle_min_limit,
                    angle_max_limit=result.angle_max_limit,
                    station_id=result.cell_id,
                    spindle_id=result.channel_id,
                    no_ack=session.trace_no_ack,
                )
                await send_bytes(mid901)

            if session.traces_subscribed and self.config.send_traces:
                for trace_type in session.trace_types:
                    curve = generate_trace_curve(result, trace_type)
                    mid900 = build_mid0900(
                        result_data_identifier=result.tightening_id,
                        timestamp=result.timestamp,
                        trace_type=curve.trace_type,
                        samples=curve.samples,
                        sample_time_ms=result.sample_time_ms,
                        coefficient_division=curve.coefficient_division,
                        unit_id=curve.unit_id,
                        revision=session.trace_revision,
                        station_id=result.cell_id,
                        spindle_id=result.channel_id,
                        no_ack=session.trace_no_ack,
                    )
                    await send_bytes(mid900)

            if session.operation_subscribed:
                total_msgs = 2 if session.operation_send_objects else 1
                mid1201 = build_mid1201(
                    result_data_identifier=result.tightening_id,
                    timestamp=result.timestamp,
                    tightening_status=result.tightening_status,
                    vin=result.vin,
                    parameter_set_id=result.parameter_set_id,
                    total_messages=total_msgs,
                    message_number=1,
                    revision=session.operation_revision,
                    station_id=result.cell_id,
                    spindle_id=result.channel_id,
                    no_ack=session.operation_no_ack,
                )
                await send_bytes(mid1201)
                if session.operation_send_objects:
                    mid1202 = build_mid1202(
                        result_data_identifier=result.tightening_id,
                        final_torque=result.final_torque,
                        final_angle=result.final_angle,
                        tightening_status=result.tightening_status,
                        total_messages=total_msgs,
                        message_number=2,
                        revision=session.operation_revision,
                        station_id=result.cell_id,
                        spindle_id=result.channel_id,
                        no_ack=session.operation_no_ack,
                    )
                    await send_bytes(mid1202)

            if session.alarms_subscribed and self._rng.random() < self.config.alarm_probability:
                alarm = self._generator.next_alarm()
                mid71 = build_mid0071(
                    revision=session.alarms_revision,
                    error_code=alarm.error_code,
                    controller_ready=alarm.controller_ready,
                    tool_ready=alarm.tool_ready,
                    timestamp=alarm.timestamp,
                    alarm_text=alarm.alarm_text,
                    station_id=result.cell_id,
                    spindle_id=result.channel_id,
                    no_ack=session.alarms_no_ack,
                )
                await send_bytes(mid71)
                self._logger.info("[%s] Alarme MID 0071 (%s) enviado para %s.", self.config.name, alarm.error_code, peer)

            status_label = "OK" if result.tightening_status == 1 else "NOK"
            self._logger.info(
                "[%s] -> Resultado #%d (%s): Torque=%.2f Nm, Ângulo=%.1f deg (curvas=%s)",
                self.config.name,
                result.tightening_id,
                status_label,
                result.final_torque,
                result.final_angle,
                session.trace_types if session.traces_subscribed and self.config.send_traces else "off",
            )

            jitter = self._rng.uniform(-self.config.result_jitter_seconds, self.config.result_jitter_seconds)
            delay = max(0.05, self.config.result_interval_seconds + jitter)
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
