#include "camera.hpp"
#include "control.hpp"
#include "event_storage.hpp"

#include <array>
#include <cerrno>
#include <csignal>
#include <cstdlib>
#include <ctime>
#include <exception>
#include <fcntl.h>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>
#include <poll.h>
#include <spawn.h>
#include <sstream>
#include <stdexcept>
#include <sys/wait.h>
#include <system_error>
#include <thread>
#include <unistd.h>
#include <utility>

extern char** environ;
namespace fs = std::filesystem;

namespace {
constexpr int imageSize = Detector::inputSize;

void check(int error, const char* operation) {
    if (error) throw std::system_error(error, std::generic_category(), operation);
}

std::string timestamp(std::chrono::system_clock::time_point now = std::chrono::system_clock::now()) {
    const auto seconds = std::chrono::floor<std::chrono::seconds>(now);
    const auto value = std::chrono::system_clock::to_time_t(seconds);
    std::tm utc{};
    gmtime_r(&value, &utc);
    std::ostringstream result;
    result << std::put_time(&utc, "%Y%m%dT%H%M%S") << '.'
           << std::setfill('0') << std::setw(6)
           << std::chrono::duration_cast<std::chrono::microseconds>(now - seconds).count() << 'Z';
    return result.str();
}

class Child {
public:
    Child(std::vector<std::string> args, bool capture) {
        int pipes[] = {-1, -1};
        if (capture && pipe2(pipes, O_CLOEXEC) < 0) check(errno, "pipe2");
        posix_spawn_file_actions_t actions;
        posix_spawnattr_t attrs;
        bool actionsReady = false, attrsReady = false;
        try {
            check(posix_spawn_file_actions_init(&actions), "spawn actions");
            actionsReady = true;
            check(posix_spawnattr_init(&attrs), "spawn attributes");
            attrsReady = true;
            check(posix_spawnattr_setflags(&attrs, POSIX_SPAWN_SETPGROUP), "spawn flags");
            check(posix_spawnattr_setpgroup(&attrs, 0), "spawn process group");
            if (capture) {
                check(posix_spawn_file_actions_adddup2(&actions, pipes[1], STDOUT_FILENO),
                      "redirect child output");
            }
            std::vector<char*> argv;
            for (auto& arg : args) argv.push_back(arg.data());
            argv.push_back(nullptr);
            check(posix_spawnp(&pid_, argv[0], &actions, &attrs, argv.data(), environ),
                  args.front().c_str());
        } catch (...) {
            if (actionsReady) posix_spawn_file_actions_destroy(&actions);
            if (attrsReady) posix_spawnattr_destroy(&attrs);
            if (capture) {
                close(pipes[0]);
                close(pipes[1]);
            }
            throw;
        }
        posix_spawn_file_actions_destroy(&actions);
        posix_spawnattr_destroy(&attrs);
        if (capture) {
            close(pipes[1]);
            output_ = pipes[0];
        }
    }

    Child(const Child&) = delete;
    Child& operator=(const Child&) = delete;

    ~Child() {
        if (pid_ > 0) {
            kill(pid_, SIGKILL);
            while (waitpid(pid_, nullptr, 0) < 0 && errno == EINTR) {}
        }
        if (output_ >= 0) close(output_);
    }

    bool exited() {
        if (pid_ <= 0) return true;
        const auto result = waitpid(pid_, &status_, WNOHANG);
        if (result < 0 && errno != EINTR) check(errno, "waitpid");
        if (result > 0) pid_ = -1;
        return pid_ <= 0;
    }

    void requireSuccess(const char* name, bool interruptedStartup = false) const {
        if (WIFEXITED(status_) && WEXITSTATUS(status_) == 0) return;
        if (interruptedStartup && WIFSIGNALED(status_) && WTERMSIG(status_) == SIGINT) return;
        const auto status = WIFEXITED(status_) ? "exit " + std::to_string(WEXITSTATUS(status_))
            : "signal " + std::to_string(WTERMSIG(status_));
        throw std::runtime_error(std::string(name) + " failed (" + status + ")");
    }

    void stop() {
        if (exited()) return;
        if (output_ >= 0) {
            // Drain frames while the producer shuts down so a full pipe cannot stall it.
            const int flags = fcntl(output_, F_GETFL);
            if (flags < 0 || fcntl(output_, F_SETFL, flags | O_NONBLOCK) < 0)
                check(errno, "configure pipe drain");
        }
        if (kill(pid_, SIGINT) < 0 && errno != ESRCH) check(errno, "stop camera");
        const auto deadline = Clock::now() + 8s;
        while (!exited()) {
            if (Clock::now() >= deadline)
                throw std::runtime_error("Camera did not exit after SIGINT");
            if (output_ >= 0) {
                char discard[65536];
                for (int i = 0; i < 128 && read(output_, discard, sizeof discard) > 0; ++i) {}
            }
            std::this_thread::sleep_for(10ms);
        }
    }

