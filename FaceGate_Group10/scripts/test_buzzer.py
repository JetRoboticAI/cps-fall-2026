"""Brief buzzer tests on BCM GPIO23 / physical pin16; power is 3.3V."""
import time
import lgpio


def main():
    handle = lgpio.gpiochip_open(0)
    claimed = False
    try:
        lgpio.gpio_claim_output(handle, 23, 0)
        claimed = True
        print('Buzzer test starts in 3 seconds.', flush=True)
        time.sleep(3)
        print('Active buzzer test: two short HIGH pulses.', flush=True)
        for _ in range(2):
            lgpio.gpio_write(handle, 23, 1)
            time.sleep(.2)
            lgpio.gpio_write(handle, 23, 0)
            time.sleep(.3)
        time.sleep(.5)
        print('Passive buzzer test: two short 2 kHz tones.', flush=True)
        for _ in range(2):
            lgpio.tx_pwm(handle, 23, 2000, 50, 0, 400)
            time.sleep(.3)
            lgpio.gpio_write(handle, 23, 0)
            time.sleep(.2)
    finally:
        if claimed:
            lgpio.gpio_write(handle, 23, 0)
            lgpio.gpio_free(handle, 23)
        lgpio.gpiochip_close(handle)
        print('Finished. Signal LOW; GPIO released.', flush=True)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('Test interrupted.', flush=True)
