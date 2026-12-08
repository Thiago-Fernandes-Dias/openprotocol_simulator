"""Codificação, decodificação e enquadramento de mensagens Open Protocol 2.8.0."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import struct
from typing import Iterable, Sequence


HEADER_LENGTH = 20
TIMESTAMP_FORMAT = "%Y-%m-%d:%H:%M:%S"


class OpenProtocolFrameError(Exception):
    """Erro estrutural ao enquadrar ou interpretar um quadro Open Protocol."""

    def __init__(self, message: str, mid: int = 0, error_code: int = 1) -> None:
        super().__init__(message)
        self.mid = mid
        self.error_code = error_code


@dataclass(frozen=True, slots=True)
class OpenProtocolHeader:
    """Cabeçalho ASCII fixo de 20 bytes do Open Protocol."""

    length: int
    mid: int
    revision: int = 1
    no_ack_flag: str = " "
    station_id: int = 1
    spindle_id: int = 1
    sequence_number: int = 0
    number_of_parts: int = 0
    part_number: int = 0

    @classmethod
    def parse(cls, raw_header: bytes | str) -> OpenProtocolHeader:
        """Decodifica os 20 bytes iniciais do quadro Open Protocol."""
        text = raw_header.decode("ascii") if isinstance(raw_header, (bytes, bytearray)) else raw_header
        if len(text) < HEADER_LENGTH:
            raise OpenProtocolFrameError(
                f"Cabeçalho deve ter ao menos {HEADER_LENGTH} caracteres, recebido {len(text)}."
            )

        try:
            length = int(text[0:4])
            mid = int(text[4:8])
            rev_slice = text[8:11].strip()
            revision = int(rev_slice) if rev_slice else 1
            no_ack_flag = text[11]
            station_slice = text[12:14].strip()
            station_id = int(station_slice) if station_slice else 0
            spindle_slice = text[14:16].strip()
            spindle_id = int(spindle_slice) if spindle_slice else 0
            seq_slice = text[16:18].strip()
            sequence_number = int(seq_slice) if seq_slice else 0
            num_parts_char = text[18]
            number_of_parts = int(num_parts_char) if num_parts_char.isdigit() else 0
            part_num_char = text[19]
            part_number = int(part_num_char) if part_num_char.isdigit() else 0
        except ValueError as exc:
            raise OpenProtocolFrameError(f"Cabeçalho Open Protocol inválido: {text!r}") from exc

        return cls(
            length=length,
            mid=mid,
            revision=revision,
            no_ack_flag=no_ack_flag,
            station_id=station_id,
            spindle_id=spindle_id,
            sequence_number=sequence_number,
            number_of_parts=number_of_parts,
            part_number=part_number,
        )

    def serialize(self) -> str:
        """Serializa o cabeçalho em exatamente 20 caracteres ASCII."""
        no_ack = " " if self.no_ack_flag == "\x00" else self.no_ack_flag[0]
        seq_str = f"{self.sequence_number:02d}" if self.sequence_number > 0 else "  "
        parts_str = str(self.number_of_parts) if self.number_of_parts > 0 else " "
        part_str = str(self.part_number) if self.part_number > 0 else " "
        return (
            f"{self.length:04d}"
            f"{self.mid:04d}"
            f"{self.revision:03d}"
            f"{no_ack}"
            f"{_clamp_int(self.station_id, 0, 99):02d}"
            f"{_clamp_int(self.spindle_id, 0, 99):02d}"
            f"{seq_str}"
            f"{parts_str}"
            f"{part_str}"
        )


@dataclass(frozen=True, slots=True)
class OpenProtocolFrame:
    """Quadro Open Protocol completo após enquadramento no fluxo TCP."""

    header: OpenProtocolHeader
    ascii_payload: str
    binary_payload: bytes = b""
    raw_bytes: bytes = b""


@dataclass(frozen=True, slots=True)
class VariableField:
    """Campo variável codificado por PID para mensagens Open Protocol modernas (MID 0900/0901/1201/1202)."""

    parameter_id: int
    data_type: str
    unit: int
    step_number: int
    value: str

    def serialize(self) -> str:
        """Codifica o campo variável no layout de 17 bytes de metadados + valor."""
        if len(self.data_type) != 2:
            raise ValueError(f"data_type deve ter 2 caracteres, recebido {self.data_type!r}.")
        return (
            f"{self.parameter_id:05d}"
            f"{len(self.value):03d}"
            f"{self.data_type}"
            f"{self.unit:03d}"
            f"{self.step_number:04d}"
            f"{self.value}"
        )


def format_timestamp(timestamp: datetime) -> str:
    """Formata data/hora no padrão Open Protocol YYYY-MM-DD:HH:MM:SS."""
    return timestamp.strftime(TIMESTAMP_FORMAT)


def _clamp_int(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, value))


def _pad_ascii(value: str, width: int) -> str:
    return value[:width].ljust(width)


def build_ascii_frame(
    mid: int,
    payload: str = "",
    *,
    revision: int = 1,
    no_ack_flag: str = " ",
    station_id: int = 0,
    spindle_id: int = 0,
    sequence_number: int = 0,
    number_of_parts: int = 0,
    part_number: int = 0,
) -> bytes:
    """Monta um frame Open Protocol ASCII completo terminado em byte NUL (0x00)."""
    header = OpenProtocolHeader(
        length=HEADER_LENGTH + len(payload),
        mid=mid,
        revision=revision,
        no_ack_flag=no_ack_flag,
        station_id=station_id,
        spindle_id=spindle_id,
        sequence_number=sequence_number,
        number_of_parts=number_of_parts,
        part_number=part_number,
    )
    return f"{header.serialize()}{payload}\x00".encode("ascii")


def build_hybrid_frame(
    mid: int,
    ascii_payload: str,
    binary_payload: bytes,
    *,
    revision: int = 1,
    no_ack_flag: str = " ",
    station_id: int = 1,
    spindle_id: int = 1,
    sequence_number: int = 0,
) -> bytes:
    """Monta um frame híbrido (ex.: MID 0900) com separador NUL entre ASCII e binário e NUL final."""
    body = ascii_payload.encode("ascii") + b"\x00" + binary_payload
    header = OpenProtocolHeader(
        length=HEADER_LENGTH + len(body),
        mid=mid,
        revision=revision,
        no_ack_flag=no_ack_flag,
        station_id=station_id,
        spindle_id=spindle_id,
        sequence_number=sequence_number,
    )
    return header.serialize().encode("ascii") + body + b"\x00"


def extract_frames(buffer: bytearray) -> tuple[list[OpenProtocolFrame], list[OpenProtocolFrameError]]:
    """Extrai quadros completos de um buffer TCP acumulado, tolerando fragmentação e múltiplos quadros."""
    frames: list[OpenProtocolFrame] = []
    errors: list[OpenProtocolFrameError] = []

    while len(buffer) >= HEADER_LENGTH:
        while buffer and buffer[0] == 0:
            del buffer[0]
        if len(buffer) < HEADER_LENGTH:
            break

        length_bytes = bytes(buffer[0:4])
        try:
            length_text = length_bytes.decode("ascii")
            total_length = int(length_text)
        except (UnicodeDecodeError, ValueError):
            del buffer[0]
            errors.append(
                OpenProtocolFrameError(
                    f"Comprimento Open Protocol inválido: {length_bytes!r}.",
                    mid=0,
                    error_code=1,
                )
            )
            continue

        if total_length < HEADER_LENGTH:
            del buffer[0]
            errors.append(
                OpenProtocolFrameError(
                    f"Comprimento menor que {HEADER_LENGTH}: {total_length}.",
                    mid=0,
                    error_code=1,
                )
            )
            continue

        if len(buffer) < total_length:
            break

        frame_bytes = bytes(buffer[0:total_length])
        consume_length = total_length
        if len(buffer) >= total_length + 1 and buffer[total_length] == 0:
            consume_length += 1

        try:
            header = OpenProtocolHeader.parse(frame_bytes[0:HEADER_LENGTH])
        except OpenProtocolFrameError as err:
            del buffer[0:consume_length]
            errors.append(err)
            continue

        payload_bytes = frame_bytes[HEADER_LENGTH:]
        if header.mid == 900 and b"\x00" in payload_bytes:
            nul_index = payload_bytes.index(0)
            ascii_payload = payload_bytes[:nul_index].decode("ascii", errors="replace")
            binary_payload = payload_bytes[nul_index + 1 :]
        else:
            ascii_payload = payload_bytes.decode("ascii", errors="replace")
            binary_payload = b""

        frames.append(
            OpenProtocolFrame(
                header=header,
                ascii_payload=ascii_payload,
                binary_payload=binary_payload,
                raw_bytes=frame_bytes,
            )
        )
        del buffer[0:consume_length]

    return frames, errors


def build_mid0002(
    *,
    revision: int = 6,
    cell_id: int = 1,
    channel_id: int = 1,
    controller_name: str = "PythonPF6000",
    supplier_code: str = "ACT",
    open_protocol_version: str = "2.8.0",
    controller_sw_version: str = "W14.12.0",
    tool_sw_version: str = "TOOL-1.0.0",
    rbu_type: str = "RBU-SIM",
    serial_number: str = "SIM0000001",
    system_type: int = 3,
    system_subtype: int = 1,
    sequence_number_support: bool = False,
    linking_support: bool = False,
    station_id: int = 1,
    station_name: str = "Station 1",
    client_id: int = 1,
    spindle_id: int | None = None,
) -> bytes:
    """Constrói MID 0002 (Communication Start Acknowledge) nas revisões 1 a 6."""
    effective_revision = _clamp_int(revision, 1, 6)
    parts = [
        f"01{_clamp_int(cell_id, 0, 9999):04d}",
        f"02{_clamp_int(channel_id, 0, 99):02d}",
        f"03{_pad_ascii(controller_name, 25)}",
    ]

    if effective_revision >= 2:
        parts.append(f"04{_pad_ascii(supplier_code, 3)}")

    if effective_revision >= 3:
        parts.extend(
            [
                f"05{_pad_ascii(open_protocol_version, 19)}",
                f"06{_pad_ascii(controller_sw_version, 19)}",
                f"07{_pad_ascii(tool_sw_version, 19)}",
            ]
        )

    if effective_revision >= 4:
        parts.extend(
            [
                f"08{_pad_ascii(rbu_type, 24)}",
                f"09{_pad_ascii(serial_number, 10)}",
            ]
        )

    if effective_revision >= 5:
        parts.extend(
            [
                f"10{_clamp_int(system_type, 0, 999):03d}",
                f"11{_clamp_int(system_subtype, 0, 999):03d}",
            ]
        )

    if effective_revision >= 6:
        parts.extend(
            [
                f"12{'1' if sequence_number_support else '0'}",
                f"13{'1' if linking_support else '0'}",
                f"14{_clamp_int(station_id, 0, 9999999999):010d}",
                f"15{_pad_ascii(station_name, 25)}",
                f"16{_clamp_int(client_id, 0, 9):01d}",
            ]
        )

    return build_ascii_frame(
        2,
        "".join(parts),
        revision=effective_revision,
        station_id=station_id,
        spindle_id=channel_id if spindle_id is None else spindle_id,
    )


def build_mid0004(failed_mid: int, error_code: int, *, station_id: int = 1, spindle_id: int = 1) -> bytes:
    """Constrói MID 0004 (Command Error)."""
    payload = f"{_clamp_int(failed_mid, 0, 9999):04d}{_clamp_int(error_code, 0, 99):02d}"
    return build_ascii_frame(4, payload, revision=1, station_id=station_id, spindle_id=spindle_id)


def build_mid0005(accepted_mid: int, *, station_id: int = 1, spindle_id: int = 1) -> bytes:
    """Constrói MID 0005 (Command Accepted)."""
    payload = f"{_clamp_int(accepted_mid, 0, 9999):04d}"
    return build_ascii_frame(5, payload, revision=1, station_id=station_id, spindle_id=spindle_id)


def build_mid0041(
    *,
    revision: int = 5,
    tool_serial_number: str = "SIMTOOL0001",
    number_of_tightenings: int = 1000,
    last_calibration_date: datetime | None = None,
    controller_serial_number: str = "SIM0000001",
    calibration_value: float = 35.50,
    last_service_date: datetime | None = None,
    tightenings_since_service: int = 250,
    tool_type: int = 4,
    motor_size: int = 62,
    open_end_data: str = "000",
    controller_sw_version: str = "W14.12.0",
    tool_max_torque: float = 125.00,
    gear_ratio: float = 16.50,
    tool_full_speed: float = 450.00,
    primary_tool: int = 1,
    tool_model: str = "ETV ST61-50",
    station_id: int = 1,
    spindle_id: int = 1,
) -> bytes:
    """Constrói MID 0041 (Tool Data Upload Reply) nas revisões 1 a 5."""
    effective_revision = _clamp_int(revision, 1, 5)
    now = datetime.now()
    cal_ts = format_timestamp(last_calibration_date or now)
    srv_ts = format_timestamp(last_service_date or now)

    parts = [
        f"01{_pad_ascii(tool_serial_number, 14)}",
        f"02{_clamp_int(number_of_tightenings, 0, 9999999999):010d}",
        f"03{cal_ts}",
        f"04{_pad_ascii(controller_serial_number, 10)}",
    ]

    if effective_revision >= 2:
        parts.extend(
            [
                f"05{_clamp_int(round(calibration_value * 100), 0, 999999):06d}",
                f"06{srv_ts}",
                f"07{_clamp_int(tightenings_since_service, 0, 9999999999):010d}",
                f"08{_clamp_int(tool_type, 0, 99):02d}",
                f"09{_clamp_int(motor_size, 0, 99):02d}",
                f"10{_pad_ascii(open_end_data, 3)}",
                f"11{_pad_ascii(controller_sw_version, 19)}",
            ]
        )

    if effective_revision >= 3:
        parts.extend(
            [
                f"12{_clamp_int(round(tool_max_torque * 100), 0, 999999):06d}",
                f"13{_clamp_int(round(gear_ratio * 100), 0, 999999):06d}",
                f"14{_clamp_int(round(tool_full_speed * 100), 0, 999999):06d}",
            ]
        )

    if effective_revision >= 4:
        parts.append(f"15{_clamp_int(primary_tool, 0, 99):02d}")

    if effective_revision >= 5:
        parts.append(f"16{_pad_ascii(tool_model, 12)}")

    return build_ascii_frame(
        41,
        "".join(parts),
        revision=effective_revision,
        station_id=station_id,
        spindle_id=spindle_id,
    )


def build_mid0061(
    *,
    revision: int = 1,
    cell_id: int = 1,
    channel_id: int = 1,
    controller_name: str = "PythonPF6000",
    vin: str = "VIN00000000000001",
    job_id: int = 1,
    parameter_set_id: int = 1,
    batch_size: int = 10,
    batch_counter: int = 1,
    tightening_status: int = 1,
    torque_status: int = 1,
    angle_status: int = 1,
    torque_min_limit: float = 10.0,
    torque_max_limit: float = 20.0,
    torque_target: float = 15.0,
    final_torque: float = 15.2,
    angle_min_limit: float = 30.0,
    angle_max_limit: float = 180.0,
    angle_target: float = 90.0,
    final_angle: float = 92.0,
    timestamp: datetime | None = None,
    pset_change_date: datetime | None = None,
    batch_status: int = 1,
    tightening_id: int = 1,
    tool_serial_number: str = "SIMTOOL0001",
    no_ack: bool = False,
    sequence_number: int = 0,
    station_id: int | None = None,
    spindle_id: int | None = None,
) -> bytes:
    """Constrói MID 0061 (Last Tightening Result) contendo medições de torque e ângulo (Rev 1, 2-6 ou 999)."""
    now = timestamp or datetime.now()
    ts_str = format_timestamp(now)
    pset_ts_str = format_timestamp(pset_change_date or now)

    tq_min = _clamp_int(round(torque_min_limit * 100), 0, 999999)
    tq_max = _clamp_int(round(torque_max_limit * 100), 0, 999999)
    tq_tgt = _clamp_int(round(torque_target * 100), 0, 999999)
    tq_val = _clamp_int(round(final_torque * 100), 0, 999999)

    ang_min = _clamp_int(round(angle_min_limit), 0, 99999)
    ang_max = _clamp_int(round(angle_max_limit), 0, 99999)
    ang_tgt = _clamp_int(round(angle_target), 0, 99999)
    ang_val = _clamp_int(round(final_angle), 0, 99999)

    tq_id_10 = tightening_id % 10_000_000_000
    no_ack_char = "1" if no_ack else " "
    hdr_station = cell_id if station_id is None else station_id
    hdr_spindle = channel_id if spindle_id is None else spindle_id

    if revision == 999:
        payload = (
            f"{_pad_ascii(vin, 25)}"
            f"{_clamp_int(job_id, 0, 99):02d}"
            f"{_clamp_int(parameter_set_id, 0, 999):03d}"
            f"{_clamp_int(batch_size, 0, 9999):04d}"
            f"{_clamp_int(batch_counter, 0, 9999):04d}"
            f"{_clamp_int(batch_status, 0, 2):01d}"
            f"{_clamp_int(tightening_status, 0, 1):01d}"
            f"{_clamp_int(torque_status, 0, 2):01d}"
            f"{_clamp_int(angle_status, 0, 2):01d}"
            f"{tq_val:06d}"
            f"{ang_val:05d}"
            f"{ts_str}"
            f"{pset_ts_str}"
            f"{tq_id_10:010d}"
        )
        return build_ascii_frame(
            61,
            payload,
            revision=999,
            no_ack_flag=no_ack_char,
            station_id=hdr_station,
            spindle_id=hdr_spindle,
            sequence_number=sequence_number,
        )

    if revision <= 1:
        payload = "".join(
            [
                f"01{_clamp_int(cell_id, 0, 9999):04d}",
                f"02{_clamp_int(channel_id, 0, 99):02d}",
                f"03{_pad_ascii(controller_name, 25)}",
                f"04{_pad_ascii(vin, 25)}",
                f"05{_clamp_int(job_id, 0, 99):02d}",
                f"06{_clamp_int(parameter_set_id, 0, 999):03d}",
                f"07{_clamp_int(batch_size, 0, 9999):04d}",
                f"08{_clamp_int(batch_counter, 0, 9999):04d}",
                f"09{_clamp_int(tightening_status, 0, 1):01d}",
                f"10{_clamp_int(torque_status, 0, 2):01d}",
                f"11{_clamp_int(angle_status, 0, 2):01d}",
                f"12{tq_min:06d}",
                f"13{tq_max:06d}",
                f"14{tq_tgt:06d}",
                f"15{tq_val:06d}",
                f"16{ang_min:05d}",
                f"17{ang_max:05d}",
                f"18{ang_tgt:05d}",
                f"19{ang_val:05d}",
                f"20{ts_str}",
                f"21{pset_ts_str}",
                f"22{_clamp_int(batch_status, 0, 2):01d}",
                f"23{tq_id_10:010d}",
            ]
        )
        return build_ascii_frame(
            61,
            payload,
            revision=1,
            no_ack_flag=no_ack_char,
            station_id=hdr_station,
            spindle_id=hdr_spindle,
            sequence_number=sequence_number,
        )

    effective_revision = _clamp_int(revision, 2, 7)
    payload = "".join(
        [
            f"01{_clamp_int(cell_id, 0, 9999):04d}",
            f"02{_clamp_int(channel_id, 0, 99):02d}",
            f"03{_pad_ascii(controller_name, 25)}",
            f"04{_pad_ascii(vin, 25)}",
            f"05{_clamp_int(job_id, 0, 9999):04d}",
            f"06{_clamp_int(parameter_set_id, 0, 999):03d}",
            f"0701",
            f"0800001",
            f"09{_clamp_int(batch_size, 0, 9999):04d}",
            f"10{_clamp_int(batch_counter, 0, 9999):04d}",
            f"11{_clamp_int(tightening_status, 0, 1):01d}",
            f"12{_clamp_int(batch_status, 0, 2):01d}",
            f"13{_clamp_int(torque_status, 0, 2):01d}",
            f"14{_clamp_int(angle_status, 0, 2):01d}",
            "151",
            "161",
            "171",
            "181",
            "190",
            "200000000000",
            f"21{tq_min:06d}",
            f"22{tq_max:06d}",
            f"23{tq_tgt:06d}",
            f"24{tq_val:06d}",
            f"25{ang_min:05d}",
            f"26{ang_max:05d}",
            f"27{ang_tgt:05d}",
            f"28{ang_val:05d}",
            "2900000",
            "3000000",
            "3100000",
            "32000",
            "33000",
            "34000",
            "35000000",
            "36000000",
            "37000000",
            "38000000",
            "39000000",
            "40000000",
            f"41{tq_id_10:010d}",
            "4200000",
            "4300000",
            f"44{_pad_ascii(tool_serial_number, 14)}",
            f"45{ts_str}",
            f"46{pset_ts_str}",
            f"47{_pad_ascii('PSET-' + str(parameter_set_id), 25)}",
            "480",
            "4900",
            f"50{_pad_ascii('', 25)}",
            f"51{_pad_ascii('', 25)}",
            f"52{_pad_ascii('', 25)}",
            "530001",
            "54000000",
            "550000000000",
            "560000000",
            "570000000",
        ]
    )
    return build_ascii_frame(
        61,
        payload,
        revision=effective_revision,
        no_ack_flag=no_ack_char,
        station_id=hdr_station,
        spindle_id=hdr_spindle,
        sequence_number=sequence_number,
    )


def build_mid0065(
    *,
    revision: int = 1,
    tightening_id: int = 1,
    vin: str = "VIN00000000000001",
    job_id: int = 1,
    parameter_set_id: int = 1,
    batch_size: int = 10,
    batch_counter: int = 1,
    tightening_status: int = 1,
    torque_status: int = 1,
    angle_status: int = 1,
    final_torque: float = 15.2,
    final_angle: float = 92.0,
    timestamp: datetime | None = None,
    batch_status: int = 1,
    tool_serial_number: str = "SIMTOOL0001",
    station_id: int = 1,
    station_name: str = "Station 1",
    channel_id: int = 1,
    spindle_id: int | None = None,
) -> bytes:
    """Constrói MID 0065 (Old Tightening Result Upload Reply) em resposta ao MID 0064."""
    ts_str = format_timestamp(timestamp or datetime.now())
    tq_id_10 = tightening_id % 10_000_000_000
    tq_val = _clamp_int(round(final_torque * 100), 0, 999999)
    ang_val = _clamp_int(round(final_angle), 0, 99999)
    hdr_spindle = channel_id if spindle_id is None else spindle_id

    if revision <= 1:
        payload = "".join(
            [
                f"01{tq_id_10:010d}",
                f"02{_pad_ascii(vin, 25)}",
                f"03{_clamp_int(parameter_set_id, 0, 999):03d}",
                f"04{_clamp_int(batch_counter, 0, 9999):04d}",
                f"05{_clamp_int(tightening_status, 0, 1):01d}",
                f"06{_clamp_int(torque_status, 0, 2):01d}",
                f"07{_clamp_int(angle_status, 0, 2):01d}",
                f"08{tq_val:06d}",
                f"09{ang_val:05d}",
                f"10{ts_str}",
                f"11{_clamp_int(batch_status, 0, 2):01d}",
            ]
        )
        return build_ascii_frame(65, payload, revision=1, station_id=station_id, spindle_id=hdr_spindle)

    payload = "".join(
        [
            f"01{tq_id_10:010d}",
            f"02{_pad_ascii(vin, 25)}",
            f"03{_clamp_int(job_id, 0, 9999):04d}",
            f"04{_clamp_int(parameter_set_id, 0, 999):03d}",
            "0501",
            "0600001",
            f"07{_clamp_int(batch_size, 0, 9999):04d}",
            f"08{_clamp_int(batch_counter, 0, 9999):04d}",
            f"09{_clamp_int(tightening_status, 0, 1):01d}",
            f"10{_clamp_int(batch_status, 0, 2):01d}",
            f"11{_clamp_int(torque_status, 0, 2):01d}",
            f"12{_clamp_int(angle_status, 0, 2):01d}",
            "131",
            "141",
            "151",
            "161",
            "170",
            "180000000000",
            f"19{tq_val:06d}",
            f"20{ang_val:05d}",
            "2100000",
            "22000",
            "23000000",
            "24000000",
            "2500000",
            "2600000",
            f"27{_pad_ascii(tool_serial_number, 14)}",
            f"28{ts_str}",
            "290",
            "3000",
            f"31{_pad_ascii('', 25)}",
            f"32{_pad_ascii('', 25)}",
            f"33{_pad_ascii('', 25)}",
            "340001",
            "35000000",
            "360000000000",
            f"37{_clamp_int(station_id, 0, 9999999999):010d}",
            f"38{_pad_ascii(station_name, 25)}",
        ]
    )
    return build_ascii_frame(65, payload, revision=_clamp_int(revision, 2, 6), station_id=station_id, spindle_id=hdr_spindle)


def build_mid0071(
    *,
    revision: int = 1,
    error_code: str = "E404",
    controller_ready: bool = True,
    tool_ready: bool = True,
    timestamp: datetime | None = None,
    alarm_text: str = "Simulated controller warning",
    station_id: int = 1,
    spindle_id: int = 1,
    no_ack: bool = False,
) -> bytes:
    """Constrói MID 0071 (Alarm) nas revisões 1 ou 2."""
    ts_str = format_timestamp(timestamp or datetime.now())
    no_ack_char = "1" if no_ack else " "
    ctrl_flag = "1" if controller_ready else "0"
    tool_flag = "1" if tool_ready else "0"

    if revision <= 1:
        payload = f"01{_pad_ascii(error_code, 4)}02{ctrl_flag}03{tool_flag}04{ts_str}"
        return build_ascii_frame(
            71,
            payload,
            revision=1,
            no_ack_flag=no_ack_char,
            station_id=station_id,
            spindle_id=spindle_id,
        )

    payload = (
        f"01{_pad_ascii(error_code, 5)}"
        f"02{ctrl_flag}"
        f"03{tool_flag}"
        f"04{ts_str}"
        f"05{_pad_ascii(alarm_text, 50)}"
    )
    return build_ascii_frame(
        71,
        payload,
        revision=2,
        no_ack_flag=no_ack_char,
        station_id=station_id,
        spindle_id=spindle_id,
    )


@dataclass(frozen=True, slots=True)
class MultiSpindleEntry:
    """Medição consolidada de um spindle individual para mensagens MID 0091 e MID 0101."""

    spindle_number: int
    channel_id: int
    overall_status: int
    torque_status: int = 1
    final_torque: float = 0.0
    angle_status: int = 1
    final_angle: float = 0.0


def build_mid0091(
    *,
    sync_tightening_id: int,
    timestamp: datetime | None,
    sync_overall_status: int,
    spindles: Sequence[MultiSpindleEntry],
    revision: int = 1,
    station_id: int = 1,
    spindle_id: int = 0,
    no_ack: bool = False,
    sequence_number: int = 0,
) -> bytes:
    """Constrói MID 0091 (Multi-spindle status) na revisão 1."""
    if not spindles:
        raise ValueError("MID 0091 exige ao menos 1 spindle.")

    ts_str = format_timestamp(timestamp or datetime.now())
    spindle_list = "".join(
        f"{_clamp_int(entry.spindle_number, 1, 99):02d}"
        f"{_clamp_int(entry.channel_id, 1, 99):02d}"
        f"{1 if entry.overall_status == 1 else 0:01d}"
        for entry in spindles
    )
    payload = (
        f"01{_clamp_int(len(spindles), 1, 99):02d}"
        f"02{sync_tightening_id % 65536:05d}"
        f"03{ts_str}"
        f"04{1 if sync_overall_status == 1 else 0:01d}"
        f"05{spindle_list}"
    )
    return build_ascii_frame(
        91,
        payload,
        revision=1 if revision <= 1 else _clamp_int(revision, 1, 1),
        no_ack_flag="1" if no_ack else " ",
        station_id=station_id,
        spindle_id=spindle_id,
        sequence_number=sequence_number,
    )


def build_mid0101(
    *,
    revision: int = 1,
    vin: str = "VIN00000000000001",
    job_id: int = 1,
    parameter_set_id: int = 1,
    batch_size: int = 10,
    batch_counter: int = 1,
    batch_status: int = 1,
    torque_min_limit: float = 10.0,
    torque_max_limit: float = 20.0,
    torque_target: float = 15.0,
    angle_min_limit: float = 30.0,
    angle_max_limit: float = 180.0,
    angle_target: float = 90.0,
    pset_change_date: datetime | None = None,
    timestamp: datetime | None = None,
    sync_tightening_id: int = 1,
    sync_overall_status: int = 1,
    spindles: Sequence[MultiSpindleEntry] = (),
    system_subtype: int = 1,
    station_id: int = 1,
    spindle_id: int = 0,
    no_ack: bool = False,
    sequence_number: int = 0,
) -> bytes:
    """Constrói MID 0101 (Multi-spindle result) nas revisões 1 a 4."""
    if not spindles:
        raise ValueError("MID 0101 exige ao menos 1 spindle.")

    effective_revision = _clamp_int(revision, 1, 4)
    now = timestamp or datetime.now()
    ts_str = format_timestamp(now)
    pset_ts_str = format_timestamp(pset_change_date or now)

    tq_min = _clamp_int(round(torque_min_limit * 100), 0, 999999)
    tq_max = _clamp_int(round(torque_max_limit * 100), 0, 999999)
    tq_tgt = _clamp_int(round(torque_target * 100), 0, 999999)

    ang_min = _clamp_int(round(angle_min_limit), 0, 99999)
    ang_max = _clamp_int(round(angle_max_limit), 0, 99999)
    ang_tgt = _clamp_int(round(angle_target), 0, 99999)

    spindle_blocks = "".join(
        f"{_clamp_int(entry.spindle_number, 1, 99):02d}"
        f"{_clamp_int(entry.channel_id, 1, 99):02d}"
        f"{1 if entry.overall_status == 1 else 0:01d}"
        f"{_clamp_int(entry.torque_status, 0, 2):01d}"
        f"{_clamp_int(round(entry.final_torque * 100), 0, 999999):06d}"
        f"{_clamp_int(entry.angle_status, 0, 2):01d}"
        f"{_clamp_int(round(entry.final_angle), 0, 99999):05d}"
        for entry in spindles
    )

    parts = [
        f"01{_clamp_int(len(spindles), 1, 99):02d}",
        f"02{_pad_ascii(vin, 25)}",
        f"03{_clamp_int(job_id, 0, 99):02d}",
        f"04{_clamp_int(parameter_set_id, 0, 999):03d}",
        f"05{_clamp_int(batch_size, 0, 9999):04d}",
        f"06{_clamp_int(batch_counter, 0, 9999):04d}",
        f"07{_clamp_int(batch_status, 0, 2):01d}",
        f"08{tq_min:06d}",
        f"09{tq_max:06d}",
        f"10{tq_tgt:06d}",
        f"11{ang_min:05d}",
        f"12{ang_max:05d}",
        f"13{ang_tgt:05d}",
        f"14{pset_ts_str}",
        f"15{ts_str}",
        f"16{sync_tightening_id % 65536:05d}",
        f"17{1 if sync_overall_status == 1 else 0:01d}",
        f"18{spindle_blocks}",
    ]
    if effective_revision >= 4:
        parts.append(f"19{_clamp_int(system_subtype, 0, 999):03d}")

    return build_ascii_frame(
        101,
        "".join(parts),
        revision=effective_revision,
        no_ack_flag="1" if no_ack else " ",
        station_id=station_id,
        spindle_id=spindle_id,
        sequence_number=sequence_number,
    )


def build_mid0901(
    *,
    result_data_identifier: int,
    timestamp: datetime,
    torque_min_limit: float,
    torque_max_limit: float,
    angle_min_limit: float,
    angle_max_limit: float,
    station_id: int = 1,
    spindle_id: int = 1,
    no_ack: bool = False,
) -> bytes:
    """Constrói MID 0901 (Trace Plotting Parameter Message) com limites de torque e ângulo."""
    fields = [
        VariableField(2003, "F ", 1, 0, f"{torque_min_limit:08.2f}"),
        VariableField(2002, "F ", 1, 0, f"{torque_max_limit:08.2f}"),
        VariableField(2013, "F ", 50, 0, f"{angle_min_limit:08.1f}"),
        VariableField(2012, "F ", 50, 0, f"{angle_max_limit:08.1f}"),
    ]
    payload = (
        f"{result_data_identifier % 10_000_000_000:010d}"
        f"{format_timestamp(timestamp)}"
        f"{len(fields):03d}"
        + "".join(field.serialize() for field in fields)
    )
    return build_ascii_frame(
        901,
        payload,
        revision=1,
        no_ack_flag="1" if no_ack else " ",
        station_id=station_id,
        spindle_id=spindle_id,
    )


def build_mid0900(
    *,
    result_data_identifier: int,
    timestamp: datetime,
    trace_type: int,
    samples: Iterable[int],
    sample_time_ms: int = 1,
    coefficient_division: int = 100,
    transducer_type: int = 1,
    unit_id: int = 1,
    revision: int = 1,
    station_id: int = 1,
    spindle_id: int = 1,
    no_ack: bool = False,
) -> bytes:
    """Constrói MID 0900 (Trace Curve Data) com metadados ASCII e amostras int16 Big-Endian."""
    sample_list = [_clamp_int(int(sample), -32768, 32767) for sample in samples]
    sample_count = len(sample_list)
    if sample_count == 0:
        raise ValueError("MID 0900 exige ao menos 1 amostra.")

    data_fields = [
        VariableField(2213, "UI", 0, 0, f"{coefficient_division:03d}" if coefficient_division < 1000 else str(coefficient_division))
    ]
    time_value = f"{_clamp_int(sample_time_ms, 1, 999):03d}"
    resolution = (
        f"{0:05d}"
        f"{sample_count - 1:05d}"
        f"{len(time_value):03d}"
        "UI"
        "202"
        f"{time_value}"
    )

    ascii_part = (
        f"{result_data_identifier % 10_000_000_000:010d}"
        f"{format_timestamp(timestamp)}"
        f"{len(data_fields):03d}"
        + "".join(field.serialize() for field in data_fields)
        + f"{_clamp_int(trace_type, 1, 6):02d}"
        + f"{_clamp_int(transducer_type, 0, 99):02d}"
        + f"{_clamp_int(unit_id, 0, 999):03d}"
        + "000"
        + "001"
        + resolution
        + f"{sample_count:05d}"
    )
    binary_part = struct.pack(f">{sample_count}h", *sample_list)
    return build_hybrid_frame(
        900,
        ascii_part,
        binary_part,
        revision=revision,
        no_ack_flag="1" if no_ack else " ",
        station_id=station_id,
        spindle_id=spindle_id,
    )


def build_mid1201(
    *,
    result_data_identifier: int,
    timestamp: datetime,
    tightening_status: int,
    vin: str,
    parameter_set_id: int,
    total_messages: int = 2,
    message_number: int = 1,
    object_id: int = 1,
    revision: int = 1,
    station_id: int = 1,
    spindle_id: int = 1,
    no_ack: bool = False,
    object_statuses: Sequence[tuple[int, int]] | None = None,
) -> bytes:
    """Constrói MID 1201 (Operation Result Overall Data)."""
    fields = [
        VariableField(10, "S ", 0, 0, _pad_ascii(vin, 25)),
        VariableField(1000, "UI", 0, 0, f"{_clamp_int(parameter_set_id, 0, 999):03d}"),
    ]
    status_char = "1" if tightening_status == 1 else "0"
    if total_messages > 1:
        if object_statuses:
            entries = "".join(
                f"{_clamp_int(obj_id, 0, 9999):04d}{1 if status == 1 else 0}"
                for obj_id, status in object_statuses
            )
            objects_part = f"{len(object_statuses):03d}{entries}"
        else:
            objects_part = f"{1:03d}{_clamp_int(object_id, 0, 9999):04d}{status_char}"
    else:
        objects_part = "000"

    payload = (
        f"{_clamp_int(total_messages, 1, 999):03d}"
        f"{_clamp_int(message_number, 1, 999):03d}"
        f"{result_data_identifier % 10_000_000_000:010d}"
        f"{format_timestamp(timestamp)}"
        f"{status_char}"
        "00"
        f"{objects_part}"
        f"{len(fields):03d}"
        + "".join(field.serialize() for field in fields)
    )
    return build_ascii_frame(
        1201,
        payload,
        revision=revision,
        no_ack_flag="1" if no_ack else " ",
        station_id=station_id,
        spindle_id=spindle_id,
    )


def build_mid1202(
    *,
    result_data_identifier: int,
    final_torque: float,
    final_angle: float,
    tightening_status: int,
    total_messages: int = 2,
    message_number: int = 2,
    object_id: int = 1,
    revision: int = 1,
    station_id: int = 1,
    spindle_id: int = 1,
    no_ack: bool = False,
) -> bytes:
    """Constrói MID 1202 (Operation Result Object Data) com medições de torque e ângulo."""
    fields = [
        VariableField(2001, "F ", 1, 0, f"{final_torque:08.2f}"),
        VariableField(2011, "F ", 50, 0, f"{final_angle:07.1f}"),
        VariableField(1400, "UI", 0, 0, "1" if tightening_status == 1 else "0"),
    ]
    payload = (
        f"{_clamp_int(total_messages, 1, 999):03d}"
        f"{_clamp_int(message_number, 1, 999):03d}"
        f"{result_data_identifier % 10_000_000_000:010d}"
        f"{_clamp_int(object_id, 0, 9999):04d}"
        f"{len(fields):03d}"
        + "".join(field.serialize() for field in fields)
    )
    return build_ascii_frame(
        1202,
        payload,
        revision=revision,
        no_ack_flag="1" if no_ack else " ",
        station_id=station_id,
        spindle_id=spindle_id,
    )


def build_mid9999(*, station_id: int = 1, spindle_id: int = 1) -> bytes:
    """Constrói MID 9999 (Keep-Alive)."""
    return build_ascii_frame(9999, "", revision=1, station_id=station_id, spindle_id=spindle_id)