    ssize_t readSome(void* dest, std::size_t size, int timeoutMs) const {
        pollfd descriptor{output_, POLLIN, 0};
        const int ready = poll(&descriptor, 1, timeoutMs);
        if (ready == 0 || (ready < 0 && errno == EINTR)) return -1;
        if (ready < 0) check(errno, "poll camera output");
        const auto bytes = read(output_, dest, size);
        if (bytes < 0 && errno != EINTR) check(errno, "read camera output");
        return bytes;
    }

private:
    pid_t pid_ = -1;
    int output_ = -1;
    int status_ = 0;
};

std::string captureText(std::vector<std::string> args) {
    const auto name = args.front();
    Child child(std::move(args), true);
    const auto deadline = Clock::now() + 6s;
    std::string output;
    while (Clock::now() < deadline) {
        char buffer[4096];
        const auto size = child.readSome(buffer, sizeof buffer, 50);
        if (size == 0) {
            while (Clock::now() < deadline && !child.exited()) std::this_thread::sleep_for(10ms);
            if (!child.exited()) break;
            child.requireSuccess(name.c_str());
            return output;
        }
        if (size > 0) output.append(buffer, static_cast<std::size_t>(size));
        if (output.size() > 65536) throw std::runtime_error(name + " output exceeds 64 KiB");
    }
    throw std::runtime_error(name + " timed out");
}

std::vector<std::string> cameraArgs(const char* fps) {
    const auto size = std::to_string(imageSize);
    // Use the full-field binned sensor mode, then let the ISP center-crop for square output.
    return {"rpicam-vid", "--nopreview", "--timeout", "0", "--width", size,
            "--height", size, "--mode", "2304:1296:10:P", "--framerate", fps};
}

struct CapturedFrame {
    FrameStamp stamp;
    std::vector<unsigned char> jpeg;
};

class LatestFrame {
public:
    LatestFrame(Child& camera, EventStorage* storage)
        : reader_([&camera, storage, this](std::stop_token stop) {
            try {
                read(camera, storage, stop);
            } catch (...) {
                {
                    std::lock_guard lock(mutex_);
                    failure_ = std::current_exception();
                }
                ready_.notify_one();
            }
        }) {}

    std::optional<CapturedFrame> take(std::stop_token stop, Clock::time_point deadline) {
        std::unique_lock lock(mutex_);
        const bool available = ready_.wait_until(lock, stop, deadline,
            [&] { return failure_ || latest_.has_value(); });
        if (stop.stop_requested()) return {};
        if (failure_) std::rethrow_exception(failure_);
        if (!available) throw std::runtime_error("Recognition camera frame timed out");
        return std::exchange(latest_, std::nullopt);
    }

private:
    void read(Child& camera, EventStorage* storage, std::stop_token stop) {
        std::array<unsigned char, 65536> buffer;
        std::vector<unsigned char> jpeg;
        unsigned char previous = 0;
        while (!stop.stop_requested()) {
            const auto count = camera.readSome(buffer.data(), buffer.size(), 50);
            if (count == 0) throw std::runtime_error("Recognition camera stream ended");
            for (ssize_t i = 0; i < count; ++i) {
                const auto byte = buffer[i];
                // rpicam-vid writes concatenated baseline JPEGs with no embedded thumbnails.
                if (previous == 0xff && byte == 0xd8) {
                    jpeg.assign({0xff, 0xd8});
                } else if (!jpeg.empty()) {
                    jpeg.push_back(byte);
                    if (previous == 0xff && byte == 0xd9) {
                        const auto stamp = storage ? storage->stampFrame()
                            : FrameStamp{std::chrono::system_clock::now(), std::nullopt};
                        {
                            std::lock_guard lock(mutex_);
                            latest_.emplace(CapturedFrame{stamp, std::move(jpeg)});
                        }
                        jpeg.clear();
                        ready_.notify_one();
                    } else if (jpeg.size() > 2 * 1024 * 1024) {
                        jpeg.clear();
                        std::cerr << "Discarding oversized recognition JPEG\n";
                    }
                }
                previous = byte;
            }
        }
    }

    std::mutex mutex_;
    std::condition_variable_any ready_;
    std::optional<CapturedFrame> latest_;
    std::exception_ptr failure_;
    std::jthread reader_;
};
}

void checkCamera() {
    if (captureText({"rpicam-vid", "--list-cameras"}).find("0 : imx708") == std::string::npos)
        throw std::runtime_error("Expected IMX708 at camera index 0");
    captureText({"ffprobe", "-version"});
}

