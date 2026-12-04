#include "camera.hpp"
#include "control.hpp"
#include "event_storage.hpp"
#include "mqtt.hpp"
#include "process.hpp"

#include <atomic>
#include <iostream>
#include <opencv2/imgcodecs.hpp>
#include <stdexcept>
#include <string_view>
#include <thread>

namespace {
struct WorkerState {
    std::atomic<bool> started{false};
    std::atomic<bool> done{false};
    std::atomic<bool> alert{false};
    bool failed = false; // Read after joining the worker.
};

const char* modeName(Mode mode) {
    return mode == Mode::record ? "record" : "recognize";
}

int run(const std::filesystem::path& model, bool saveToDatabase) {
    process::installSignals();
    const process::PidLock lock("/run/lock/sidewalk.pid");
    Detector detector(model);
    checkCamera();
    if (process::terminated.test(std::memory_order_relaxed)) return 0;

    Inputs inputs;
    std::optional<Mode> initialMode;
    std::optional<Mode> lastMode;
    auto mqtt = std::make_unique<hardware::Mqtt>("sidewalk-app", hardware::outputTopic, "off", false,
        [&](const mosquitto_message& message) {
            const auto value = hardware::Mqtt::payload(message);
            if (std::string_view(message.topic) == hardware::modeTopic) {
                if (message.retain) return;
                if (value == "offline" && initialMode)
                    throw std::runtime_error("GPIO bridge went offline");
                if (value != "record" && value != "recognize") return;
                const auto mode = value == "record" ? Mode::record : Mode::recognize;
                if (!initialMode) initialMode = mode;
                else if (mode != lastMode) inputs.push(mode == Mode::record ? Input::record : Input::recognize);
                lastMode = mode;
            } else if (initialMode && !message.retain && value == "press") {
                inputs.push(Input::press);
            }
        });
    mqtt->subscribe(hardware::modeTopic, 1);
    mqtt->subscribe(hardware::buttonTopic, 0);
    const auto deadline = Clock::now() + 8s;
    auto nextRequest = Clock::now();
    while (!initialMode && !process::terminated.test(std::memory_order_relaxed)) {
        if (Clock::now() >= deadline) throw std::runtime_error("No switch state from the MQTT GPIO bridge");
        if (Clock::now() >= nextRequest) {
            mqtt->publish(hardware::modeRequestTopic, "mode");
            nextRequest = Clock::now() + 500ms;
        }
        mqtt->poll(100);
    }
    if (process::terminated.test(std::memory_order_relaxed)) return 0;
    Controller controller{*initialMode};
    WorkerState status;
    auto storage = saveToDatabase ? std::make_unique<EventStorage>() : nullptr;
    Recognition recognition(detector, storage.get());
    std::jthread worker;

    const auto ready = [&] { std::clog << modeName(controller.mode) << "_ready\n"; };
    const auto output = [&](std::string_view command) { mqtt->publish(hardware::outputTopic, command); };
    ready();
    output("buzzer:2000");
    const auto startupEnd = Clock::now() + 2s;
    auto beepEnd = startupEnd;
    bool failed = false;

    try {
        while (!process::terminated.test(std::memory_order_relaxed)) {
            mqtt->poll(0);
            if (inputs.overflow()) {
                std::cerr << "Input FIFO overflow; stopping because input events were lost\n";
                failed = true;
                break;
            }

            if (worker.joinable() && status.done) {
                worker.join();
                failed = failed || status.failed;
                controller.ended();
                output("led:off");
                status.alert = false;
                if (Clock::now() >= startupEnd) {
                    output("buzzer:off");
                    beepEnd = Clock::now();
                }
                ready();
            } else if (controller.phase == Phase::starting && status.started) {
                controller.started();
                std::clog << modeName(controller.mode) << "_active\n";
                output("led:blink");
            }

            if (controller.phase != Phase::stopping) {
                if (const auto event = inputs.pop()) {
                    const auto action = controller.handle(*event);
                    if (action == Action::start) {
                        status.started = status.done = status.alert = false;
                        status.failed = false;
                        const Mode selected = controller.mode;
                        std::clog << "Starting " << modeName(selected) << '\n';
                        worker = std::jthread([&, selected](std::stop_token stop) {
                            try {
                                const auto started = [&] { status.started = true; };
                                if (selected == Mode::record) recordVideo(stop, started);
                                else recognition.run(stop, started, status.alert);
                            } catch (const std::exception& error) {
                                status.failed = true;
                                std::cerr << modeName(selected) << " worker: " << error.what() << '\n';
                            }
                            status.done = true;
                        });
                    } else if (action == Action::stop) {
                        std::clog << "Stopping activity\n";
                        output("led:off");
                        if (Clock::now() >= startupEnd) {
                            output("buzzer:off");
                            beepEnd = Clock::now();
                        }
                        worker.request_stop();
                    } else {
                        ready();
                    }
                }
            }

            if (controller.phase == Phase::active && Clock::now() >= beepEnd && status.alert.exchange(false)) {
                output("buzzer:1000");
                beepEnd = Clock::now() + 1s;
            }
            inputs.wait(controller.phase != Phase::stopping);
        }
        output("off");
    } catch (const std::exception& error) {
        if (!process::terminated.test(std::memory_order_relaxed)) {
            std::cerr << "Hardware connection failed: " << error.what() << '\n';
            failed = true;
        }
    }
    mqtt.reset();
    if (worker.joinable()) {
        worker.request_stop();
        worker.join();
        failed = failed || status.failed;
    }
    if (storage && !storage->finish()) failed = true;
    return failed ? 1 : 0;
}

void usage() {
    std::cout << "Usage: sidewalk [--model PATH] [--store-detections | --check-image IMAGE]\n"
                 "PATH is the NCNN pair's common stem, .param file, or .bin file.\n";
}
}

int main(int argc, char** argv) {
    std::filesystem::path model;
    std::filesystem::path imagePath;
    bool saveToDatabase = false;
    for (int i = 1; i < argc; ++i) {
        const std::string_view option = argv[i];
        if (option == "--help") {
            usage();
            return 0;
        }
        if (option == "--store-detections") {
            saveToDatabase = true;
            continue;
        }
        if ((option != "--model" && option != "--check-image") || i + 1 == argc) {
            usage();
            return 2;
        }
        (option == "--model" ? model : imagePath) = argv[++i];
    }

    if (saveToDatabase && !imagePath.empty()) {
        usage();
        return 2;
    }
    try {
        if (model.empty()) {
            model = std::filesystem::read_symlink("/proc/self/exe").parent_path() /
                "models/overflowing-bin-yolov8n/model.ncnn";
        }
        if (imagePath.empty()) return run(model, saveToDatabase);
        Detector detector(model);
        const auto image = cv::imread(imagePath.string());
        if (image.empty()) throw std::runtime_error("Cannot read image: " + imagePath.string());
        const auto detections = detector.overflowingBins(image);
        std::cout << detections.size() << ' ' << Detector::className << " detections\n";
        for (const auto& detection : detections) {
            std::cout << Detector::classId << ' ' << Detector::className << ' '
                      << detection.confidence << ' ' << detection.box << '\n';
        }
        return 0;
    } catch (const process::InstanceAlreadyRunning& error) {
        std::cerr << "sidewalk: " << error.what() << '\n';
        return 73;
    } catch (const std::exception& error) {
        std::cerr << "sidewalk: " << error.what() << '\n';
        return 1;
    }
}
