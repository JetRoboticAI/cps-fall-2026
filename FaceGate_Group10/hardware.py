"""SG90 and passive-buzzer feedback for trusted recognition decisions."""
import importlib.util
import json
import logging
from pathlib import Path
import threading
import time

ROOT = Path(__file__).resolve().parent
log = logging.getLogger(__name__)


def load_pigpio():
    spec = importlib.util.spec_from_file_location('facegate_pigpio', ROOT / '.servo/pigpio.py')
    if spec is None or spec.loader is None:
        raise RuntimeError('pigpio is not installed. See the SG90 section of README.md.')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AccessHardware:
    def __init__(self, config_path=None, client_factory=None, sleep=time.sleep):
        self.config_path = Path(config_path or ROOT / 'hardware.json')
        self.config = json.loads(self.config_path.read_text())
        self.validate(self.config)
        self.client_factory, self.sleep = client_factory, sleep
        self.client = None
        self.lock = threading.Lock()
        self.last_result = None
        self.error = None
        self.moving = False

    @staticmethod
    def validate(config):
        if type(config.get('enabled')) is not bool:
            raise ValueError('hardware.enabled must be true or false')
        if config.get('servo_pin') != 18 or config.get('buzzer_pin') != 23:
            raise ValueError('This wiring uses BCM GPIO18 for the servo and GPIO23 for the buzzer')
        for key in ('closed_pulse_us', 'open_pulse_us'):
            value = config.get(key)
            if type(value) is not int or not 1000 <= value <= 2000:
                raise ValueError('Servo pulses must stay inside the configured 1000–2000 us range')
        for key, low, high in [('hold_seconds', .1, 5), ('short_beep_seconds', .05, .3),
                               ('beep_gap_seconds', .05, .5), ('long_beep_seconds', .4, 2)]:
            value = config.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise ValueError(f'Invalid hardware setting: {key}')

    def _connect(self):
        if self.client is not None and self.client.connected:
            return self.client
        if self.client is not None:
            self.client.stop()
        self.client = (self.client_factory() if self.client_factory else
                       load_pigpio().pi('localhost', 8888, show_errors=False))
        if not self.client.connected:
            raise RuntimeError('pigpio is offline. Start the servo driver from the README.')
        return self.client

    @staticmethod
    def _check(code):
        if code < 0:
            raise RuntimeError(f'GPIO command rejected ({code}). Check the driver GPIO permission mask.')

    def status(self):
        connected = False
        # Do not block HTTP status polling while a physical cycle is running.
        if self.lock.acquire(blocking=False):
            try:
                try:
                    if self.config['enabled']:
                        client = self._connect()
                        client.get_current_tick()
                        connected = True
                    if connected and self.error and self.error.startswith('pigpio is offline'):
                        self.error = None
                except Exception as exc:
                    self.error = str(exc)
                    if self.client is not None:
                        self.client.stop()
                        self.client = None
            finally:
                self.lock.release()
        elif self.client is not None:
            connected = bool(self.client.connected)
        return {'enabled': self.config['enabled'], 'connected': connected, 'busy': self.moving,
                'servo_pin': 18, 'buzzer_pin': 23, 'closed_pulse_us': self.config['closed_pulse_us'],
                'open_pulse_us': self.config['open_pulse_us'], 'hold_seconds': self.config['hold_seconds'],
                'error': self.error, 'last_result': self.last_result}

    def set_enabled(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('enabled must be true or false')
        if not self.lock.acquire(blocking=False):
            raise RuntimeError('A hardware cycle is in progress. Wait for it to return to rest.')
        try:
            config = {**self.config, 'enabled': enabled}
            temporary = self.config_path.with_suffix('.tmp')
            temporary.write_text(json.dumps(config, indent=2) + '\n')
            temporary.replace(self.config_path)
            self.config = config
        finally:
            self.lock.release()
        return self.status()

    def _beep(self, pi, count, duration):
        self._check(pi.set_mode(23, 1))
        self._check(pi.set_PWM_frequency(23, 2000))
        self._check(pi.set_PWM_range(23, 255))
        try:
            for index in range(count):
                self._check(pi.set_PWM_dutycycle(23, 128))
                self.sleep(duration)
                self._check(pi.set_PWM_dutycycle(23, 0))
                if index < count - 1:
                    self.sleep(self.config['beep_gap_seconds'])
        finally:
            pi.set_PWM_dutycycle(23, 0)
            pi.write(23, 0)

    def _move(self, pi, start, end):
        direction = 20 if end > start else -20
        for pulse in range(start + direction, end, direction):
            self._check(pi.set_servo_pulsewidth(18, pulse))
            self.sleep(.02)
        self._check(pi.set_servo_pulsewidth(18, end))

    def apply(self, decision):
        if decision not in ('matched', 'unknown', 'denied'):
            return None
        with self.lock:
            if not self.config['enabled']:
                return {'status': 'disabled', 'decision': decision, 'message': 'Hardware feedback is disabled.'}
            self.moving = True
            pi, servo_started = None, False
            result = {'status': 'completed', 'decision': decision, 'servo_commanded': False,
                      'beeps': 2 if decision == 'matched' else 1,
                      'pattern': 'two_short' if decision == 'matched' else 'one_long'}
            try:
                pi = self._connect()
                # Validate buzzer control before sending any servo movement command.
                self._beep(pi, result['beeps'], self.config[
                    'short_beep_seconds' if decision == 'matched' else 'long_beep_seconds'])
                if decision == 'matched':
                    self._check(pi.set_mode(18, 1))
                    servo_started = True
                    self._check(pi.set_servo_pulsewidth(18, self.config['closed_pulse_us']))
                    self.sleep(.35)
                    self._move(pi, self.config['closed_pulse_us'], self.config['open_pulse_us'])
                    result['servo_commanded'] = True
                    self.sleep(self.config['hold_seconds'])
                    self._move(pi, self.config['open_pulse_us'], self.config['closed_pulse_us'])
                    self.sleep(.35)
                result['message'] = ('Two short beeps; servo cycle completed and returned to rest.'
                                     if decision == 'matched' else 'One long beep; servo was not commanded.')
                self.error = None
            except Exception as exc:
                log.exception('Hardware feedback failed')
                self.error = str(exc)
                result.update(status='error', message=str(exc))
            finally:
                if pi is not None:
                    try:
                        if servo_started:
                            # Best effort return on interrupted/error cycles; no servo commands on unknown.
                            pi.set_servo_pulsewidth(18, self.config['closed_pulse_us'])
                            self.sleep(.35)
                            pi.set_servo_pulsewidth(18, 0)
                            pi.write(18, 0)
                        pi.set_PWM_dutycycle(23, 0)
                        pi.write(23, 0)
                    except Exception:
                        log.exception('Hardware cleanup failed')
                        result.update(status='error', message=result.get('message', '') +
                                      ' Hardware cleanup failed. Check servo position.')
                        self.error = result['message']
                if result['status'] == 'error' and self.client is not None:
                    self.client.stop()
                    self.client = None
                self.moving = False
            self.last_result = {**result, 'time': time.time()}
            return result

    def stop(self):
        with self.lock:
            if self.client is not None:
                self.client.stop()
                self.client = None