void recordVideo(std::stop_token stop, const Started& started) {
    const char* home = std::getenv("HOME");
    if (!home || !*home) throw std::runtime_error("HOME is required for the Videos directory");
    const auto directory = fs::path(home) / "Videos";
    fs::create_directories(directory);
    const auto suffix = std::to_string(getpid());
    const auto partial = directory / ("sidewalk-partial-" + timestamp() + "-" + suffix + ".mp4");
    try {
        if (stop.stop_requested()) return;
        auto args = cameraArgs("15");
        args.insert(args.end(), {"--codec", "libav", "--libav-video-codec", "libx264",
            "--libav-video-codec-opts", "preset=ultrafast", "--libav-format", "mp4",
            "--output", partial.string()});
        Child camera(std::move(args), false);
        const auto deadline = Clock::now() + 10s;
        bool running = false;
        while (!stop.stop_requested()) {
            if (camera.exited()) {
                camera.requireSuccess("Recording camera");
                throw std::runtime_error("Recording camera exited unexpectedly");
            }
            if (!running && fs::exists(partial) && fs::file_size(partial) > 1024) {
                running = true;
                started();
            }
            if (!running && Clock::now() >= deadline)
                throw std::runtime_error("Recording produced no video within 10 seconds");
            std::this_thread::sleep_for(20ms);
        }

        const auto stopTime = timestamp();
        camera.stop();
        if (!running && !fs::exists(partial)) {
            camera.requireSuccess("Recording camera", true);
            std::clog << "Recording stopped before producing video\n";
            return;
        }
        camera.requireSuccess("Recording camera");
        const auto stream = captureText({"ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name,width,height,r_frame_rate,nb_frames",
            "-of", "csv=p=0", partial.string()});
        const auto size = std::to_string(imageSize);
        const auto prefix = "h264," + size + "," + size + ",15/1,";
        if (!stream.starts_with(prefix) || std::stoi(stream.substr(prefix.size())) < 1)
            throw std::runtime_error("Finalized MP4 did not contain the expected video stream");
        const auto finalPath = directory / ("sidewalk-stop-" + stopTime + "-" + suffix + ".mp4");
        fs::rename(partial, finalPath);
        std::clog << "Recording saved to " << finalPath << '\n';
    } catch (const std::exception& error) {
        std::error_code ignored;
        if (fs::exists(partial, ignored))
            throw std::runtime_error(std::string(error.what()) + "; partial output: " + partial.string());
        throw;
    }
}

void Recognition::run(std::stop_token stop, const Started& started, std::atomic<bool>& alert) {
    if (stop.stop_requested()) return;
    auto args = cameraArgs("5");
    args.insert(args.end(), {"--codec", "mjpeg", "--quality", "95", "--flush", "--output", "-"});
    Child camera(std::move(args), true);
    AlertInterval interval;
    bool running = false;
    try {
        LatestFrame frames(camera, storage_);
        auto deadline = Clock::now() + 5s;
        while (!stop.stop_requested()) {
            const auto frame = frames.take(stop, deadline);
            if (!frame) break;
            auto image = cv::imdecode(frame->jpeg, cv::IMREAD_COLOR);
            if (image.cols != imageSize || image.rows != imageSize) {
                std::cerr << "Discarding invalid recognition JPEG\n";
                if (Clock::now() >= deadline)
                    throw std::runtime_error("Recognition camera produced no valid image");
                continue;
            }
            const auto detections = detector_.overflowingBins(image);
            if (stop.stop_requested()) break;
            if (storage_) storage_->submit(frame->stamp, image, detections);
            if (!running) {
                running = true;
                started();
            }
            if (interval.accept(!detections.empty(), Clock::now())) {
                alert = true;
                if (!storage_) save(image, detections, timestamp(frame->stamp.receivedAt));
            }
            deadline = Clock::now() + 5s;
        }
    } catch (...) {
        camera.stop();
        throw;
    }
    camera.stop();
    camera.requireSuccess("Recognition camera", !running);
}

void Recognition::save(cv::Mat& image, const std::vector<Detection>& detections,
                       const std::string& frameTime) {
    if (directory_.empty()) {
        const auto directory = fs::current_path() /
            ("detections-" + timestamp() + "-" + std::to_string(getpid()));
        if (!fs::create_directory(directory))
            throw std::runtime_error("Detection output directory already exists: " + directory.string());
        directory_ = directory;
        std::clog << "Saving detections in " << directory_ << '\n';
    }
    const auto basename = std::string(Detector::className) + "-" + std::to_string(slot_);
    const auto picture = directory_ / (basename + ".jpg");
    const auto metadata = directory_ / (basename + ".csv");
    const auto pendingPicture = directory_ / "pending.jpg";
    const auto pendingMetadata = directory_ / "pending.csv";
    std::ofstream csv(pendingMetadata);
    csv.exceptions(std::ios::failbit | std::ios::badbit);
    csv << "timestamp_utc,class_id,class,confidence,x,y,width,height\n";
    for (const auto& detection : detections) {
        const auto& box = detection.box;
        csv << frameTime << ',' << Detector::classId << ',' << Detector::className << ','
            << detection.confidence << ','
            << box.x << ',' << box.y << ',' << box.width << ',' << box.height << '\n';
        cv::rectangle(image, box, cv::Scalar(0, 255, 0), 2);
    }
    csv.close();
    if (!cv::imwrite(pendingPicture.string(), image))
        throw std::runtime_error("Cannot write detection JPEG in " + directory_.string());
    fs::remove(metadata); // An interrupted update leaves no stale CSV for the new image.
    fs::rename(pendingPicture, picture);
    fs::rename(pendingMetadata, metadata);
    slot_ = (slot_ + 1) % 100;
}
