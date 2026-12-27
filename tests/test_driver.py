from concurrent.futures import ThreadPoolExecutor
import struct
import time
import unittest

from dali.address import Short
from dali.command import Command
from dali.frame import ForwardFrame
from dali.gear.general import (
    Off, QueryActualLevel, QueryControlGearPresent, Reset,
    EnableDeviceType, Compare,
)
from dali.gear import colour
from dali.sequences import Commissioning, progress

from dalibb import DaliBBDriver, EventCode, Timing
from dalibb.exceptions import ProtocolError, TimingError, TransportError, TxRejected, TxTimeout
from mock_server import ACK, MockServer, received, status


FAST = Timing(inter_frame_gap=0.005, rx_timeout=0.030,
              tx_timeout=0.150, repeat_window=0.100)
Q = QueryControlGearPresent(Short(0))


class DriverTests(unittest.TestCase):
    def test_ack_and_immediate_response(self):
        def handler(s, _):
            s.emit(ACK)
            s.emit(received(8, 0xff))
        with MockServer(handler) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            self.assertTrue(driver.send(Q).value)
            self.assertEqual(s.packets[0][1].hex(), "080000001000000091010000")
            self.assertEqual(driver.get_event(0.1).code, EventCode.eDaliTxOk)
            self.assertEqual(driver.get_event(0.1).frame, 255)

    def test_zero_backward_is_data(self):
        def handler(s, _):
            s.emit(ACK)
            s.emit(received(8, 0))
        with MockServer(handler) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            self.assertEqual(driver.send(QueryActualLevel(Short(0))).value, 0)

    def test_no_response_vs_non_query(self):
        with MockServer(lambda s, _: s.emit(ACK)) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            start = time.monotonic()
            result = driver.send(Q)
            self.assertGreaterEqual(time.monotonic() - start, FAST.rx_timeout)
            self.assertIsNotNone(result)
            self.assertFalse(result.value)
            self.assertIsNone(driver.send(Off(Short(0))))
            self.assertTrue(driver.connected)

    def test_compare_receive_error_is_yes(self):
        def handler(s, _):
            s.emit(ACK)
            s.emit(status(EventCode.eDaliRxError))
        with MockServer(handler) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            result = driver.send(Compare())
            self.assertTrue(result.value)
            self.assertTrue(result.raw_value.error)

    def test_unsolicited_and_24bit(self):
        with MockServer(lambda s, _: s.emit(ACK)) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            s.emit(received(24, 0x123456))
            event = driver.get_event(0.5)
            self.assertEqual(event.bit_count, 24)
            self.assertEqual(event.frame, 0x123456)
            self.assertIsNone(driver.send(Command(ForwardFrame(24, 0xabcdef))))
            self.assertEqual(struct.unpack("<III", s.packets[0][1]), (8, 24, 0xabcdef))

    def test_foreign_forward_during_query(self):
        def handler(s, _):
            s.emit(ACK)
            s.emit(received(16, 0x1234))
        with MockServer(handler) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            with self.assertRaises(TimingError):
                driver.send(Q)

    def test_all_terminal_tx_errors(self):
        for code in (EventCode.eDaliBusy, EventCode.eDaliLineBusy,
                     EventCode.eDaliTxCollision, EventCode.eDaliInternalError,
                     EventCode.eDaliTxNotMirrored):
            with self.subTest(code=code):
                with MockServer(lambda s, _: s.emit(status(code))) as s, DaliBBDriver(s.path, timing=FAST) as driver:
                    with self.assertRaises(TxRejected) as cm:
                        driver.send(Q)
                    self.assertEqual(cm.exception.event.code, code)
                    self.assertTrue(driver.connected)
                    self.assertEqual(len(s.packets), 1)

    def test_probe_timeout_poison_connection(self):
        with MockServer(lambda *_: None) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            with self.assertRaises(TxTimeout):
                driver.send(Q, timeout=30)
            self.assertFalse(driver.connected)
            with self.assertRaises(TxTimeout):
                driver.send(Q)
            self.assertEqual(len(s.packets), 1)

    def test_disconnected_peer(self):
        def handler(s, _):
            s.client.close()
        with MockServer(handler) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            with self.assertRaises(TransportError):
                driver.send(Q)
            self.assertFalse(driver.connected)

    def test_oversized_packet_poison_connection(self):
        with MockServer(lambda s, _: s.emit(ACK + b"\0" * 20)) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            with self.assertRaises(ProtocolError):
                driver.send(Q)
            self.assertFalse(driver.connected)

    def test_repeat_and_gap(self):
        with MockServer(lambda s, _: s.emit(ACK)) as s, DaliBBDriver(s.path) as driver:
            self.assertIsNone(driver.send(Reset(Short(0))))
            self.assertEqual(len(s.packets), 2)
            self.assertEqual(s.packets[0][1], s.packets[1][1])
            gap = s.packets[1][0] - s.packets[0][0]
            self.assertGreaterEqual(gap, 0.019)
            self.assertLess(gap, 0.100)

    def test_repeat_deadline(self):
        timing = Timing(inter_frame_gap=0.025, repeat_window=0.020)
        with MockServer(lambda s, _: s.emit(ACK)) as s, DaliBBDriver(s.path, timing=timing) as driver:
            with self.assertRaises(TimingError):
                driver.send(Reset(Short(0)))
            self.assertEqual(len(s.packets), 1)

    def test_dt8_enable_device_type(self):
        command = colour.QueryColourStatus(Short(0))
        def handler(s, _):
            s.emit(ACK)
            if len(s.packets) == 2:
                s.emit(received(8, 0))
        with MockServer(handler) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            driver.send(command)
            values = [struct.unpack("<III", packet)[2] for _, packet in s.packets]
            self.assertEqual(values, [EnableDeviceType(8).frame.as_integer,
                                      command.frame.as_integer])

    def test_concurrent_commands_serialized(self):
        def handler(s, packet):
            _, _, value = struct.unpack("<III", packet)
            s.emit(ACK)
            time.sleep(0.010)
            s.emit(received(8, (value >> 9) & 0x3f))
        with MockServer(handler) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            with ThreadPoolExecutor(max_workers=4) as executor:
                results = list(executor.map(
                    lambda addr: driver.send(QueryActualLevel(Short(addr))).value,
                    range(4)))
            self.assertEqual(results, list(range(4)))

    def test_run_sequence_result_and_progress(self):
        seen = []
        def sequence():
            yield progress(message="working")
            result = yield Q
            return result.value
        def handler(s, _):
            s.emit(ACK)
            s.emit(received(8, 0xff))
        with MockServer(handler) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            self.assertTrue(driver.run_sequence(sequence(), progress=seen.append))
            self.assertEqual(seen[0].message, "working")

    def test_real_commissioning_dry_run(self):
        # Script a minimal unaddressed gear: 24-bit random address 0x1234.
        # This exercises the real library's binary search and typed Compare
        # responses; it is not intended to simulate full IEC gear behavior.
        target = 0x1234
        search = 0
        withdrawn = False
        ops = []
        def handler(s, packet):
            nonlocal search, withdrawn
            _, _, value = struct.unpack("<III", packet)
            addr, data = value >> 8, value & 0xff
            ops.append(addr)
            s.emit(ACK)
            if addr in (0xb1, 0xb3, 0xb5):
                shift = {0xb1: 16, 0xb3: 8, 0xb5: 0}[addr]
                search = (search & ~(0xff << shift)) | (data << shift)
            elif addr == 0xa9 and not withdrawn and target <= search:
                s.emit(received(8, 0xff))
            elif addr == 0xab:
                withdrawn = True
        messages = []
        with MockServer(handler) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            driver.run_sequence(Commissioning(available_addresses=[0], dry_run=True),
                                progress=messages.append)
            self.assertTrue(withdrawn)
            self.assertIn(0xab, ops)
            self.assertNotIn(0xb7, ops)  # ProgramShortAddress
            self.assertTrue(any("0x1234" in (p.message or "") for p in messages))

    def test_close_interrupts_query(self):
        with MockServer(lambda s, _: None) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(driver.send, Q)
                deadline = time.monotonic() + 0.5
                while not s.packets and time.monotonic() < deadline:
                    time.sleep(0.001)
                driver.close()
                with self.assertRaises(TransportError):
                    future.result(1)

    def test_stray_status_invalidates_idle_connection(self):
        with MockServer(lambda *_: None) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            s.emit(ACK)
            self.assertEqual(driver.get_event(0.5).code, EventCode.eDaliTxOk)
            self.assertFalse(driver.connected)
            with self.assertRaises(ProtocolError):
                driver.send(Q)

    def test_late_backward_observed_outside_query(self):
        def handler(s, _):
            s.emit(ACK)
            if len(s.packets) == 2:
                s.emit(received(8, 42))
        with MockServer(handler) as s, DaliBBDriver(s.path, timing=FAST) as driver:
            self.assertFalse(driver.send(Q).value)
            s.emit(received(8, 0xff))
            self.assertEqual(driver.get_event(0.5).code, EventCode.eDaliTxOk)
            self.assertEqual(driver.get_event(0.5).frame, 255)
            self.assertEqual(driver.send(QueryActualLevel(Short(1))).value, 42)

    def test_observed_event_queue_overflow(self):
        with MockServer(lambda *_: None) as s, DaliBBDriver(s.path, timing=FAST, event_queue_size=2) as driver:
            for n in range(5):
                s.emit(received(24, n))
            deadline = time.monotonic() + 0.5
            while driver.dropped_events < 3 and time.monotonic() < deadline:
                time.sleep(0.001)
            self.assertEqual(driver.dropped_events, 3)
            self.assertEqual([driver.get_event(0.5).frame for _ in range(2)], [3, 4])

    def test_repeat_interrupted_by_observed_traffic(self):
        def handler(s, _):
            s.emit(ACK)
            s.emit(received(24, 0x123456))
        with MockServer(handler) as s, DaliBBDriver(s.path) as driver:
            with self.assertRaises(TimingError):
                driver.send(Reset(Short(0)))
            self.assertEqual(len(s.packets), 1)
