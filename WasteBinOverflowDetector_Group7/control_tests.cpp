#include "control.hpp"

#include <iostream>
#include <stdexcept>

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

int main() {
    Controller record{Mode::record};
    require(record.phase == Phase::ready, "record switch should start ready");
    Controller control{Mode::recognize};
    require(control.phase == Phase::ready, "recognition switch should start ready");
    require(control.handle(Input::press) == Action::start, "ready press starts recognition");
    require(control.phase == Phase::starting, "starting must wait for worker");
    control.started();
    require(control.phase == Phase::active, "worker startup should activate recognition");

    Inputs queue;
    queue.push(Input::record);
    queue.push(Input::press);
    queue.push(Input::recognize);
    require(control.handle(queue.pop().value()) == Action::stop, "mode change stops activity");
    require(control.mode == Mode::record && control.phase == Phase::stopping,
            "switch mode applies without starting during shutdown");
    control.ended();
    require(control.handle(queue.pop().value()) == Action::start, "queued press starts recording");
    require(control.handle(queue.pop().value()) == Action::stop, "queued switch stops startup");
    control.started();
    require(control.phase == Phase::stopping, "late worker startup must not reactivate");
    control.ended();
    require(!queue.pop() && control.mode == Mode::recognize && control.phase == Phase::ready,
            "queued events should be consumed in order");

    control.handle(Input::press);
    control.ended();
    require(control.phase == Phase::ready, "startup failure returns to ready");
    control.handle(Input::press);
    control.started();
    require(control.handle(Input::press) == Action::stop, "active press requests graceful stop");
    control.ended();
    control.handle(Input::press);
    control.started();
    control.ended();
    require(control.phase == Phase::ready, "unexpected worker exit returns to ready");
    for (int i = 0; i < 256; ++i) require(queue.push(Input::press), "queue capacity");
    require(!queue.push(Input::press) && queue.overflow(), "queue reports overflow");

    const auto start = Clock::time_point{};
    Debouncer button(true, 50ms);
    require(!button.sample(false, start), "first LOW must be debounced");
    require(!button.sample(true, start + 10ms), "bounce should be ignored");
    require(!button.sample(false, start + 15ms), "bounce restarts deadline");
    require(!button.sample(false, start + 64ms), "press needs full debounce period");
    require(button.sample(false, start + 65ms) == false, "stabilized LOW is one press");
    require(!button.sample(false, start + 200ms), "holding must not repeat");
    require(!button.sample(true, start + 210ms), "release must debounce");
    require(button.sample(true, start + 260ms) == true, "stabilized HIGH rearms button");
    require(!button.sample(false, start + 280ms), "second press must debounce");
    require(button.sample(false, start + 330ms) == false, "second press should arrive");

    AlertInterval alerts;
    require(!alerts.accept(false, start), "empty detection does not alert");
    require(alerts.accept(true, start), "first person alerts immediately");
    require(!alerts.accept(true, start + 999ms), "overlap should coalesce");
    require(alerts.accept(true, start + 1s), "continuous detections alert every second");
    require(!alerts.accept(false, start + 2s), "stale detections do not schedule alerts");
    require(alerts.accept(true, start + 2s), "new person alerts after interval");
    std::cout << "Control tests passed\n";
}
