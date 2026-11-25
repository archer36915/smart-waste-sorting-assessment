"""分拣状态机：稳定判定、指令下发、超时重发与幂等计数。"""

import time
from enum import Enum
from typing import Callable, Dict, Optional

from .detectors import Detection
from .protocol import Command, Packet, WASTE_NAMES, WasteType
from .transport import Transport, TransportError


class SystemState(Enum):
    IDLE = "等待识别"
    WAIT_ACK = "等待下位机确认"
    EXECUTING = "下位机执行中"
    COOLDOWN = "等待物体离开"
    COMPRESSING = "压缩中"
    PAUSED = "已暂停"
    ERROR = "通信异常"


EventCallback = Callable[[str, dict], None]


class SortingController:
    # 这两个状态下物体还在视野里：只统计"离开"的帧数，不做新的判定。
    WAITING_OBJECT_LEFT = (SystemState.COOLDOWN, SystemState.COMPRESSING)

    def __init__(
        self,
        transport: Transport,
        event_callback: Optional[EventCallback] = None,
        stable_frames: int = 3,
        ack_timeout: float = 2.0,
        max_retries: int = 2,
        compress_after: int = 20,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.transport = transport
        self.event_callback = event_callback or (lambda _name, _data: None)
        self.stable_frames = stable_frames
        self.ack_timeout = ack_timeout
        self.max_retries = max_retries
        self.compress_after = compress_after
        self.clock = clock
        self.counts = {item: 0 for item in WasteType}
        self.bin_full = {item: False for item in WasteType}
        self.state = SystemState.IDLE
        self.pending = None  # type: Optional[WasteType]
        self._candidate = None  # type: Optional[WasteType]
        self._stable_count = 0
        self._missing_frames = 0
        self._last_packet = None  # type: Optional[Packet]
        self._deadline = 0.0
        self._retry_count = 0
        self._compress_sent = False
        self._sequence = 0
        self._active_sequence = None  # type: Optional[int]

    def _emit(self, name: str, **data) -> None:
        self.event_callback(name, data)

    def _set_state(self, state: SystemState) -> None:
        if state != self.state:
            self.state = state
            self._emit("state", value=state.value)

    def reset(self) -> None:
        self.counts = {item: 0 for item in WasteType}
        self.bin_full = {item: False for item in WasteType}
        self.pending = None
        self._candidate = None
        self._stable_count = 0
        self._missing_frames = 0
        self._last_packet = None
        self._retry_count = 0
        self._compress_sent = False
        self._active_sequence = None
        self._set_state(SystemState.IDLE)
        self._emit("counts", values=self.named_counts())
        self._emit("bins", values=self.named_bins())

    def named_counts(self) -> Dict[str, int]:
        return {WASTE_NAMES[key]: value for key, value in self.counts.items()}

    def named_bins(self) -> Dict[str, bool]:
        return {WASTE_NAMES[key]: value for key, value in self.bin_full.items()}

    # ---------------------------------------------------------------- 识别输入

    def process_detection(self, detection: Optional[Detection]) -> None:
        """每帧调用一次：累计稳定帧数，达标后下发分拣指令。"""
        if self.state in (SystemState.WAIT_ACK, SystemState.EXECUTING, SystemState.ERROR):
            return

        if detection is None:
            self._candidate = None
            self._stable_count = 0
            if self.state in self.WAITING_OBJECT_LEFT:
                self._missing_frames += 1
                if self._missing_frames >= self.stable_frames:
                    self._missing_frames = 0
                    self._set_state(SystemState.IDLE)
            return

        if self.state in self.WAITING_OBJECT_LEFT:
            self._missing_frames = 0
            return

        if detection.waste_type == self._candidate:
            self._stable_count += 1
        else:
            self._candidate = detection.waste_type
            self._stable_count = 1

        if self._stable_count >= self.stable_frames:
            self._send_classification(detection.waste_type)

    # ---------------------------------------------------------------- 指令下发

    def _send_packet(self, packet: Packet, wait_for_reply: bool = True) -> None:
        try:
            self.transport.send(packet)
        except TransportError as exc:
            self._set_state(SystemState.ERROR)
            self._emit("log", message="发送失败：{}".format(exc))
            return

        self._emit("tx", packet=packet.encode().hex(" ").upper())
        if wait_for_reply:  # 只有分拣指令需要等确认，重发时不重置计时与重试次数
            self._last_packet = packet
            self._deadline = self.clock() + self.ack_timeout
            self._retry_count = 0

    def _send_classification(self, waste_type: WasteType) -> None:
        if self.bin_full.get(waste_type):
            self._emit("log", message="{} 料箱已满，跳过本次分拣".format(WASTE_NAMES[waste_type]))
            self._candidate = None
            self._stable_count = 0
            self._missing_frames = 0
            self._set_state(SystemState.COOLDOWN)
            return

        self._sequence = (self._sequence + 1) & 0xFF
        self._active_sequence = self._sequence
        self.pending = waste_type
        self._send_packet(Packet(Command.WASTE_RESULT, bytes([self._sequence, int(waste_type)])))
        self._set_state(SystemState.WAIT_ACK)
        self._emit(
            "log",
            message="发送分拣指令：{} 序号 {}".format(WASTE_NAMES[waste_type], self._sequence),
        )

    # ------------------------------------------------------------ 收包与超时

    def poll(self) -> None:
        """主循环每轮调用：先收包，再判断是否超时重发。"""
        for packet in self.transport.poll():
            self._emit("rx", packet=packet.encode().hex(" ").upper())
            self.handle_packet(packet)

        if self.state != SystemState.WAIT_ACK or self.clock() < self._deadline:
            return

        if self._retry_count < self.max_retries:
            self._retry_count += 1
            self._send_packet(self._last_packet, wait_for_reply=False)
            self._deadline = self.clock() + self.ack_timeout
            self._emit("log", message="等待确认超时，第 {} 次重发".format(self._retry_count))
        else:
            self._set_state(SystemState.ERROR)
            self._emit("log", message="重发 {} 次仍无响应，通信异常".format(self.max_retries))

    def handle_packet(self, packet: Packet) -> None:
        if packet.command == Command.ACK:
            if (len(packet.payload) >= 2
                    and packet.payload[0] == Command.WASTE_RESULT
                    and packet.payload[1] == self._active_sequence):
                self._set_state(SystemState.EXECUTING)

        elif packet.command == Command.ACTION_DONE:
            self._on_action_done(packet)

        elif packet.command == Command.BIN_FULL:
            if packet.payload:
                waste = WasteType(packet.payload[0])
                self.bin_full[waste] = True
                self._emit("bins", values=self.named_bins())
                self._emit("log", message="{} 料箱已满".format(WASTE_NAMES[waste]))

        elif packet.command == Command.ERROR:
            text = packet.payload.decode("utf-8", "replace")
            self._emit("log", message="下位机错误：{}".format(text))
            self._set_state(SystemState.ERROR)

    def _on_action_done(self, packet: Packet) -> None:
        """只有序号匹配、且确实有挂起任务时才计数，重复帧因此天然被忽略。"""
        sequence = packet.payload[0] if packet.payload else None
        if self.pending is None or sequence != self._active_sequence:
            return

        self.counts[self.pending] += 1
        self._emit("counts", values=self.named_counts())
        self.pending = None
        self._candidate = None
        self._stable_count = 0
        self._missing_frames = 0
        self._active_sequence = None
        self._set_state(SystemState.COOLDOWN)
        self._maybe_compress()

    def _maybe_compress(self) -> None:
        """累计确认数达到阈值后下发一次压缩指令，重复下发会让下位机反复动作。"""
        if self._compress_sent or self.compress_after <= 0:
            return

        total = sum(self.counts.values())
        if total < self.compress_after:
            return

        self._send_packet(
            Packet(Command.START_COMPRESS, bytes([self._sequence])), wait_for_reply=False
        )
        self._compress_sent = True
        self._set_state(SystemState.COMPRESSING)
        self._emit("log", message="累计分拣 {} 次，下发压缩指令".format(total))
