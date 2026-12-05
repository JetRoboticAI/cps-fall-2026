"""Start this project's local pigpio driver for servo GPIO18 and buzzer GPIO23.

Run once with sudo. This configures the driver; it does not move the servo or beep.
"""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '.servo'))


def main():
    if os.geteuid() != 0:
        raise RuntimeError('Run: sudo python3 scripts/start_hardware.py')
    binary = ROOT / '.servo/pigpiod'
    if not binary.is_file():
        raise RuntimeError('Project pigpio binary is missing. See README SG90 setup.')
    import pigpio
    pigpio.exceptions = False  # An idle GPIO returns a negative "not in use" code.
    client = pigpio.pi('localhost', 8888, show_errors=False)
    try:
        if client.connected and (client.get_servo_pulsewidth(18) > 0 or client.get_PWM_dutycycle(23) > 0):
            raise RuntimeError('Hardware is active. Wait for the current action to complete before restarting the driver.')
    finally:
        client.stop()
    listing = subprocess.run(['pgrep', '-x', 'pigpiod'], capture_output=True, text=True)
    owned = []
    for value in listing.stdout.split():
        pid = int(value)
        command = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')[0].decode()
        if Path(command).resolve() != binary:
            raise RuntimeError('Another pigpio installation is running. Stop it before using the project driver.')
        owned.append(pid)
    for pid in owned:
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 4
    while any(Path(f'/proc/{pid}/cmdline').exists() and Path(f'/proc/{pid}/cmdline').read_bytes()
              for pid in owned):
        if time.monotonic() > deadline:
            raise RuntimeError('Previous driver has not stopped. Try again shortly.')
        time.sleep(.1)
    env = os.environ.copy()
    env['LD_LIBRARY_PATH'] = str(ROOT / '.servo')
    subprocess.run([str(binary), '-l', '-x', '0x840000'], env=env, check=True)
    time.sleep(.5)
    client = pigpio.pi('localhost', 8888, show_errors=False)
    try:
        if not client.connected:
            raise RuntimeError('Driver did not start. Check the terminal output above.')
        print('Hardware driver ready: localhost:8888; GPIO18 servo + GPIO23 buzzer. No motion commanded.')
    finally:
        client.stop()


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
