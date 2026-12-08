"""Testes automatizados para o simulador de controladoras Open Protocol."""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

_PACKAGE_DIR = Path(__file__).resolve().parents[1]
try:
    from openprotocol_simulator.config import (
        ControllerConfig,
        SpindleConfig,
        StationConfig,
        StationMode,
        load_configs_from_file,
    )
    from openprotocol_simulator.controller import SimulatedController
    from openprotocol_simulator.generator import RandomTighteningGenerator, generate_trace_curve
    from openprotocol_simulator.main import build_argument_parser, build_configs_from_args
    from openprotocol_simulator.protocol import (
        HEADER_LENGTH,
        MultiSpindleEntry,
        OpenProtocolFrame,
        OpenProtocolHeader,
        build_ascii_frame,
        build_mid0061,
        build_mid0091,
        build_mid0101,
        build_mid0900,
        build_mid1201,
        extract_frames,
    )
except ModuleNotFoundError:
    if str(_PACKAGE_DIR) not in sys.path:
        sys.path.insert(0, str(_PACKAGE_DIR))
    from config import (
        ControllerConfig,
        SpindleConfig,
        StationConfig,
        StationMode,
        load_configs_from_file,
    )
    from controller import SimulatedController
    from generator import RandomTighteningGenerator, generate_trace_curve
    from main import build_argument_parser, build_configs_from_args
    from protocol import (
        HEADER_LENGTH,
        MultiSpindleEntry,
        OpenProtocolFrame,
        OpenProtocolHeader,
        build_ascii_frame,
        build_mid0061,
        build_mid0091,
        build_mid0101,
        build_mid0900,
        build_mid1201,
        extract_frames,
    )


def _build_mid0001(revision: int = 6, *, station_id: int = 0, spindle_id: int = 0) -> bytes:
    return build_ascii_frame(1, "", revision=revision, station_id=station_id, spindle_id=spindle_id)


def _parse_mid0900_trace_type(frame: OpenProtocolFrame) -> int:
    # 10 (id) + 19 (ts) + 3 (count='001') + 17 (var header) + 3 (coeff len='003') = 52
    return int(frame.ascii_payload[52:54])


def _build_mid0008(subscribed_mid: int, subscribed_rev: int = 1, extra_data: str = "") -> bytes:
    payload = f"{subscribed_mid:04d}{subscribed_rev:03d}{len(extra_data):02d}{extra_data}"
    return build_ascii_frame(8, payload, revision=1)


def _build_trace_subscription(trace_types: list[int]) -> bytes:
    extra = "0" + (" " * 29) + f"{len(trace_types):02d}" + "".join(f"{t:03d}" for t in trace_types)
    return _build_mid0008(900, 1, extra)


def _build_mid0009(unsubscribed_mid: int, extra_rev: int = 1, extra_data: str = "") -> bytes:
    payload = f"{unsubscribed_mid:04d}{extra_rev:03d}{len(extra_data):02d}{extra_data}"
    return build_ascii_frame(9, payload, revision=1)


def _build_trace_unsubscription(trace_types: list[int]) -> bytes:
    extra = "01999" if not trace_types else f"{len(trace_types):02d}" + "".join(f"{t:03d}" for t in trace_types)
    return _build_mid0009(900, 1, extra)


def _build_mid1201_subscription(send_object_data: bool = True) -> bytes:
    extra = "0" + ("0" * 19) + ("0" * 10) + ("1" if send_object_data else "0")
    return _build_mid0008(1201, 1, extra)


async def _read_until_frames(
    reader: asyncio.StreamReader,
    buffer: bytearray,
    predicate: object,
    timeout: float = 5.0,
) -> list[OpenProtocolFrame]:
    collected: list[OpenProtocolFrame] = []

    async def _loop() -> None:
        while not predicate(collected):
            chunk = await reader.read(4096)
            if not chunk:
                raise EOFError("Conexão encerrada antes de receber os quadros esperados.")
            buffer.extend(chunk)
            frames, errors = extract_frames(buffer)
            if errors:
                raise AssertionError(f"Erros de enquadramento inesperados: {errors}")
            collected.extend(frames)

    await asyncio.wait_for(_loop(), timeout=timeout)
    return collected


async def _drain_available_frames(
    reader: asyncio.StreamReader,
    buffer: bytearray,
) -> list[OpenProtocolFrame]:
    """Consome imediatamente os quadros já disponíveis, sem aguardar novos."""
    frames: list[OpenProtocolFrame] = []
    while True:
        try:
            chunk = await asyncio.wait_for(reader.read(4096), timeout=0.01)
        except asyncio.TimeoutError:
            break
        if not chunk:
            break
        buffer.extend(chunk)
        parsed, errors = extract_frames(buffer)
        if errors:
            raise AssertionError(f"Erros de enquadramento inesperados: {errors}")
        frames.extend(parsed)
    return frames


