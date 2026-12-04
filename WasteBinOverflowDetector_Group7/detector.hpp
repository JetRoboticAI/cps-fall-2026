#pragma once

#include <filesystem>
#include <net.h>
#include <opencv2/core.hpp>
#include <vector>

struct Detection {
    cv::Rect2d box;
    float confidence;
};

class Detector {
public:
    static constexpr int inputSize = 640;
    static constexpr int classId = 0;
    static constexpr char className[] = "overflowing_bin";

    explicit Detector(std::filesystem::path model);
    std::vector<Detection> overflowingBins(const cv::Mat& image) const;

private:
    ncnn::Net net_;
};
