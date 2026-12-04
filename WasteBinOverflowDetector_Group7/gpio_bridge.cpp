#include "control.hpp"
#include "mqtt.hpp"
#include "process.hpp"

#include <softTone.h>
#include <thread>
#include <wiringPi.h>

namespace {
constexpr int switchPin = 23;
constexpr int buttonPin = 24;
constexpr int ledPin = 16;
constexpr int buzzerPin = 25;

class Gpio {
public:
    Gpio() {
        if (wiringPiSetupGpio() < 0) throw std::runtime_error("WiringPi BCM setup failed");
        pinMode(ledPin, OUTPUT);
        digitalWrite(ledPin, LOW);
        pinMode(buzzerPin, OUTPUT);
        digitalWrite(buzzerPin, LOW);
        pinMode(switchPin, INPUT);
        pullUpDnControl(switchPin, PUD_UP);
        pinMode(buttonPin, INPUT);
        pullUpDnControl(buttonPin, PUD_OFF);
        if (softToneCreate(buzzerPin) != 0) {
            digitalWrite(buzzerPin, LOW);
            throw std::runtime_error("Could not initialize buzzer tone");
        }
    }

    ~Gpio() {
        ledOff();
        softToneStop(buzzerPin);
        digitalWrite(buzzerPin, LOW);
    }

    void command(std::string_view value) {
        if (value == "led:blink" && !nextBlink_) {
            nextBlink_ = Clock::now() + 1s;
            led_ = true;
            digitalWrite(ledPin, HIGH);
        } else if (value == "led:off") {
            ledOff();
        } else if (value == "buzzer:1000") {
            beep(1s);
        } else if (value == "buzzer:2000") {
            beep(2s);
        } else if (value == "buzzer:off") {
            silence();
        } else if (value == "off") {
            ledOff();
            silence();
        }
    }

    void tick(Clock::time_point now) {
        if (nextBlink_ && now >= *nextBlink_) {
            led_ = !led_;
            digitalWrite(ledPin, led_ ? HIGH : LOW);
            nextBlink_ = now + 1s;
        }
        if (beepEnd_ && now >= *beepEnd_) silence();
    }

private:
    void ledOff() {
        nextBlink_.reset();
        led_ = false;
        digitalWrite(ledPin, LOW);
    }

    void beep(Clock::duration duration) {
        softToneWrite(buzzerPin, 2000);
        beepEnd_ = Clock::now() + duration;
    }

    void silence() {
        softToneWrite(buzzerPin, 0);
        digitalWrite(buzzerPin, LOW);
        beepEnd_.reset();
    }

    bool led_ = false;
    std::optional<Clock::time_point> nextBlink_, beepEnd_;
};
}

int main() try {
    process::installSignals();
    const process::PidLock lock("/run/lock/sidewalk-gpio.pid");
    Gpio gpio;
    bool modeRequested = false;
    hardware::Mqtt mqtt("sidewalk-gpio", hardware::modeTopic, "offline", true,
        [&](const mosquitto_message& message) {
            if (message.retain) return;
            if (std::string_view(message.topic) == hardware::modeRequestTopic) modeRequested = true;
            else gpio.command(hardware::Mqtt::payload(message));
        });
    mqtt.subscribe(hardware::outputTopic, 1);
    mqtt.subscribe(hardware::modeRequestTopic, 0);
    bool recognize = digitalRead(switchPin) == HIGH;
    Debouncer mode(recognize, 20ms);
    Debouncer button(digitalRead(buttonPin) == HIGH, 50ms);
    const auto publishMode = [&] {
        mqtt.publish(hardware::modeTopic, recognize ? "recognize" : "record", 1, true);
    };
    publishMode();
    std::clog << "GPIO bridge connected to local MQTT\n";
    while (!process::terminated.test(std::memory_order_relaxed)) {
        mqtt.poll(0);
        const auto now = Clock::now();
        const auto value = mode.sample(digitalRead(switchPin) == HIGH, now);
        if (value) recognize = *value;
        if (std::exchange(modeRequested, false) || value) publishMode();
        if (const auto value = button.sample(digitalRead(buttonPin) == HIGH, now); value && !*value)
            mqtt.publish(hardware::buttonTopic, "press");
        gpio.tick(now);
        std::this_thread::sleep_for(2ms);
    }
    gpio.command("off");
    mqtt.publish(hardware::modeTopic, "offline", 1, true);
    return 0;
} catch (const process::InstanceAlreadyRunning& error) {
    std::cerr << "sidewalk_gpio: " << error.what() << '\n';
    return 73;
} catch (const std::exception& error) {
    std::cerr << "sidewalk_gpio: " << error.what() << '\n';
    return 1;
}
