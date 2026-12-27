# Implementation and validation plan

## Initial development branch

- [x] Define exact little-endian code/payload ABI from the PRU header.
- [x] Implement one SEQPACKET client and background receiver.
- [x] Implement synchronous python-dali 0.11 send, typed responses, TX and RX timeouts.
- [x] Implement configurable inter-frame delays, send-twice and EnableDeviceType.
- [x] Execute generator sequences under a transaction lock.
- [x] Add real-socket mock server and explicit in-memory fallback; test normal, error, disconnect, concurrency and commissioning paths.
- [x] Provide hardware scan/commissioning/monitor examples and documentation.
- [ ] Verify real SEQPACKET tests in an unrestricted Linux environment/CI.

## BeagleBone integration (owner and assistant)

1. Implement or confirm the server contract described in README; use an actual socket path.
2. Install this package in a virtualenv on the device.
3. Run monitor and scan separately on an isolated test bus; verify 16-bit TX and 8-bit RX payloads against PRU logs.
4. Measure physical TX→TX, RX→TX and query-response windows with a bus capture. Adjust host timing conservatively; verify under control-process load.
5. Check every terminal TX failure and missing status, ensuring no automatic retry after uncertain results. Verify reconnect/drain behavior.
6. Run commissioning dry-run against a small isolated bus containing addressed and unaddressed gear. Only then explicitly program unaddressed gear; check address preservation.
7. Test a send-twice configuration command and DT8 prefix; validate physical timing and correct device behavior.
8. Investigate RX framing/collision behavior and late replies; consider a PRU-side timing classification only if required.
9. Extend dgomes/dali2mqtt with a dalibb driver option and test Home Assistant discovery/control; do not run a separate commissioning client simultaneously.
10. Add packaging/release metadata and select a license with repository owner before distribution.

The first version is not a full DALI-2 multi-master controller and does not claim certification. Keep the binary protocol stable unless the firmware owner agrees to a new version.
