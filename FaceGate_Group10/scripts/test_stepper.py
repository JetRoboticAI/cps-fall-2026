"""Short 28BYJ-48 / ULN2003 half-step test; pin order must be IN1 IN2 IN3 IN4.

Use Raspberry Pi OS system Python (python3), which has lgpio installed.
"""
import argparse
import time

HALF_STEPS = (
    (1, 0, 0, 0), (1, 1, 0, 0), (0, 1, 0, 0), (0, 1, 1, 0),
    (0, 0, 1, 0), (0, 0, 1, 1), (0, 0, 0, 1), (1, 0, 0, 1),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pins', type=int, nargs=4, required=True,
                        metavar=('IN1', 'IN2', 'IN3', 'IN4'), help='BCM GPIO numbers, not physical pin numbers')
    parser.add_argument('--steps', type=int, default=256, help='Half-steps in each direction, default 256')
    parser.add_argument('--delay', type=float, default=.003, help='Seconds per half-step, default 0.003')
    parser.add_argument('--dry-run', action='store_true', help='Show plan without accessing GPIO')
    args = parser.parse_args()
    if len(set(args.pins)) != 4 or any(pin < 2 or pin > 27 for pin in args.pins):
        parser.error('Choose four different header GPIOs, using BCM numbers 2–27.')
    if not 1 <= args.steps <= 1024 or not .002 <= args.delay <= .02:
        parser.error('Use 1–1024 half-steps and a delay between 0.002 and 0.02 seconds.')
    print(f'IN1..IN4 -> BCM {args.pins}; {args.steps} half-steps forward and back.')
    if args.dry_run:
        print('Dry run only: GPIO was not accessed.')
        return
    import lgpio
    handle = lgpio.gpiochip_open(0)
    claimed = []
    try:
        for pin in args.pins:
            lgpio.gpio_claim_output(handle, pin, 0)
            claimed.append(pin)
        for name, indices in [('Forward', range(args.steps)), ('Reverse', range(args.steps - 1, -1, -1))]:
            print(name, flush=True)
            for index in indices:
                for pin, value in zip(args.pins, HALF_STEPS[index % 8]):
                    lgpio.gpio_write(handle, pin, value)
                time.sleep(args.delay)
            time.sleep(.3)
        print('Pulse sequence completed. Check that the shaft moved in both directions.')
    finally:
        for pin in claimed:
            lgpio.gpio_write(handle, pin, 0)
            lgpio.gpio_free(handle, pin)
        lgpio.gpiochip_close(handle)
        print('Motor coils switched off.')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('Test interrupted.')
