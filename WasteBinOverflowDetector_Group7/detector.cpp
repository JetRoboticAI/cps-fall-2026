#include "detector.hpp"

#include <algorithm>
#include <cmath>
#include <opencv2/dnn.hpp>
#include <opencv2/imgproc.hpp>
#include <stdexcept>

namespace {
constexpr int candidateCount = 8400;
constexpr int outputRows = 5;
constexpr float confidenceThreshold = 0.25f;
constexpr float nmsThreshold = 0.45f;
}

Detector::Detector(std::filesystem::path model) {
    if (model.extension() == ".param" || model.extension() == ".bin") {
        model.replace_extension();
    }
    const auto param = model.string() + ".param";
    const auto weights = model.string() + ".bin";
    net_.opt.use_vulkan_compute = false;
    net_.opt.num_threads = 2;
    if (net_.load_param(param.c_str()) != 0)
        throw std::runtime_error("Cannot load NCNN parameters: " + param);
    if (net_.load_model(weights.c_str()) != 0)
        throw std::runtime_error("Cannot load NCNN weights: " + weights);

    // Validate the export's input and output contract before using GPIO.
    overflowingBins(cv::Mat::zeros(inputSize, inputSize, CV_8UC3));
}

std::vector<Detection> Detector::overflowingBins(const cv::Mat& image) const {
    const int side = std::min(image.cols, image.rows);
    const cv::Rect crop((image.cols - side) / 2, (image.rows - side) / 2, side, side);
    const auto square = image(crop);
    const double sourcePixelsPerInputPixel = static_cast<double>(side) / inputSize;
    auto input = ncnn::Mat::from_pixels_resize(
        square.data, ncnn::Mat::PIXEL_BGR2RGB, side, side,
        static_cast<int>(square.step), inputSize, inputSize);
    const float normalization[] = {1.f / 255, 1.f / 255, 1.f / 255};
    input.substract_mean_normalize(nullptr, normalization);

    auto extractor = net_.create_extractor();
    ncnn::Mat output;
    if (extractor.input("in0", input) != 0 || extractor.extract("out0", output) != 0)
        throw std::runtime_error("NCNN inference failed for in0/out0");

    if (output.dims != 2 || output.w != candidateCount || output.h != outputRows ||
        output.elemsize != sizeof(float) || output.elempack != 1)
        throw std::runtime_error("Expected a 5 x 8400 float output from the overflowing-bin NCNN model");

    // This export already decodes the boxes and applies sigmoid to the class score.
    const float* x = output.row(0);
    const float* y = output.row(1);
    const float* width = output.row(2);
    const float* height = output.row(3);
    const float* confidence = output.row(4);
    const auto clipToCrop = [&](double value) {
        return std::clamp(value * sourcePixelsPerInputPixel, 0.0, double(side));
    };
    std::vector<cv::Rect2d> boxes;
    std::vector<float> scores;
    for (int i = 0; i < candidateCount; ++i) {
        if (!(confidence[i] > confidenceThreshold && confidence[i] <= 1.f)) continue;
        if (!std::isfinite(x[i]) || !std::isfinite(y[i]) ||
            !std::isfinite(width[i]) || !std::isfinite(height[i])) continue;
        const double left = clipToCrop(x[i] - width[i] / 2.0);
        const double top = clipToCrop(y[i] - height[i] / 2.0);
        const double right = clipToCrop(x[i] + width[i] / 2.0);
        const double bottom = clipToCrop(y[i] + height[i] / 2.0);
        if (!(right > left && bottom > top)) continue;
        boxes.emplace_back(crop.x + left, crop.y + top, right - left, bottom - top);
        scores.push_back(confidence[i]);
    }
    std::vector<int> kept;
    cv::dnn::NMSBoxes(boxes, scores, confidenceThreshold, nmsThreshold, kept);
    std::vector<Detection> detections;
    for (int index : kept) detections.push_back({boxes[index], scores[index]});
    return detections;
}
