"""Synchronous python-dali adapter with a continuously running socket receiver."""
from collections import deque
from dataclasses import dataclass
import math
import threading
import time
from typing import Optional

from dali.exceptions import UnsupportedFrameTypeError
from dali.frame import BackwardFrame, BackwardFrameError
from dali.gear.general import EnableDeviceType
from dali.sequences import progress as sequence_progress, sleep as sequence_sleep

from .exceptions import ProtocolError, TimingError, TransportError, TxRejected, TxTimeout
from .protocol import EventCode, TX_EVENTS, encode_transmit
from .transport import SocketTransport


@dataclass(frozen=True)
class Timing:
    """Host-side values in seconds, configurable for measured IPC latency."""

    inter_frame_gap: float = 0.020
    rx_timeout: float = 0.050
    tx_timeout: float = 0.250
    repeat_window: float = 0.100
    idle_timeout: float = 1.0

    def __post_init__(self):
        for name in ("inter_frame_gap", "rx_timeout", "tx_timeout",
                     "repeat_window", "idle_timeout"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")


@dataclass
class _Pending:
    query: bool
    tx_deadline: float
    phase: str = "tx"
    tx_completed: Optional[float] = None
    rx_deadline: Optional[float] = None
    generation: int = 0
    response: Optional[BackwardFrame] = None
    error: Optional[Exception] = None


class DaliBBDriver:
    """Synchronous duck-typed python-dali 0.11 driver.

    Caller owns this socket exclusively. No automatic replay/reconnect after
    uncertain transmission. All transactions and sequences hold transaction_lock.
    """

    def __init__(self, socket_path="/run/dali.sock", *, timing=None,
                 event_queue_size=256):
        if type(event_queue_size) is not int or event_queue_size < 1:
            raise ValueError("event_queue_size must be a positive integer")
        self.socket_path = socket_path
        self.timing = timing if timing is not None else Timing()
        self.transaction_lock = threading.RLock()
        self._cv = threading.Condition()
        self._transport = None
        self._failure = None
        self._pending = None
        self._last_activity = 0.0
        self._generation = 0
        self._events = deque(maxlen=event_queue_size)
        self._dropped_events = 0

    @property
    def connected(self):
        with self._cv:
            return self._transport is not None and self._failure is None and not self._transport.closed

    @property
    def dropped_events(self):
        with self._cv:
            return self._dropped_events

    def connect(self):
        """Connect explicitly; the server must not replay old TX status events."""
        with self.transaction_lock, self._cv:
            if self.connected:
                return True
            if self._transport is not None:
                self._transport.abort()
            self._transport = None
            self._failure = None
            self._pending = None
            self._events.clear()
            self._dropped_events = 0
            self._generation = 0
            self._transport = SocketTransport(
                self.socket_path, self.timing.tx_timeout,
                self._on_event, self._on_error
            )
            # Conservative quiet interval at startup as well.
            self._last_activity = time.monotonic()
            self._transport.start()
            return True

    def close(self):
        """Interrupt any transaction and stop the socket receiver."""
        with self._cv:
            transport = self._transport
            self._transport = None
            self._failure = TransportError("driver disconnected")
            self._cv.notify_all()
        if transport is not None:
            transport.close()

    disconnect = close

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *_):
        self.close()

    def get_event(self, timeout=None):
        """Return the next raw Event, or None on timeout.

        Observational copy of *all* events, not a second transaction consumer.
        Oldest records are discarded on overflow; see dropped_events.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cv:
            while not self._events:
                self._require_connection()
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return None
                self._cv.wait(remaining)
            return self._events.popleft()

    def _require_connection(self):
        if self._failure is not None:
            raise self._failure
        if self._transport is None or self._transport.closed:
            raise TransportError("not connected")

    def _invalidate(self, error):
        """Called with state lock held; no further sends on this connection."""
        self._failure = error
        if self._transport is not None:
            self._transport.abort()
        self._cv.notify_all()

    def _on_error(self, transport, error):
        with self._cv:
            if transport is self._transport and self._failure is None:
                self._invalidate(error)

    def _on_event(self, transport, event, stamp):
        with self._cv:
            if transport is not self._transport or self._failure is not None:
                return
            if len(self._events) == self._events.maxlen:
                self._dropped_events += 1
            self._events.append(event)
            # Even a failed TX/busy report or RX error requires settling.
            self._last_activity = max(self._last_activity, stamp)
            pending = self._pending
            code = event.code
            if code in TX_EVENTS:
                if pending is None or pending.phase != "tx":
                    # There is no request ID; an unexpected status is a lost
                    # synchronization, not evidence for the next command.
                    self._invalidate(ProtocolError(f"unexpected {code.name}"))
                    return
                if stamp > pending.tx_deadline:
                    self._invalidate(TxTimeout("late terminal TX event"))
                    return
                if code == EventCode.eDaliTxOk:
                    pending.tx_completed = stamp
                    pending.generation = self._generation
                    pending.phase = "rx" if pending.query else "done"
                    pending.rx_deadline = stamp + self.timing.rx_timeout
                else:
                    pending.error = TxRejected(event)
                    pending.phase = "done"
            else:
                self._generation += 1
                if pending is not None and pending.phase == "rx" and stamp <= pending.rx_deadline:
                    if code == EventCode.eDaliRxError:
                        # The firmware gives no error frame size; only within
                        # the active response window can this be a backward error.
                        pending.response = BackwardFrameError(255)
                    elif event.bit_count == 8:
                        pending.response = BackwardFrame(event.frame)
                    else:
                        pending.error = TimingError(
                            "observed a non-backward frame during query; response ambiguous"
                        )
                    pending.phase = "done"
            self._cv.notify_all()

    def _wait_for_gap(self, repeat_deadline=None, generation=None, bits=16):
        limit = time.monotonic() + self.timing.idle_timeout
        while True:
            self._require_connection()
            now = time.monotonic()
            if generation is not None and generation != self._generation:
                raise TimingError("bus traffic interrupted repeated configuration command")
            # Account for nominal length when deciding whether a repeat could
            # still finish within the allowed host-observed repeat window.
            if repeat_deadline is not None and now + (bits + 3) / 1200 >= repeat_deadline:
                raise TimingError("insufficient time to transmit repeated command")
            remaining = self._last_activity + self.timing.inter_frame_gap - now
            if remaining <= 0:
                return
            if now >= limit:
                raise TimingError("bus did not become quiet before idle timeout")
            wait = min(remaining, limit - now)
            if repeat_deadline is not None:
                wait = min(wait, repeat_deadline - now - (bits + 3) / 1200)
            self._cv.wait(wait)

    def _transmit(self, bits, value, query, tx_timeout, *,
                  repeat_deadline=None, generation=None):
        packet = encode_transmit(bits, value)
        with self._cv:
            self._wait_for_gap(repeat_deadline, generation, bits)
            transport = self._transport
            # Register pending state before writing; an immediate ACK and
            # backward frame may be read before the sender wakes.
            pending = _Pending(query, time.monotonic() + tx_timeout)
            self._pending = pending
            try:
                # A single small record; socket IO has a bounded timeout.
                transport.send(packet)
                while pending.phase != "done":
                    self._require_connection()
                    deadline = pending.tx_deadline if pending.phase == "tx" else pending.rx_deadline
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        if pending.phase == "tx":
                            error = TxTimeout("no terminal DALI TX event")
                            self._invalidate(error)
                            raise error
                        # Absence is a normal result. Leave an additional quiet
                        # interval for delayed events before the next TX.
                        pending.phase = "done"
                        self._last_activity = time.monotonic()
                        break
                    self._cv.wait(remaining)
                self._require_connection()
                if pending.error is not None:
                    raise pending.error
                if repeat_deadline is not None and pending.tx_completed > repeat_deadline:
                    raise TimingError("repeat completed outside host-observed timing window")
                return pending.response, pending.tx_completed, pending.generation
            except TransportError as exc:
                if transport is self._transport and self._failure is None:
                    self._invalidate(exc)
                raise
            finally:
                self._pending = None
                self._cv.notify_all()

    def _send_raw(self, command, tx_timeout):
        frame = command.frame
        bits = len(frame)
        if bits not in (16, 24):
            raise UnsupportedFrameTypeError(f"unsupported forward frame size: {bits}")
        repeat = bool(command.sendtwice)
        query = command.response is not None
        response, stamp, generation = self._transmit(
            bits, frame.as_integer, query and not repeat, tx_timeout
        )
        if repeat:
            response, _, _ = self._transmit(
                bits, frame.as_integer, query, tx_timeout,
                repeat_deadline=stamp + self.timing.repeat_window,
                generation=generation
            )
        return command.response(response) if query else None

    def send(self, command, timeout=None):
        """Send a python-dali Command; return its typed response or None.

        Optional timeout overrides TX-status timeout in milliseconds (legacy
        SyncDALIDriver convention); RX timeout remains Timing.rx_timeout.
        """
        tx_timeout = self.timing.tx_timeout if timeout is None else timeout / 1000
        if not math.isfinite(tx_timeout) or tx_timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        with self.transaction_lock:
            if command.devicetype and len(command.frame) == 16:
                self._send_raw(EnableDeviceType(command.devicetype), tx_timeout)
            return self._send_raw(command, tx_timeout)

    def run_sequence(self, seq, progress=None, *, progress_cb=None):
        """Execute a python-dali generator without interleaving other sends."""
        if progress is not None and progress_cb is not None:
            raise ValueError("choose progress or progress_cb, not both")
        callback = progress if progress is not None else progress_cb
        with self.transaction_lock:
            response = None
            try:
                while True:
                    try:
                        command = seq.send(response)
                    except StopIteration as result:
                        return result.value
                    response = None
                    if isinstance(command, sequence_sleep):
                        time.sleep(command.delay)
                    elif isinstance(command, sequence_progress):
                        if callback is not None:
                            callback(command)
                    else:
                        response = self.send(command)
            finally:
                seq.close()
