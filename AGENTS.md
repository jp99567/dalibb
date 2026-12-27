# DALIdriverbb development guidelines

- Preserve the existing binary ABI in `jp99567/byt`, branch `dali-driver`, `pru/rpm_iface.h` and `pru/main.c`. Do not change the PRU or control process unless explicitly requested.
- Target Linux/BeagleBone and python-dali 0.11; keep the synchronous `send(command)` API suitable for dgomes/dali2mqtt. Do not modify/pin to a newer upstream API without a migration plan.
- Use little-endian 32-bit records on one AF_UNIX/SOCK_SEQPACKET connection; no length prefix, no transaction IDs or new firmware commands.
- Only a single reader consumes the socket. Serialize commands, repeated sends, device type prefixes and commissioning sequences under the transaction lock.
- Enforce host-side gaps and response windows. Use monotonic time. Distinguish missing backward response (normal) from missing terminal TX status (unknown outcome, invalidate connection).
- Do not automatically replay uncertain transmissions. Treat all PRU events as observable; do not silently discard framing errors during a query.
- Initial scope is single-controller operation. Document assumptions, particularly late/unidentified frames and non-real-time Linux timing. Hardware timing changes must be validated on the BeagleBone.
- Prefer the standard library and maintain Python 3.9 compatibility. Use the real python-dali dependency for tests.
- Run `python -m unittest discover -s tests -v` before committing. If the environment blocks SEQPACKET, use `DALIBB_TEST_FAKE_SOCKET=1` explicitly and disclose that real IPC tests were not run.
- Keep automatic addressing examples non-destructive by default; require an explicit flag for programming short addresses.
- Update README and PLAN with changes and limitations. Do not pick a project license, merge a feature branch, or change another repository without the owner's approval.
