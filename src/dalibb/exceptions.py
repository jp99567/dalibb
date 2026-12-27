"""Errors exposed to python-dali and its consumers."""
from dali.exceptions import CommunicationError


class ProtocolError(CommunicationError):
    """Malformed or unexpected binary packet; connection is unusable."""


class TransportError(CommunicationError):
    """Connection or socket I/O failure."""


class TxTimeout(CommunicationError):
    """No terminal transmit event arrived; outcome is unknown."""


class TxRejected(CommunicationError):
    """PRU reported a failed or rejected transmission."""

    def __init__(self, event):
        self.event = event
        super().__init__(f"PRU transmission failed: {event.code.name}")


class TimingError(CommunicationError):
    """Host timing or observed bus traffic prevented a reliable operation."""
