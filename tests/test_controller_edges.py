"""状态机补充测试：幂等计数、满载隔离与压缩指令。"""

import unittest

from app.controller import SortingController, SystemState
from app.detectors import Detection
from app.protocol import Command, Packet, WasteType
from app.transport import MemoryTransport


class FakeClock:
    def __init__(self):
        self.value = 5.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class ControllerEdgeTests(unittest.TestCase):
    def setUp(self):
        self.transport = MemoryTransport()
        self.transport.connect()
        self.clock = FakeClock()
        self.controller = SortingController(self.transport, clock=self.clock)
        self.detection = Detection(WasteType.KITCHEN, "carrot", 0.8, (0, 0, 10, 10))

    def _sort_once(self, detection=None):
        detection = detection or self.detection
        for _ in range(3):
            self.controller.process_detection(detection)
        sequence = self.transport.sent[-1].payload[0]
        self.transport.feed(Packet(Command.ACK, bytes((Command.WASTE_RESULT, sequence))))
        self.controller.poll()
        self.transport.feed(Packet(Command.ACTION_DONE, bytes((sequence,))))
        self.controller.poll()
        return sequence

    def test_duplicate_action_done_does_not_double_count(self):
        sequence = self._sort_once()
        self.transport.feed(Packet(Command.ACTION_DONE, bytes((sequence,))))
        self.controller.poll()
        self.assertEqual(self.controller.counts[WasteType.KITCHEN], 1)

    def test_bin_full_only_blocks_that_category(self):
        self.controller.handle_packet(
            Packet(Command.BIN_FULL, bytes((WasteType.KITCHEN,)))
        )
        for _ in range(3):
            self.controller.process_detection(self.detection)
        self.assertEqual(self.transport.sent, [])

        for _ in range(3):
            self.controller.process_detection(None)

        other = Detection(WasteType.RECYCLABLE, "box", 0.9, (0, 0, 10, 10))
        for _ in range(3):
            self.controller.process_detection(other)
        self.assertEqual(len(self.transport.sent), 1)
        self.assertEqual(self.transport.sent[0].payload[1], WasteType.RECYCLABLE)

    def test_compress_command_is_sent_once_after_threshold(self):
        self.controller = SortingController(
            self.transport, clock=self.clock, compress_after=1
        )
        self._sort_once()
        self.assertEqual(self.controller.state, SystemState.COMPRESSING)
        compress = [
            packet
            for packet in self.transport.sent
            if packet.command == Command.START_COMPRESS
        ]
        self.assertEqual(len(compress), 1)

        for _ in range(3):
            self.controller.process_detection(None)
        self.assertEqual(self.controller.state, SystemState.IDLE)

    def test_reset_clears_counts_bins_and_compress_flag(self):
        self._sort_once()
        self.controller.handle_packet(
            Packet(Command.BIN_FULL, bytes((WasteType.KITCHEN,)))
        )
        self.controller.reset()
        self.assertEqual(self.controller.counts[WasteType.KITCHEN], 0)
        self.assertFalse(self.controller.bin_full[WasteType.KITCHEN])
        self.assertFalse(self.controller._compress_sent)
        self.assertEqual(self.controller.state, SystemState.IDLE)


if __name__ == "__main__":
    unittest.main()
