"""One local SEQPACKET connection; only the receiver thread reads records."""
import socket
import threading
import time

from .exceptions import ProtocolError, TransportError
from .protocol import MAX_PACKET, decode_event


class SocketTransport:
    def __init__(self, path, io_timeout, on_event, on_error):
        self._stop = threading.Event()
        self._on_event = on_event
        self._on_error = on_error
        try:
            self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        except OSError as exc:
            raise TransportError(f"cannot create DALI SEQPACKET socket: {exc}") from exc
        try:
            self._socket.settimeout(io_timeout)
            self._socket.connect(path)
        except OSError as exc:
            self._socket.close()
            raise TransportError(f"cannot connect to {path}: {exc}") from exc
        self._thread = threading.Thread(
            target=self._read_loop, name="dalibb-rx", daemon=True
        )

    @property
    def closed(self):
        return self._stop.is_set()

    def start(self):
        self._thread.start()

    def send(self, packet):
        if self.closed:
            raise TransportError("socket is closed")
        try:
            # One send, not a series of sends: each record is one message.
            if self._socket.send(packet) != len(packet):
                raise TransportError("short SEQPACKET send")
        except OSError as exc:
            raise TransportError(f"socket send failed: {exc}") from exc

    def _read_loop(self):
        try:
            while not self.closed:
                try:
                    packet, _, flags, _ = self._socket.recvmsg(MAX_PACKET)
                except socket.timeout:
                    continue
                stamp = time.monotonic()
                if not packet:
                    raise TransportError("DALI socket disconnected")
                if flags & socket.MSG_TRUNC:
                    raise ProtocolError("oversized SEQPACKET event")
                self._on_event(self, decode_event(packet), stamp)
        except (OSError, ProtocolError, TransportError) as exc:
            if not self.closed:
                if isinstance(exc, OSError):
                    exc = TransportError(f"socket receive failed: {exc}")
                self._on_error(self, exc)
        finally:
            self.abort()

    def abort(self):
        """Close without joining (safe from the receiver or state lock)."""
        if not self._stop.is_set():
            self._stop.set()
            try:
                self._socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._socket.close()

    def close(self):
        self.abort()
        if self._thread.ident is not None and self._thread != threading.current_thread():
            self._thread.join()
