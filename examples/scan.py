"""Scan already-addressed control gear; queries only."""
import argparse
from dali.address import Short
from dali.gear.general import QueryControlGearPresent
from dalibb import DaliBBDriver


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", default="/run/dali.sock")
    args = parser.parse_args()
    with DaliBBDriver(args.socket) as driver:
        for index in range(64):
            response = driver.send(QueryControlGearPresent(Short(index)))
            if response.value:
                print(f"Found control gear at {index}")


if __name__ == "__main__":
    main()