class ProtocolFramingTests(unittest.TestCase):
    """Testes unitários de cabeçalho, serialização e enquadramento TCP."""

    def test_header_roundtrip(self) -> None:
        header = OpenProtocolHeader(
            length=123,
            mid=61,
            revision=2,
            no_ack_flag="1",
            station_id=3,
            spindle_id=4,
            sequence_number=17,
            number_of_parts=2,
            part_number=1,
        )
        serialized = header.serialize()
        self.assertEqual(len(serialized), HEADER_LENGTH)
        parsed = OpenProtocolHeader.parse(serialized)
        self.assertEqual(parsed, header)

    def test_extract_frames_handles_fragmented_ascii_and_binary_mid0900(self) -> None:
        now = datetime(2026, 12, 2, 8, 30, 0)
        samples = [0, 100, -250, 1024, 2560]  # Inclui bytes 0x00 no binário big-endian
        frame1 = build_mid0061(revision=1, tightening_id=42, final_torque=25.6, final_angle=115.0, timestamp=now)
        frame2 = build_mid0900(
            result_data_identifier=42,
            timestamp=now,
            trace_type=2,
            samples=samples,
            sample_time_ms=2,
            coefficient_division=100,
        )
        combined = frame1 + frame2

        buffer = bytearray()
        extracted: list[OpenProtocolFrame] = []
        for idx in range(0, len(combined), 7):
            buffer.extend(combined[idx : idx + 7])
            frames, errors = extract_frames(buffer)
            self.assertEqual(errors, [])
            extracted.extend(frames)

        self.assertEqual(len(buffer), 0)
        self.assertEqual(len(extracted), 2)
        self.assertEqual(extracted[0].header.mid, 61)
        self.assertEqual(extracted[1].header.mid, 900)
        unpacked = struct.unpack(f">{len(samples)}h", extracted[1].binary_payload)
        self.assertEqual(list(unpacked), samples)

    def test_header_blank_and_zero_station_spindle_parse_as_wildcard_zero(self) -> None:
        raw_blank = "00200001006         "
        parsed_blank = OpenProtocolHeader.parse(raw_blank)
        self.assertEqual(parsed_blank.station_id, 0)
        self.assertEqual(parsed_blank.spindle_id, 0)

        raw_zero = "00200001006 0000    "
        parsed_zero = OpenProtocolHeader.parse(raw_zero)
        self.assertEqual(parsed_zero.station_id, 0)
        self.assertEqual(parsed_zero.spindle_id, 0)

        clamped = OpenProtocolHeader(length=20, mid=1, station_id=150, spindle_id=-3).serialize()
        self.assertEqual(len(clamped), HEADER_LENGTH)
        self.assertEqual(clamped[12:14], "99")
        self.assertEqual(clamped[14:16], "00")

    def test_build_mid0091_and_mid0101_payload_layout(self) -> None:
        now = datetime(2026, 12, 8, 10, 0, 0)
        entries = [
            MultiSpindleEntry(1, 1, 1, torque_status=1, final_torque=35.25, angle_status=1, final_angle=120.0),
            MultiSpindleEntry(2, 2, 0, torque_status=2, final_torque=44.50, angle_status=1, final_angle=135.0),
        ]
        raw91 = build_mid0091(
            sync_tightening_id=12,
            timestamp=now,
            sync_overall_status=0,
            spindles=entries,
            station_id=2,
        )
        frames91, err91 = extract_frames(bytearray(raw91))
        self.assertEqual(err91, [])
        frame91 = frames91[0]
        self.assertEqual(frame91.header.mid, 91)
        self.assertEqual(frame91.header.station_id, 2)
        self.assertEqual(frame91.header.spindle_id, 0)
        self.assertEqual(len(frame91.ascii_payload), 37 + 5 * 2)
        self.assertTrue(frame91.ascii_payload.startswith("01020200012032026-12-08:10:00:0004005"))
        self.assertTrue(frame91.ascii_payload.endswith("0101102020"))

        raw101_rev1 = build_mid0101(
            revision=1,
            vin="VIN-SYNC-0001",
            job_id=2,
            parameter_set_id=3,
            batch_size=8,
            batch_counter=4,
            batch_status=0,
            torque_min_limit=30.0,
            torque_max_limit=40.0,
            torque_target=35.0,
            angle_min_limit=90.0,
            angle_max_limit=180.0,
            angle_target=130.0,
            pset_change_date=now,
            timestamp=now,
            sync_tightening_id=12,
            sync_overall_status=0,
            spindles=entries,
            station_id=2,
        )
        frames101_1, err101_1 = extract_frames(bytearray(raw101_rev1))
        self.assertEqual(err101_1, [])
        p101_1 = frames101_1[0].ascii_payload
        self.assertTrue(p101_1.startswith("010202VIN-SYNC-0001"))
        self.assertIn("160001217018010111003525100120020202004450100135", p101_1)
        self.assertNotIn("19001", p101_1)

        raw101_rev4 = build_mid0101(
            revision=4,
            sync_tightening_id=12,
            sync_overall_status=1,
            spindles=entries,
            system_subtype=1,
            station_id=2,
        )
        frames101_4, err101_4 = extract_frames(bytearray(raw101_rev4))
        self.assertEqual(err101_4, [])
        self.assertEqual(frames101_4[0].header.revision, 4)
        self.assertTrue(frames101_4[0].ascii_payload.endswith("19001"))

    def test_build_mid1201_with_multiple_object_statuses(self) -> None:
        now = datetime(2026, 12, 8, 10, 0, 0)
        raw1201 = build_mid1201(
            result_data_identifier=77,
            timestamp=now,
            tightening_status=0,
            vin="VIN1201",
            parameter_set_id=4,
            total_messages=3,
            message_number=1,
            object_statuses=[(1, 1), (2, 0)],
        )
        frames, errs = extract_frames(bytearray(raw1201))
        self.assertEqual(errs, [])
        self.assertIn("0020001100020", frames[0].ascii_payload)


