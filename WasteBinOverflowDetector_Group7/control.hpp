#pragma once

#include <chrono>
#include <condition_variable>
#include <deque>
#include <mutex>
#include <optional>

using Clock = std::chrono::steady_clock;
using namespace std::chrono_literals;

enum class Mode { record, recognize };
enum class Input { record, recognize, press };
enum class Action { none, start, stop };
enum class Phase { ready, starting, active, stopping };

struct Controller {
    Mode mode;
    Phase phase = Phase::ready;

    Action handle(Input input) {
        if (input != Input::press) {
            mode = input == Input::record ? Mode::record : Mode::recognize;
            if (phase == Phase::ready) return Action::none;
        } else if (phase == Phase::ready) {
            phase = Phase::starting;
            return Action::start;
        }
        phase = Phase::stopping;
        return Action::stop;
    }

    void started() {
        if (phase == Phase::starting) phase = Phase::active;
    }

    void ended() { phase = Phase::ready; }
};

class Debouncer {
public:
    Debouncer(bool initial, Clock::duration interval)
        : stable_(initial), candidate_(initial), interval_(interval) {}

    std::optional<bool> sample(bool level, Clock::time_point now) {
        if (level != candidate_) {
            candidate_ = level;
            changed_ = now;
        }
        if (candidate_ == stable_ || now - changed_ < interval_) return {};
        stable_ = candidate_;
        return stable_;
    }

private:
    bool stable_, candidate_;
    Clock::duration interval_;
    Clock::time_point changed_{};
};

class Inputs {
public:
    bool push(Input event) {
        std::lock_guard lock(mutex_);
        if (queue_.size() == 256) {
            overflow_ = true;
            return false;
        }
        queue_.push_back(event);
        changed_.notify_one();
        return true;
    }

    std::optional<Input> pop() {
        std::lock_guard lock(mutex_);
        if (queue_.empty()) return {};
        const auto event = queue_.front();
        queue_.pop_front();
        return event;
    }

    bool overflow() {
        std::lock_guard lock(mutex_);
        return overflow_;
    }

    void wait(bool acceptInput) {
        std::unique_lock lock(mutex_);
        changed_.wait_for(lock, 10ms, [&] {
            return overflow_ || (acceptInput && !queue_.empty());
        });
    }

private:
    std::mutex mutex_;
    std::condition_variable changed_;
    std::deque<Input> queue_;
    bool overflow_ = false;
};

class AlertInterval {
public:
    bool accept(bool detected, Clock::time_point now) {
        if (!detected || (next_ && now < *next_)) return false;
        next_ = now + 1s;
        return true;
    }
private:
    std::optional<Clock::time_point> next_;
};
