"""上位机通信协议实现。

帧格式见仓库根目录的 ``PROTOCOL.md``：``AA 55 | LENGTH | COMMAND | PAYLOAD | CHECKSUM``，
其中 LENGTH 覆盖 ``COMMAND + PAYLOAD``，CHECKSUM 为 LENGTH 起的累加和低 8 位。
``Packet.encode`` 负责封包，``StreamParser`` 负责把任意切分的字节流还原成帧。
"""

from dataclasses import dataclass
from enum import IntEnum
from typing import List


HEADER = b"\xAA\x55"
MAX_BODY_LENGTH = 64


class Command(IntEnum):
    WASTE_RESULT = 0x01
    ACK = 0x02
    ACTION_DONE = 0x03
    BIN_FULL = 0x04
    START_COMPRESS = 0x05
    HEARTBEAT = 0x06
    ERROR = 0x7F


class WasteType(IntEnum):
    HAZARDOUS = 0x01
    OTHER = 0x02
    RECYCLABLE = 0x03
    KITCHEN = 0x04


WASTE_NAMES = {
    WasteType.RECYCLABLE: "可回收垃圾",
    WasteType.KITCHEN: "厨余垃圾",
    WasteType.HAZARDOUS: "有害垃圾",
    WasteType.OTHER: "其他垃圾",
}


@dataclass(frozen=True)
class Packet:
    command: Command
    payload: bytes = b""

    def encode(self) -> bytes:
        length = 1 + len(self.payload)
        if not 1 <= length <= MAX_BODY_LENGTH:
            raise ValueError(
                "PAYLOAD 长度 {} 非法：LENGTH 必须在 1~{} 之间".format(
                    len(self.payload), MAX_BODY_LENGTH
                )
            )
        body = bytes([length, int(self.command)]) + self.payload
        checksum = sum(body) & 0xFF
        return HEADER + body + bytes([checksum])


class StreamParser:
    """把任意分片的 TCP/串口字节流增量解析为 Packet。"""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self.error_count = 0

    def reset(self) -> None:
        self._buffer.clear()
        self.error_count = 0

    def feed(self, data: bytes) -> List[Packet]:
        """把任意分片的字节流解析成完整帧。

        循环处理三种情况：数据不够一帧就留着等下次；帧头前有噪声就切掉；
        校验错误只丢 1 字节重新找帧头，避免连带吞掉后面的合法帧。
        """
        self._buffer.extend(data)
        packets = []

        while True:
            start = self._buffer.find(HEADER)
            if start < 0:
                # 末尾孤立的 0xAA 可能是被切开的帧头，必须保留。
                keep = 1 if self._buffer[-1:] == HEADER[:1] else 0
                if len(self._buffer) > keep:
                    self.error_count += 1
                    del self._buffer[: len(self._buffer) - keep]
                break

            if start > 0:
                self.error_count += 1
                del self._buffer[:start]

            if len(self._buffer) < 3:  # 连 LENGTH 都没收齐
                break

            length = self._buffer[2]
            if not 1 <= length <= MAX_BODY_LENGTH:
                self.error_count += 1
                del self._buffer[:1]
                continue

            total = 4 + length  # 帧头 2 + LENGTH 1 + 校验 1
            if len(self._buffer) < total:
                break

            body = bytes(self._buffer[3:3 + length])
            checksum = self._buffer[3 + length]
            if checksum != (length + sum(body)) & 0xFF:
                self.error_count += 1
                del self._buffer[:1]
                continue

            del self._buffer[:total]
            try:
                packets.append(Packet(Command(body[0]), body[1:]))
            except ValueError:  # 协议外的命令字：丢弃这一帧，不中断接收
                self.error_count += 1

        return packets



