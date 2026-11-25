"""协议层边界测试：补充公开测试未覆盖的上限、噪声与未知命令场景。"""

import unittest

from app.protocol import Command, Packet, StreamParser


class EncodeBoundaryTests(unittest.TestCase):
    def test_heartbeat_has_one_byte_body(self):
        """空 payload 时 LENGTH 只能是 1（仅 COMMAND）。"""
        self.assertEqual(Packet(Command.HEARTBEAT).encode(), bytes.fromhex("AA55010607"))

    def test_max_payload_is_63_bytes(self):
        """LENGTH 上限 64，扣掉 COMMAND 后 payload 最大 63 字节。"""
        frame = Packet(Command.WASTE_RESULT, b"\x00" * 63).encode()
        self.assertEqual(len(frame), 68)
        self.assertEqual(frame[2], 64)

    def test_payload_over_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            Packet(Command.WASTE_RESULT, b"\x00" * 64).encode()


class StreamParserEdgeTests(unittest.TestCase):
    def test_split_header_is_preserved(self):
        """帧头被切成两半时，末尾的 0xAA 必须保留。"""
        parser = StreamParser()
        frame = Packet(Command.WASTE_RESULT, b"\x11\x03").encode()
        self.assertEqual(parser.feed(frame[:1]), [])
        packets = parser.feed(frame[1:])
        self.assertEqual(len(packets), 1)
        self.assertEqual(packets[0].payload, b"\x11\x03")

    def test_unknown_command_does_not_crash(self):
        """协议外的命令字应被丢弃，而不是抛异常打断接收线程。"""
        parser = StreamParser()
        raw = bytes([0xAA, 0x55, 0x01, 0x7E, 0x7F])
        self.assertEqual(parser.feed(raw), [])
        self.assertGreaterEqual(parser.error_count, 1)

    def test_zero_length_is_treated_as_noise(self):
        parser = StreamParser()
        valid = Packet(Command.HEARTBEAT).encode()
        packets = parser.feed(bytes([0xAA, 0x55, 0x00]) + valid)
        self.assertEqual([item.command for item in packets], [Command.HEARTBEAT])
        self.assertGreaterEqual(parser.error_count, 1)

    def test_length_over_limit_is_treated_as_noise(self):
        parser = StreamParser()
        valid = Packet(Command.HEARTBEAT).encode()
        packets = parser.feed(bytes([0xAA, 0x55, 0x41]) + valid)
        self.assertEqual([item.command for item in packets], [Command.HEARTBEAT])

    def test_pure_noise_returns_empty_list(self):
        parser = StreamParser()
        self.assertEqual(parser.feed(b"\x01\x02\x03"), [])


if __name__ == "__main__":
    unittest.main()
