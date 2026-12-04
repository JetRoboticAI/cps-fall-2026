#pragma once

#include "detector.hpp"

#include <atomic>
#include <functional>
#include <stop_token>

using Started = std::function<void()>;
class EventStorage;

void checkCamera();
void recordVideo(std::stop_token stop, const Started& started);

class Recognition {
public:
    Recognition(const Detector& detector, EventStorage* storage)
        : detector_(detector), storage_(storage) {}
    void run(std::stop_token stop, const Started& started, std::atomic<bool>& alert);

private:
    void save(cv::Mat& image, const std::vector<Detection>& detections, const std::string& timestamp);

    const Detector& detector_;
    EventStorage* storage_;
    std::filesystem::path directory_;
    unsigned slot_ = 0;
};
