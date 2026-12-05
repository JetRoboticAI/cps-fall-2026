"""SG90 diagnostic using DMA-timed pigpio. Physical pin 12 = BCM GPIO18.

The local pigpiod daemon must be started first; no software PWM fallback is used.
"""
import argparse
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '.servo'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--center-only', action='store_true', help='Hold neutral for 3 seconds without a sweep')
    parser.add_argument('--dry-run', action='store_true', help='Print the plan without connecting to GPIO')
    args = parser.parse_args()
    sequence = [('Center', 1500)] if args.center_only else [
        ('Center', 1500), ('Side A', 1300), ('Side B', 1700), ('Center', 1500)]
    if args.dry_run:
        print('DMA-timed PWM, BCM GPIO18, 50 Hz. Sequence:', sequence)
        print('Dry run: GPIO was not accessed.')
        return
    import pigpio
    pi = pigpio.pi('localhost', 8888, show_errors=False)
    if not pi.connected:
        pi.stop()
        raise RuntimeError('Local pigpiod is not running. Start it with the command in README.md (SG90 section).')
    try:
        pi.set_mode(18, pigpio.OUTPUT)
        print('Test starts in 3 seconds. Watch the unloaded servo arm.', flush=True)
        time.sleep(3)
        for label, pulse in sequence:
            print(f'{label}: {pulse} us, DMA-timed PWM', flush=True)
            result = pi.set_servo_pulsewidth(18, pulse)
            if result < 0:
                raise RuntimeError(f'pigpio rejected the servo command: {result}')
            time.sleep(3 if args.center_only else 2)
    finally:
        pi.set_servo_pulsewidth(18, 0)
        pi.write(18, 0)
        pi.stop()
        print('PWM stopped. Signal LOW; the 5V supply remains connected.', flush=True)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('Test interrupted.', flush=True)
    except (RuntimeError, ImportError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
