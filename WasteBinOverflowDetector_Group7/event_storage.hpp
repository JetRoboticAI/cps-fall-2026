#pragma once

#include "detector.hpp"

#include <chrono>
#include <memory>
#include <optional>

struct GpsFix {
    std::optional<std::chrono::system_clock::time_point> measuredAt;
    double latitude;
    double longitude;
    std::optional<double> latitudeError;
    std::optional<double> longitudeError;
};

struct FrameStamp {
    std::chrono::system_clock::time_point receivedAt;
    std::optional<GpsFix> fix;
};

class EventStorage {
public:
    EventStorage();
    ~EventStorage();

    EventStorage(const EventStorage&) = delete;
    EventStorage& operator=(const EventStorage&) = delete;

    FrameStamp stampFrame() const;
    void submit(const FrameStamp& frame, const cv::Mat& image,
                const std::vector<Detection>& detections);
    bool finish();

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
