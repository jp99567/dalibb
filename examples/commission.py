"""Run python-dali commissioning for currently unaddressed control gear."""
import argparse
from dali.sequences import Commissioning
from dalibb import DaliBBDriver


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", default="/run/dali.sock")
    parser.add_argument("--apply", action="store_true",
                        help="program new short addresses (default: dry run)")
    args = parser.parse_args()
    print("Commissioning:", "program unaddressed gear" if args.apply else "dry run")

    def progress(p):
        if p.message:
            print(p.message)

    with DaliBBDriver(args.socket) as driver:
        driver.run_sequence(Commissioning(readdress=False, dry_run=not args.apply),
                            progress=progress)


if __name__ == "__main__":
    main()