class GeneratorTests(unittest.TestCase):
    """Testes unitários do gerador aleatório de torque, ângulo e curvas."""

    def test_generator_produces_ok_and_nok_results_with_coherent_curves(self) -> None:
        generator = RandomTighteningGenerator(
            torque_target=30.0,
            angle_target=100.0,
            sample_count=50,
            nok_probability=0.35,
            seed=12345,
        )
        results = [generator.next_result() for _ in range(30)]

        self.assertTrue(any(r.tightening_status == 1 for r in results))
        self.assertTrue(any(r.tightening_status == 0 for r in results))

        for res in results:
            self.assertEqual(len(res.torque_samples), 50)
            self.assertEqual(len(res.angle_samples), 50)
            self.assertTrue(all(-32768 <= s <= 32767 for s in res.torque_samples))
            self.assertTrue(all(-32768 <= s <= 32767 for s in res.angle_samples))
            self.assertGreater(res.angle_samples[-1], res.angle_samples[0])

    def test_generate_trace_curve_supports_all_open_protocol_trace_types(self) -> None:
        generator = RandomTighteningGenerator(
            torque_target=28.0,
            angle_target=110.0,
            sample_count=60,
            seed=99,
        )
        result = generator.next_result()
        expected_meta = {
            1: (3, result.angle_coefficient_division),
            2: (1, result.torque_coefficient_division),
            3: (100, 100),
            4: (1, 100),
            5: (30, 100),
            6: (20, 100),
        }

        for trace_type, (expected_unit, expected_coeff) in expected_meta.items():
            curve = generate_trace_curve(result, trace_type)
            self.assertEqual(curve.trace_type, trace_type)
            self.assertEqual(curve.unit_id, expected_unit)
            self.assertEqual(curve.coefficient_division, expected_coeff)
            self.assertEqual(len(curve.samples), 60)
            self.assertTrue(all(-32768 <= sample <= 32767 for sample in curve.samples))

        # Curso (TraceType=5) deve ser monotônico não decrescente
        stroke_curve = generate_trace_curve(result, 5)
        self.assertEqual(list(stroke_curve.samples), sorted(stroke_curve.samples))

        with self.assertRaises(ValueError):
            generate_trace_curve(result, 99)


