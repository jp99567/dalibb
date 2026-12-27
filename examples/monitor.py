"""Monitor raw DALI events (exclusive client, no transmit)."""
import argparse
from dalibb import DaliBBDriver


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", default="/run/dali.sock")
    args = parser.parse_args()
    try:
        with DaliBBDriver(args.socket) as driver:
            while True:
                event = driver.get_event()
                if event.bit_count is None:
                    print(event.code.name, flush=True)
                else:
                    print(f"{event.code.name}: {event.bit_count} bits "
                          f"0x{event.frame:0{(event.bit_count + 3) // 4}x}", flush=True)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
