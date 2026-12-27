# dalibb

A standalone, synchronous [python-dali](https://github.com/sde1000/python-dali) driver for the BeagleBone PRU DALI interface in [jp99567/byt](https://github.com/jp99567/byt/tree/dali-driver). The transport is a local Linux `AF_UNIX/SOCK_SEQPACKET` socket served by the control process, which owns the PRU via RPMsg.

This first version intentionally targets **python-dali 0.11**, because [dgomes/dali2mqtt](https://github.com/dgomes/dali2mqtt) uses that version and synchronous `send(command)` calls. It does not modify either upstream project, the PRU firmware, or the control process.

## Installation

Linux with Python 3.9+:

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
```

The UNIX socket server must already be running. `/run/dali.sock` is a proposed default, not a required server path; pass the actual path. It may be a filesystem path or a Linux abstract socket address passed as bytes.

## Quick start

```python
from dalibb import DaliBBDriver
from dali.address import Short
from dali.gear.general import QueryControlGearPresent, QueryActualLevel

with DaliBBDriver("/run/dali.sock") as driver:
    if driver.send(QueryControlGearPresent(Short(0))).value:
        print(driver.send(QueryActualLevel(Short(0))).value)
```

The driver also exposes `connect()`, `close()` / `disconnect()`, `connected`, `run_sequence(seq, progress=...)`, and a thread-safe observational `get_event(timeout=...)` API. A bounded event queue retains copies of all incoming messages, including unsolicited forward frames and TX status; it does not consume any transaction responses. On overflow, the oldest entry is discarded and `dropped_events` increases.

To scan addressed control gear:

```sh
python examples/scan.py --socket /run/dali.sock
```

To commission only unaddressed gear (the default is an address-assignment dry run):

```sh
python examples/commission.py --socket /run/dali.sock
python examples/commission.py --socket /run/dali.sock --apply
```

The dry run still performs initialization, randomization and binary search on the DALI bus; it does not program or clear short addresses. Use a test bus first. `--apply` writes new short addresses; it never requests a full readdress. After an interrupted commissioning session, verify bus/gear state before restarting.

For passive diagnostics:

```sh
python examples/monitor.py --socket /run/dali.sock
```

This monitor owns the single socket connection; do not run it alongside the driver/MQTT service.

## Architecture

```text
python-dali command / sequence / future MQTT bridge
                |
        DaliBBDriver.send()
        transaction lock (one outstanding TX)
                |
       SocketTransport receiver thread
                |
       AF_UNIX / SOCK_SEQPACKET
                |
        control process (RPMsg owner)
                |
              PRU / physical DALI bus
```

The receiver thread runs continuously. The driver consumes its own terminal TX statuses and correlates backward responses with the active query; all messages remain observable through the event queue. A successful query with no backward frame returns `command.response(None)`, not Python `None`. A nonquery returns `None`. An RX error in the active response window produces `BackwardFrameError(255)`, as expected by `Compare` and other yes/no queries.

`sendtwice` and the DT-specific command prefix are handled at the driver layer. `run_sequence()` executes the existing python-dali generator while holding a reentrant transaction lock. Progress callbacks run on the calling thread; do not send unrelated commands from them. Applications can use `with driver.transaction_lock:` around larger related operations.

### Binary socket contract

ABI source: [pru/rpm_iface.h](https://github.com/jp99567/byt/blob/dali-driver/pru/rpm_iface.h) and [pru/main.c](https://github.com/jp99567/byt/blob/dali-driver/pru/main.c). All integers are unsigned 32-bit little-endian on the socket; existing nonnegative signed enum representations have the same bytes. Each record must be one socket message, not a stream.

| Direction | Record | Size |
|---|---|---:|
| Client → server | command=8, bit_count, frame | 12 bytes |
| Server → client | event=23, bit_count, frame | 12 bytes |
| Server → client | any other DALI event | 4 bytes |

Frame values are right-aligned (bit 0 is LSB) and exclude the start/stop conditions. The binary codec supports 1–32 data bits; the high-level command driver transmits 16- and 24-bit forward frames.

| Event | Value | Handling |
|---|---:|---|
| eDaliTxOk | 18 | Terminal successful TX |
| eDaliTxCollision | 19 | Terminal TX failure |
| eDaliInternalError | 20 | Terminal TX failure |
| eDaliBusy | 21 | Terminal TX rejection |
| eDaliLineBusy | 22 | Terminal TX rejection |
| eDaliReceived | 23 | Observed frame |
| eDaliRxError | 24 | Observed receive error |
| eDaliTxNotMirrored | 25 | Terminal TX failure |

Server responsibilities:

- Allow exactly one DALI client/command owner.
- Forward all DALI events in PRU order, without dropping or batching records.
- Emit exactly one terminal TX status per submitted TX command, before any backward response to it.
- Do not replay old TX statuses into a newly accepted connection. If a client disconnects with a TX in flight, finish/drain it before accepting a new TX.
- Do not send non-DALI RPMsg messages on this socket. Invalid or oversized records invalidate the connection.
- Set appropriate filesystem socket permissions; no authentication is added by the binary protocol.

### Timing policy

The PRU intentionally does not enforce inter-frame gaps. The upper driver uses `time.monotonic()` and holds the transaction lock through the response window and repeated commands.

| Configurable Timing setting (seconds) | Default | Meaning |
|---|---:|---|
| inter_frame_gap | 0.020 | Quiet interval measured from last received bus event/TX status |
| rx_timeout | 0.050 | Wait after eDaliTxOk for a complete backward-frame event |
| tx_timeout | 0.250 | Deadline to receive terminal TX status; also socket I/O timeout |
| repeat_window | 0.100 | Maximum observed interval from first TX_OK to second TX_OK |
| idle_timeout | 1.0 | Maximum wait for a quiet bus before sending |

The gap is deliberately conservative for initial single-controller experiments. The independent physical response window and forward/backward frame lengths are described in [Microchip AN1465, p. 5](https://ww1.microchip.com/downloads/en/AppNotes/01465A.pdf); the send-twice timing also appears in the [Espressif DALI driver documentation](https://components.espressif.com/components/espressif/dali). These defaults are engineering starting values, **not an assertion of IEC 62386 compliance**. Do not shorten physical bus timing just because tests use simulated shorter gaps. Linux scheduling, RPMsg and socket delay, current PRU TX/RX completion semantics and equipment tolerances must be measured on the actual device.

```python
from dalibb import DaliBBDriver, Timing

driver = DaliBBDriver("/run/dali.sock", timing=Timing(
    inter_frame_gap=0.020, rx_timeout=0.050,
    tx_timeout=0.250, repeat_window=0.100,
))
```

The optional legacy `send(command, timeout=250)` argument overrides the TX-status deadline in milliseconds only. The RX timeout is configured separately. On normal RX timeout, the next TX waits another quiet interval. After an unknown TX outcome (missing terminal event, lost socket or invalid packet), the connection is invalidated. There is **no automatic command replay**. Explicit terminal TX failures are reported as `TxRejected`, whose `event` has the corresponding PRU code; callers decide if retry is safe. A send-twice failure does not silently replay a configuration command.

### Assumptions and limitations

- Initial single application-controller operation. This is not a DALI-2 multi-master arbitration implementation.
- No transaction ID or physical timestamp in the unchanged wire ABI. A backward frame can be correlated only by event ordering and the host response window. A late/unrelated response cannot be perfectly distinguished from the current response. If necessary, add hardware-side response-window classification in a future ABI revision with agreement from the firmware owner.
- `eDaliRxError` cannot distinguish a malformed backward frame from an unrelated forward frame. We interpret it as a backward error only after successful TX, inside the active query window. An observed non-backward frame during that window causes a transaction error rather than accepting an ambiguous response.
- The upper timing policy waits from observed events, not physical edges. The repeated-command deadline is checked conservatively using host times and nominal frame length; it cannot guarantee physical timing under scheduling delays.
- No automatic retries, bus power control, firmware management, full DALI-2 event interpretation, or MQTT integration in this initial version.
- Socket server and hardware timing must be verified on the BeagleBone. The tests use scripted events, not a physical DALI bus.

## Tests

```sh
python -m unittest discover -s tests -v
```

Default tests use a real UNIX SEQPACKET mock server. In a restricted environment that prohibits opening that socket type, run the exact same driver/transport logic against an explicit in-memory substitute:

```sh
DALIBB_TEST_FAKE_SOCKET=1 python -m unittest discover -s tests -v
```

This checks binary serialization, TX/RX transactions, positive/no/error responses, command repeat timing, serialization, malformed/disconnected sockets, DT8 and a dry-run commissioning sequence against the real python-dali library. The in-memory mode does **not** validate the Linux socket API. CI uses the normal real socket tests. The scripted gear is deliberately minimal and not a standards-conformance simulator.

## Next steps

See [PLAN.md](PLAN.md) and [AGENTS.md](AGENTS.md). MQTT integration can use the synchronous `DaliBBDriver` where `dgomes/dali2mqtt` currently selects Hasseb, Tridonic or daliserver. The gateway is not modified in this repository.

No project license has been selected yet; the repository owner should choose one before distributing the code. The upstream python-dali dependency has its own LGPL terms.