class CliConfigTests(unittest.TestCase):
    """Testes de criação de configuração via argumentos CLI e JSON."""

    def test_cli_count_and_ports(self) -> None:
        parser = build_argument_parser()
        args = parser.parse_args(["--host", "0.0.0.0", "--port", "4600", "--count", "3", "--require-subscription"])
        configs = build_configs_from_args(args)
        self.assertEqual([c.port for c in configs], [4600, 4601, 4602])
        self.assertTrue(all(c.require_subscription for c in configs))

        args_ports = parser.parse_args(["--ports", "5001, 5005"])
        configs_ports = build_configs_from_args(args_ports)
        self.assertEqual([c.port for c in configs_ports], [5001, 5005])

    def test_cli_json_config(self) -> None:
        payload = {
            "controllers": [
                {"name": "Line-A", "port": 4701, "torque_target": 40.0, "angle_target": 150.0},
                {"name": "Line-B", "port": 4702, "torque_target": 18.5, "angle_target": 75.0},
            ]
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / "controllers.json"
            config_path.write_text(json.dumps(payload), encoding="utf-8")
            parser = build_argument_parser()
            args = parser.parse_args(["--config", str(config_path)])
            configs = build_configs_from_args(args)

        self.assertEqual(len(configs), 2)
        self.assertEqual(configs[0].name, "Line-A")
        self.assertEqual(configs[1].port, 4702)

    def test_cli_yaml_multi_station_spindle_and_overrides(self) -> None:
        yaml_text = """
defaults:
  host: "127.0.0.1"
  max_revision: 5
  nok_probability: 0.2

controllers:
  - name: "Multi-A"
    port: 4801
    seed: 10
    stations:
      - station_id: 1
        name: "SyncSt"
        mode: "synchronized"
        spindles:
          - spindle_id: 1
            channel_id: 1
            torque_target: 30.0
          - spindle_id: 2
            channel_id: 2
            torque_target: 32.0
      - station_id: 2
        name: "IndepSt"
        mode: "independent"
        spindle_count: 2
  - name: "Shorthand-B"
    port: 4802
    station_count: 2
    spindles_per_station: 3
    station_mode: "synchronized"
"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = Path(tmp_dir) / "controllers.yaml"
            config_path.write_text(yaml_text, encoding="utf-8")
            parser = build_argument_parser()
            args = parser.parse_args(
                [
                    "--config",
                    str(config_path),
                    "--host",
                    "0.0.0.0",
                    "--require-subscription",
                    "--send-multi-spindle",
                ]
            )
            configs = build_configs_from_args(args)

        self.assertEqual(len(configs), 2)
        self.assertEqual(configs[0].host, "0.0.0.0")
        self.assertEqual(configs[0].max_revision, 5)
        self.assertTrue(configs[0].require_subscription)
        self.assertTrue(configs[0].send_multi_spindle_status)
        self.assertTrue(configs[0].send_multi_spindle_results)
        self.assertEqual(len(configs[0].stations), 2)
        self.assertEqual(configs[0].stations[0].mode, StationMode.SYNCHRONIZED)
        self.assertEqual(len(configs[0].stations[0].spindles), 2)
        self.assertEqual(configs[0].stations[0].spindles[1].torque_target, 32.0)
        self.assertEqual(configs[0].stations[1].mode, StationMode.INDEPENDENT)
        self.assertEqual(len(configs[0].stations[1].spindles), 2)

        self.assertEqual(len(configs[1].stations), 2)
        self.assertEqual(len(configs[1].stations[0].spindles), 3)
        self.assertEqual(configs[1].stations[0].mode, StationMode.SYNCHRONIZED)

    def test_example_yaml_and_json_configs_load_cleanly(self) -> None:
        yaml_configs = load_configs_from_file(_PACKAGE_DIR / "examples" / "controllers.yaml")
        json_configs = load_configs_from_file(_PACKAGE_DIR / "examples" / "controllers.json")
        self.assertEqual(len(yaml_configs), 2)
        self.assertEqual(len(json_configs), 2)
        self.assertEqual(yaml_configs[0].name, json_configs[0].name)
        self.assertEqual(len(yaml_configs[0].stations[0].spindles), 3)
        self.assertEqual(len(json_configs[1].stations), 2)

    def test_cli_stations_and_spindles_flags(self) -> None:
        parser = build_argument_parser()
        args = parser.parse_args(
            ["--stations", "2", "--spindles", "3", "--station-mode", "synchronized", "--send-multi-spindle"]
        )
        configs = build_configs_from_args(args)
        self.assertEqual(len(configs), 1)
        self.assertEqual(len(configs[0].stations), 2)
        self.assertEqual(len(configs[0].stations[0].spindles), 3)
        self.assertEqual(configs[0].stations[0].mode, StationMode.SYNCHRONIZED)
        self.assertTrue(configs[0].send_multi_spindle_status)

    def test_config_validation_rejects_duplicates_unknown_keys_and_invalid_ranges(self) -> None:
        invalid_cases = [
            {
                "controllers": [
                    {"name": "A", "port": 4900, "unknown_flag": True},
                ]
            },
            {
                "controllers": [
                    {"name": "A", "port": 4900},
                    {"name": "B", "port": 4900},
                ]
            },
            {
                "controllers": [
                    {
                        "name": "A",
                        "port": 4901,
                        "stations": [
                            {"station_id": 1, "spindles": [{"spindle_id": 1}]},
                            {"station_id": 1, "spindles": [{"spindle_id": 1}]},
                        ],
                    }
                ]
            },
            {
                "controllers": [
                    {
                        "name": "A",
                        "port": 4902,
                        "stations": [
                            {
                                "station_id": 1,
                                "spindles": [{"spindle_id": 2}, {"spindle_id": 2}],
                            }
                        ],
                    }
                ]
            },
            {
                "controllers": [
                    {
                        "name": "A",
                        "port": 4903,
                        "stations": [{"station_id": 1, "mode": "invalid_mode"}],
                    }
                ]
            },
            {
                "controllers": [
                    {
                        "name": "A",
                        "port": 4904,
                        "stations": [{"station_id": 100}],
                    }
                ]
            },
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            for idx, payload in enumerate(invalid_cases):
                path = Path(tmp_dir) / f"invalid_{idx}.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaises(ValueError, msg=f"Caso inválido {idx} deveria falhar"):
                    load_configs_from_file(path)


class SimulatedControllerIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """Testes de integração TCP com controladoras simuladas."""

    async def test_handshake_fallback_subscriptions_results_traces_and_queries(self) -> None:
        config = ControllerConfig(
            name="TestCtrl-1",
            host="127.0.0.1",
            port=0,
            max_revision=5,
            result_interval_seconds=0.05,
            result_jitter_seconds=0.0,
            sample_count=40,
            require_subscription=True,
            alarm_probability=1.0,
            seed=77,
        )
        controller = SimulatedController(config)
        await controller.start()

        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", controller.bound_port)
            buf = bytearray()

            # 1. Solicita Rev 6 (acima de max_revision=5) -> espera MID 0004 erro 97
            writer.write(_build_mid0001(6))
            await writer.drain()
            frames = await _read_until_frames(reader, buf, lambda items: len(items) >= 1)
            self.assertEqual(frames[0].header.mid, 4)
            self.assertEqual(frames[0].ascii_payload, "000197")

            # 2. Fallback para Rev 5 -> espera MID 0002 Rev 5
            writer.write(_build_mid0001(5))
            await writer.drain()
            frames = await _read_until_frames(reader, buf, lambda items: len(items) >= 1)
            self.assertEqual(frames[0].header.mid, 2)
            self.assertEqual(frames[0].header.revision, 5)

            # 3. Subscrições: resultados (0060), alarmes (0070), curvas ângulo+torque (0900) e operação (1201)
            writer.write(
                build_ascii_frame(60, "", revision=1)
                + build_ascii_frame(70, "", revision=1)
                + _build_trace_subscription([1, 2])
                + _build_mid1201_subscription(True)
            )
            await writer.drain()

            # Espera 4 ACKs (MID 0005) + pelo menos 1 ciclo completo (0061, 0901, 2x 0900, 1201, 1202, 0071)
            received = await _read_until_frames(
                reader,
                buf,
                lambda items: (
                    sum(1 for f in items if f.header.mid == 5) >= 4
                    and any(f.header.mid == 61 for f in items)
                    and sum(1 for f in items if f.header.mid == 900) >= 2
                    and any(f.header.mid == 901 for f in items)
                    and any(f.header.mid == 1201 for f in items)
                    and any(f.header.mid == 1202 for f in items)
                    and any(f.header.mid == 71 for f in items)
                ),
            )

            mid61 = next(f for f in received if f.header.mid == 61)
            # Campo 23 (últimos 10 dígitos do MID 0061 Rev 1) é TighteningId
            tightening_id = int(mid61.ascii_payload[-10:])

            # Verifica curvas de ângulo (TraceType=01) e torque (TraceType=02)
            mid900_frames = [f for f in received if f.header.mid == 900]
            trace_types = {_parse_mid0900_trace_type(f) for f in mid900_frames}
            self.assertEqual(trace_types, {1, 2})
            for trace_frame in mid900_frames:
                self.assertEqual(len(trace_frame.binary_payload), 40 * 2)

            # 4. ACKs + Keep-Alive + Tool Data (MID 0040->0041) + Histórico (MID 0064->0065)
            writer.write(
                build_ascii_frame(62, "")
                + build_ascii_frame(9999, "")
                + build_ascii_frame(40, "", revision=5)
                + build_ascii_frame(64, f"{tightening_id:010d}", revision=1)
            )
            await writer.drain()

            queried = await _read_until_frames(
                reader,
                buf,
                lambda items: (
                    any(f.header.mid == 9999 for f in items)
                    and any(f.header.mid == 41 for f in items)
                    and any(f.header.mid == 65 for f in items)
                ),
            )
            mid65 = next(f for f in queried if f.header.mid == 65)
            self.assertTrue(mid65.ascii_payload.startswith(f"01{tightening_id:010d}"))

            writer.write(build_ascii_frame(3, ""))
            await writer.drain()
            writer.close()
            await writer.wait_closed()
        finally:
            await controller.stop()

    async def test_multiple_controllers_auto_stream_torque_and_angle(self) -> None:
        controllers = [
            SimulatedController(
                ControllerConfig(
                    name=f"AutoCtrl-{idx}",
                    host="127.0.0.1",
                    port=0,
                    cell_id=idx,
                    result_interval_seconds=0.05,
                    result_jitter_seconds=0.0,
                    auto_stream_delay_seconds=0.05,
                    sample_count=20,
                    seed=100 + idx,
                )
            )
            for idx in (1, 2)
        ]

        for ctrl in controllers:
            await ctrl.start()

        try:
            async def _client_flow(port: int) -> list[OpenProtocolFrame]:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                buf = bytearray()
                try:
                    writer.write(_build_mid0001(1))
                    await writer.drain()
                    return await _read_until_frames(
                        reader,
                        buf,
                        lambda items: (
                            any(f.header.mid == 2 for f in items)
                            and any(f.header.mid == 61 for f in items)
                            and sum(1 for f in items if f.header.mid == 900) >= 2
                        ),
                    )
                finally:
                    writer.close()
                    await writer.wait_closed()

            results = await asyncio.gather(*(_client_flow(ctrl.bound_port) for ctrl in controllers))
            for frames in results:
                trace_types = {_parse_mid0900_trace_type(f) for f in frames if f.header.mid == 900}
                self.assertEqual(trace_types, {1, 2})
        finally:
            await asyncio.gather(*(ctrl.stop() for ctrl in controllers))

    async def test_trace_subscriptions_incremental_selective_unsubscribe_and_mid0901(self) -> None:
        config = ControllerConfig(
            name="TraceSubCtrl",
            host="127.0.0.1",
            port=0,
            result_interval_seconds=0.05,
            result_jitter_seconds=0.0,
            sample_count=30,
            require_subscription=True,
            alarm_probability=0.0,
            seed=55,
        )
        controller = SimulatedController(config)
        await controller.start()

        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", controller.bound_port)
            buf = bytearray()

            writer.write(_build_mid0001(6))
            await writer.drain()
            await _read_until_frames(reader, buf, lambda items: any(f.header.mid == 2 for f in items))

            # Subscreve tipos 3 e 4, e depois incrementa com 5 e 6
            writer.write(_build_trace_subscription([3, 4]) + _build_trace_subscription([5, 6]))
            await writer.drain()

            received = await _read_until_frames(
                reader,
                buf,
                lambda items: (
                    sum(1 for f in items if f.header.mid == 5) >= 2
                    and {_parse_mid0900_trace_type(f) for f in items if f.header.mid == 900}.issuperset({3, 4, 5, 6})
                ),
            )
            for trace_frame in (f for f in received if f.header.mid == 900):
                self.assertEqual(len(trace_frame.binary_payload), 30 * 2)

            # Subscreve também tipos 1 e 2 e depois remove seletivamente [1, 3, 4, 5, 6] mantendo apenas 2
            writer.write(_build_trace_subscription([1, 2]))
            await writer.drain()
            await _read_until_frames(
                reader,
                buf,
                lambda items: {_parse_mid0900_trace_type(f) for f in items if f.header.mid == 900}.issuperset({1, 2}),
            )

            writer.write(_build_trace_unsubscription([1, 3, 4, 5, 6]))
            await writer.drain()
            await _read_until_frames(reader, buf, lambda items: any(f.header.mid == 5 for f in items))

            # Drena frames anteriores e confirma que apenas TraceType=2 continua chegando
            await asyncio.sleep(0.15)
            while True:
                try:
                    chunk = await asyncio.wait_for(reader.read(4096), timeout=0.02)
                except asyncio.TimeoutError:
                    break
                if not chunk:
                    break
                buf.extend(chunk)
            extract_frames(buf)

            post_selective = await _read_until_frames(
                reader,
                buf,
                lambda items: sum(1 for f in items if f.header.mid == 900) >= 2,
            )
            self.assertEqual({_parse_mid0900_trace_type(f) for f in post_selective if f.header.mid == 900}, {2})

            # Assina MID 0901 explicitamente e cancela todas as curvas via curinga 999
            writer.write(_build_mid0008(901, 1) + _build_trace_unsubscription([]))
            await writer.drain()
            await _read_until_frames(
                reader,
                buf,
                lambda items: sum(1 for f in items if f.header.mid == 5) >= 2,
            )

            # Garante que MID 0901 continua ativo após cancelar MID 0900
            after_wildcard = await _read_until_frames(
                reader,
                buf,
                lambda items: sum(1 for f in items if f.header.mid == 901) >= 2,
            )
            self.assertTrue(any(f.header.mid == 901 for f in after_wildcard))

            # Cancela MID 0901
            writer.write(_build_mid0009(901))
            await writer.drain()
            await _read_until_frames(reader, buf, lambda items: any(f.header.mid == 5 for f in items))

            writer.write(build_ascii_frame(3, ""))
            await writer.drain()
            writer.close()
            await writer.wait_closed()
        finally:
            await controller.stop()

    async def test_trace_subscription_rejected_when_send_traces_disabled(self) -> None:
        config = ControllerConfig(
            name="NoTraceCtrl",
            host="127.0.0.1",
            port=0,
            require_subscription=True,
            send_traces=False,
        )
        controller = SimulatedController(config)
        await controller.start()

        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", controller.bound_port)
            buf = bytearray()

            writer.write(_build_mid0001(6))
            await writer.drain()
            await _read_until_frames(reader, buf, lambda items: any(f.header.mid == 2 for f in items))

            writer.write(_build_trace_subscription([1, 2]) + _build_mid0008(901, 1))
            await writer.drain()
            errors = await _read_until_frames(
                reader,
                buf,
                lambda items: sum(1 for f in items if f.header.mid == 4) >= 2,
            )
            self.assertEqual([f.ascii_payload for f in errors if f.header.mid == 4], ["000899", "000899"])

            writer.close()
            await writer.wait_closed()
        finally:
            await controller.stop()

    async def test_enable_and_disable_tool_commands_are_acknowledged(self) -> None:
        config = ControllerConfig(
            name="ToolCtrl",
            host="127.0.0.1",
            port=0,
            require_subscription=True,
        )
        controller = SimulatedController(config)
        await controller.start()

        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", controller.bound_port)
            buf = bytearray()

            writer.write(_build_mid0001(6))
            await writer.drain()
            await _read_until_frames(reader, buf, lambda items: any(f.header.mid == 2 for f in items))

            writer.write(build_ascii_frame(43, "") + build_ascii_frame(42, ""))
            await writer.drain()
            acknowledged = await _read_until_frames(
                reader,
                buf,
                lambda items: sum(1 for f in items if f.header.mid == 5) >= 2,
            )
            self.assertEqual([f.ascii_payload for f in acknowledged if f.header.mid == 5], ["0043", "0042"])

            writer.close()
            await writer.wait_closed()
        finally:
            await controller.stop()

    async def test_disabled_tool_pauses_streaming_and_enable_resumes(self) -> None:
        config = ControllerConfig(
            name="ToolGateCtrl",
            host="127.0.0.1",
            port=0,
            result_interval_seconds=0.05,
            result_jitter_seconds=0.0,
            require_subscription=True,
            alarm_probability=0.0,
            sample_count=10,
            send_traces=False,
            seed=7,
        )
        controller = SimulatedController(config)
        await controller.start()

        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", controller.bound_port)
            buf = bytearray()

            writer.write(_build_mid0001(6))
            await writer.drain()
            await _read_until_frames(reader, buf, lambda items: any(f.header.mid == 2 for f in items))

            # Assina resultados: o streaming inicia com a ferramenta habilitada por padrão.
            writer.write(build_ascii_frame(60, ""))
            await writer.drain()
            await _read_until_frames(reader, buf, lambda items: any(f.header.mid == 61 for f in items))

            # MID 42 desabilita a ferramenta; os resultados devem parar.
            writer.write(build_ascii_frame(42, ""))
            await writer.drain()
            await _read_until_frames(
                reader,
                buf,
                lambda items: any(f.header.mid == 5 and f.ascii_payload == "0042" for f in items),
            )

            await asyncio.sleep(0.2)
            paused = await _drain_available_frames(reader, buf)
            self.assertFalse(any(f.header.mid == 61 for f in paused))
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(reader.read(4096), timeout=0.25)

            # MID 43 reabilita a ferramenta; o streaming deve retomar.
            writer.write(build_ascii_frame(43, ""))
            await writer.drain()
            resumed = await _read_until_frames(
                reader,
                buf,
                lambda items: any(f.header.mid == 61 for f in items),
            )
            self.assertTrue(any(f.header.mid == 61 for f in resumed))

            writer.close()
            await writer.wait_closed()
        finally:
            await controller.stop()

    async def test_set_time_command_is_acknowledged(self) -> None:
        config = ControllerConfig(
            name="SetTimeCtrl",
            host="127.0.0.1",
            port=0,
            require_subscription=True,
        )
        controller = SimulatedController(config)
        await controller.start()

        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", controller.bound_port)
            buf = bytearray()

            writer.write(_build_mid0001(6))
            await writer.drain()
            await _read_until_frames(reader, buf, lambda items: any(f.header.mid == 2 for f in items))

            writer.write(build_ascii_frame(82, "2026-12-04:12:00:00", revision=1))
            await writer.drain()
            acknowledged = await _read_until_frames(
                reader,
                buf,
                lambda items: any(f.header.mid == 5 and f.ascii_payload == "0082" for f in items),
            )
            self.assertTrue(any(f.header.mid == 5 and f.ascii_payload == "0082" for f in acknowledged))

            writer.close()
            await writer.wait_closed()
        finally:
            await controller.stop()

    async def test_multi_station_independent_routing_and_tool_isolation(self) -> None:
        config = ControllerConfig(
            name="MultiIndepCtrl",
            host="127.0.0.1",
            port=0,
            require_subscription=True,
            send_traces=False,
            stations=(
                StationConfig(
                    station_id=1,
                    name="St-One",
                    cell_id=1,
                    mode=StationMode.INDEPENDENT,
                    result_interval_seconds=0.05,
                    result_jitter_seconds=0.0,
                    spindles=(
                        SpindleConfig(
                            spindle_id=1,
                            channel_id=1,
                            result_interval_seconds=0.05,
                            result_jitter_seconds=0.0,
                            tool_serial_number="TOOL-S1P1",
                            alarm_probability=0.0,
                            seed=11,
                        ),
                        SpindleConfig(
                            spindle_id=2,
                            channel_id=2,
                            result_interval_seconds=0.05,
                            result_jitter_seconds=0.0,
                            tool_serial_number="TOOL-S1P2",
                            alarm_probability=0.0,
                            seed=12,
                        ),
                    ),
                ),
                StationConfig(
                    station_id=2,
                    name="St-Two",
                    cell_id=2,
                    mode=StationMode.INDEPENDENT,
                    result_interval_seconds=0.05,
                    result_jitter_seconds=0.0,
                    spindles=(
                        SpindleConfig(
                            spindle_id=1,
                            channel_id=1,
                            result_interval_seconds=0.05,
                            result_jitter_seconds=0.0,
                            tool_serial_number="TOOL-S2P1",
                            alarm_probability=0.0,
                            seed=21,
                        ),
                    ),
                ),
            ),
        )
        controller = SimulatedController(config)
        await controller.start()

        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", controller.bound_port)
            buf = bytearray()

            writer.write(_build_mid0001(6))
            await writer.drain()
            await _read_until_frames(reader, buf, lambda items: any(f.header.mid == 2 for f in items))

            # Consulta tool data de Station=2, Spindle=1 -> deve retornar TOOL-S2P1
            writer.write(build_ascii_frame(40, "", revision=5, station_id=2, spindle_id=1))
            # Alvo inexistente Station=9, Spindle=1 -> deve retornar MID 0004 erro 01
            writer.write(build_ascii_frame(40, "", revision=5, station_id=9, spindle_id=1))
            await writer.drain()
            tool_replies = await _read_until_frames(
                reader,
                buf,
                lambda items: any(f.header.mid == 41 for f in items) and any(f.header.mid == 4 for f in items),
            )
            mid41 = next(f for f in tool_replies if f.header.mid == 41)
            self.assertEqual(mid41.header.station_id, 2)
            self.assertEqual(mid41.header.spindle_id, 1)
            self.assertIn("TOOL-S2P1", mid41.ascii_payload)
            mid4 = next(f for f in tool_replies if f.header.mid == 4)
            self.assertEqual(mid4.ascii_payload, "004001")

            # Assina MID 0060 somente na Station=1 (ambos os spindles 1 e 2)
            writer.write(build_ascii_frame(60, "", revision=1, station_id=1, spindle_id=0))
            await writer.drain()
            results = await _read_until_frames(
                reader,
                buf,
                lambda items: {(f.header.station_id, f.header.spindle_id) for f in items if f.header.mid == 61}.issuperset(
                    {(1, 1), (1, 2)}
                ),
            )
            self.assertTrue(all(f.header.station_id == 1 for f in results if f.header.mid == 61))

            # Desabilita apenas Station=1, Spindle=1 via MID 0042 -> Spindle=2 deve continuar enviando
            writer.write(build_ascii_frame(42, "", station_id=1, spindle_id=1))
            await writer.drain()
            await _read_until_frames(
                reader,
                buf,
                lambda items: any(f.header.mid == 5 and f.ascii_payload == "0042" for f in items),
            )
            await asyncio.sleep(0.15)
            await _drain_available_frames(reader, buf)
            post_disable = await _read_until_frames(
                reader,
                buf,
                lambda items: sum(1 for f in items if f.header.mid == 61) >= 3,
            )
            post_pairs = {(f.header.station_id, f.header.spindle_id) for f in post_disable if f.header.mid == 61}
            self.assertEqual(post_pairs, {(1, 2)})

            # Consulta último resultado filtrado para Station=1, Spindle=1 via MID 0064
            writer.write(build_ascii_frame(64, "0000000000", revision=6, station_id=1, spindle_id=1))
            await writer.drain()
            hist = await _read_until_frames(reader, buf, lambda items: any(f.header.mid == 65 for f in items))
            mid65 = next(f for f in hist if f.header.mid == 65)
            self.assertEqual(mid65.header.station_id, 1)
            self.assertEqual(mid65.header.spindle_id, 1)
            self.assertIn("TOOL-S1P1", mid65.ascii_payload)

            writer.close()
            await writer.wait_closed()
        finally:
            await controller.stop()

    async def test_synchronized_station_emits_mid0091_mid0101_mid1201_and_traces(self) -> None:
        config = ControllerConfig(
            name="SyncCtrl",
            host="127.0.0.1",
            port=0,
            require_subscription=True,
            send_traces=True,
            stations=(
                StationConfig(
                    station_id=1,
                    name="SyncStation",
                    cell_id=1,
                    mode=StationMode.SYNCHRONIZED,
                    result_interval_seconds=0.06,
                    result_jitter_seconds=0.0,
                    spindles=tuple(
                        SpindleConfig(
                            spindle_id=idx,
                            channel_id=idx,
                            torque_target=30.0 + idx,
                            sample_count=20,
                            alarm_probability=0.0,
                            seed=300 + idx,
                        )
                        for idx in (1, 2, 3)
                    ),
                ),
            ),
        )
        controller = SimulatedController(config)
        await controller.start()

        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", controller.bound_port)
            buf = bytearray()

            writer.write(_build_mid0001(6))
            await writer.drain()
            await _read_until_frames(reader, buf, lambda items: any(f.header.mid == 2 for f in items))

            # Subscreve 0090 (status), 0100 Rev 4 (result), 0060, 0900 [2], e 1201
            writer.write(
                build_ascii_frame(90, "", revision=1, station_id=1, spindle_id=0)
                + build_ascii_frame(100, "", revision=4, station_id=1, spindle_id=0)
                + build_ascii_frame(60, "", revision=1, station_id=1, spindle_id=0)
                + _build_trace_subscription([2])
                + _build_mid1201_subscription(True)
            )
            await writer.drain()

            received = await _read_until_frames(
                reader,
                buf,
                lambda items: (
                    sum(1 for f in items if f.header.mid == 5) >= 5
                    and any(f.header.mid == 91 for f in items)
                    and any(f.header.mid == 101 for f in items)
                    and sum(1 for f in items if f.header.mid == 61) >= 3
                    and sum(1 for f in items if f.header.mid == 900) >= 3
                    and any(f.header.mid == 1201 for f in items)
                    and sum(1 for f in items if f.header.mid == 1202) >= 3
                ),
            )

            mid91 = next(f for f in received if f.header.mid == 91)
            self.assertEqual(mid91.header.station_id, 1)
            self.assertEqual(mid91.header.spindle_id, 0)
            self.assertEqual(len(mid91.ascii_payload), 37 + 5 * 3)
            self.assertTrue(mid91.ascii_payload.startswith("0103"))

            mid101 = next(f for f in received if f.header.mid == 101)
            self.assertEqual(mid101.header.revision, 4)
            self.assertTrue(mid101.ascii_payload.startswith("0103"))
            self.assertTrue(mid101.ascii_payload.endswith("19001"))

            mid61_frames = [f for f in received if f.header.mid == 61][:3]
            self.assertEqual({f.header.spindle_id for f in mid61_frames}, {1, 2, 3})

            # Envia ACKs 0092/0102 e cancela com 0093/0103
            writer.write(
                build_ascii_frame(92, "", station_id=1)
                + build_ascii_frame(102, "", station_id=1)
                + build_ascii_frame(93, "", station_id=1)
                + build_ascii_frame(103, "", station_id=1)
            )
            await writer.drain()
            unsub_acks = await _read_until_frames(
                reader,
                buf,
                lambda items: (
                    any(f.header.mid == 5 and f.ascii_payload == "0093" for f in items)
                    and any(f.header.mid == 5 and f.ascii_payload == "0103" for f in items)
                ),
            )
            self.assertTrue(any(f.ascii_payload == "0093" for f in unsub_acks if f.header.mid == 5))

            await asyncio.sleep(0.15)
            await _drain_available_frames(reader, buf)
            after_unsub = await _read_until_frames(
                reader,
                buf,
                lambda items: sum(1 for f in items if f.header.mid == 61) >= 3,
            )
            self.assertFalse(any(f.header.mid in (91, 101) for f in after_unsub))

            writer.close()
            await writer.wait_closed()
        finally:
            await controller.stop()


if __name__ == "__main__":
    unittest.main()
