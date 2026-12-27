"""A scripted real AF_UNIX/SOCK_SEQPACKET peer for transport/driver tests."""
import socket
import struct
import tempfile
import threading
import time

from dalibb.protocol import EventCode


def status(code):
    return struct.pack("<I", code)


def received(bits, value):
    return struct.pack("<III", EventCode.eDaliReceived, bits, value)


ACK = status(EventCode.eDaliTxOk)


class MockServer:
    def __init__(self, handler):
        self.handler = handler
        self.temp = tempfile.TemporaryDirectory()
        self.path = self.temp.name + "/dali.sock"
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.listener.bind(self.path)
        self.listener.listen(1)
        self.listener.settimeout(2)
        self.client = None
        self.ready = threading.Event()
        self.packets = []
        self.failure = None
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def _serve(self):
        try:
            self.client, _ = self.listener.accept()
            self.ready.set()
            while True:
                data = self.client.recv(64)
                if not data:
                    return
                self.packets.append((time.monotonic(), data))
                self.handler(self, data)
        except OSError:
            # Expected when a timeout or test teardown closes the connection.
            return
        except Exception as exc:
            self.failure = exc
        finally:
            if self.client is not None:
                self.client.close()

    def emit(self, packet):
        if not self.ready.wait(2):
            raise RuntimeError("no mock client")
        self.client.send(packet)

    def __exit__(self, *_):
        if self.client is not None:
            try:
                self.client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.client.close()
        self.listener.close()
        self.thread.join(3)
        self.temp.cleanup()
        if self.failure:
            raise self.failure
        if self.thread.is_alive():
            raise RuntimeError("mock server did not stop")


# The sandbox running local CI may prohibit AF_UNIX/SOCK_SEQPACKET.
# Opt in explicitly to an in-memory socket substitute. This still exercises
# the real SocketTransport reader and the entire driver, but NOT kernel IPC.
# GitHub CI and ordinary local test runs use the real listener above.
import os
import queue
from unittest.mock import patch


class _MemorySocket:
    def __init__(self, server):
        self.server = server
        self.timeout = None
        self.closed = False

    def settimeout(self, timeout):
        self.timeout = timeout

    def connect(self, path):
        if path != self.server.path:
            raise OSError("wrong mock socket path")
        self.server.ready.set()

    def send(self, packet):
        if self.closed:
            raise OSError("mock socket closed")
        self.server.requests.put(bytes(packet))
        return len(packet)

    def recvmsg(self, size):
        if self.closed:
            return b"", [], 0, None
        try:
            packet = self.server.events.get(timeout=self.timeout)
        except queue.Empty:
            raise socket.timeout()
        if packet is None:
            return b"", [], 0, None
        return packet[:size], [], socket.MSG_TRUNC if len(packet) > size else 0, None

    def shutdown(self, _):
        self.close()

    def close(self):
        if not self.closed:
            self.closed = True
            self.server.requests.put(None)
            self.server.events.put(None)


class MemoryMockServer:
    def __init__(self, handler):
        self.handler = handler
        self.path = "mock-dali"
        self.ready = threading.Event()
        self.requests = queue.Queue()
        self.events = queue.Queue()
        self.packets = []
        self.failure = None
        self.sock = _MemorySocket(self)
        self.client = self.sock
        self._patch = patch("dalibb.transport.socket.socket", return_value=self.sock)
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self):
        try:
            while True:
                data = self.requests.get()
                if data is None:
                    return
                self.packets.append((time.monotonic(), data))
                self.handler(self, data)
        except Exception as exc:
            self.failure = exc
        finally:
            self.events.put(None)

    def emit(self, packet):
        if not self.ready.wait(2):
            raise RuntimeError("no mock client")
        self.events.put(bytes(packet))

    def __enter__(self):
        self._patch.start()
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.sock.close()
        self.thread.join(3)
        self._patch.stop()
        if self.failure:
            raise self.failure
        if self.thread.is_alive():
            raise RuntimeError("memory mock server did not stop")


if os.getenv("DALIBB_TEST_FAKE_SOCKET") == "1":
    MockServer = MemoryMockServer
