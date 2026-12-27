import struct
import unittest

from dalibb.exceptions import ProtocolError
from dalibb.protocol import EventCode, decode_event, encode_transmit


class ProtocolTests(unittest.TestCase):
    def test_wire_command(self):
        self.assertEqual(encode_transmit(16, 0x0191),
                         bytes.fromhex("08000000 10000000 91010000"))

    def test_wire_response(self):
        event = decode_event(bytes.fromhex("17000000 08000000 ff000000"))
        self.assertEqual((event.code, event.bit_count, event.frame),
                         (EventCode.eDaliReceived, 8, 255))

    def test_all_status_codes(self):
        for code in EventCode:
            if code != EventCode.eDaliReceived:
                self.assertEqual(decode_event(struct.pack("<I", code)).code, code)

    def test_invalid_messages(self):
        for packet in (b"", b"12345", struct.pack("<I", 23),
                       struct.pack("<III", 18, 8, 1), struct.pack("<I", 0),
                       struct.pack("<III", 23, 8, 256),
                       struct.pack("<III", 23, 0, 0)):
            with self.subTest(packet=packet), self.assertRaises(ProtocolError):
                decode_event(packet)

    def test_frame_validation(self):
        for bits, value in ((0, 0), (33, 0), (8, 256), (16, -1), (8, 1.5)):
            with self.subTest(bits=bits, value=value), self.assertRaises(ValueError):
                encode_transmit(bits, value)
        self.assertEqual(encode_transmit(32, 0xffffffff)[8:], b"\xff" * 4)
