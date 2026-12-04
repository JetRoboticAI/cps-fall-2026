#include "event_storage.hpp"
#include "control.hpp"

#include <algorithm>
#include <array>
#include <atomic>
#include <cerrno>
#include <cmath>
#include <cstdlib>
#include <cstdint>
#include <ctime>
#include <deque>
#include <gps.h>
#include <iomanip>
#include <iostream>
#include <iterator>
#include <mysql.h>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>
#include <random>
#include <sstream>
#include <stdexcept>
#include <syncstream>
#include <thread>
#include <unistd.h>

namespace {
using WallClock = std::chrono::system_clock;
constexpr float storageConfidence = 0.50f;
constexpr std::size_t queueCapacity = 8;

struct Event {
    FrameStamp frame;
    WallClock::time_point detectedAt;
    cv::Mat image;
    std::vector<Detection> boxes;
};

std::string setting(const char* name, const char* fallback = "") {
    const char* value = std::getenv(name);
    return value && *value ? value : fallback;
}

std::string deviceName() {
    auto name = setting("SIDEWALK_DEVICE_ID");
    if (name.empty()) {
        char host[256]{};
        if (gethostname(host, sizeof(host) - 1) != 0)
            throw std::runtime_error("Could not determine device hostname");
        name = host;
    }
    if (name.empty() || name.size() > 255)
        throw std::runtime_error("Device ID must be 1 to 255 bytes");
    return name;
}

std::string sqlTime(WallClock::time_point point) {
    const auto second = std::chrono::floor<std::chrono::seconds>(point);
    const auto epoch = WallClock::to_time_t(second);
    std::tm utc{};
    if (!gmtime_r(&epoch, &utc)) throw std::runtime_error("Cannot represent event timestamp");
    std::ostringstream value;
    value << std::put_time(&utc, "%Y-%m-%d %H:%M:%S") << '.'
          << std::setw(6) << std::setfill('0')
          << std::chrono::duration_cast<std::chrono::microseconds>(point - second).count();
    return value.str();
}

std::string eventKey() {
    std::random_device random;
    std::ostringstream key;
    key << std::hex << std::setfill('0');
    for (int i = 0; i < 4; ++i) key << std::setw(8) << static_cast<std::uint32_t>(random());
    return key.str();
}

std::optional<double> errorEstimate(double meters) {
    if (std::isfinite(meters) && meters >= 0) return meters;
    return {};
}

void drawBox(cv::Mat& image, const Detection& detection) {
    const cv::Rect2d& box = detection.box;
    cv::rectangle(image, box, {0, 255, 0}, 2);
    const auto label = std::string(Detector::className) + ' ' +
                       cv::format("%.2f", detection.confidence);
    int baseline = 0;
    constexpr double scale = 0.55;
    const auto size = cv::getTextSize(label, cv::FONT_HERSHEY_SIMPLEX, scale, 1, &baseline);
    const int x = std::clamp(static_cast<int>(box.x), 0, std::max(0, image.cols - size.width - 4));
    const int y = std::clamp(static_cast<int>(box.y) - size.height - 4, 0,
                             image.rows - size.height - baseline - 4);
    cv::rectangle(image, {x, y, size.width + 4, size.height + baseline + 4},
                  {0, 0, 0}, cv::FILLED);
    cv::putText(image, label, {x + 2, y + size.height + 2}, cv::FONT_HERSHEY_SIMPLEX,
                scale, {0, 255, 0}, 1, cv::LINE_AA);
}

struct DatabaseError : std::runtime_error {
    DatabaseError(const char* message, unsigned code) : std::runtime_error(message), code(code) {}
    unsigned code;
};

using Connection = std::unique_ptr<MYSQL, decltype(&mysql_close)>;
using Statement = std::unique_ptr<MYSQL_STMT, decltype(&mysql_stmt_close)>;

Connection connectDatabase(const std::string& config) {
    Connection db(mysql_init(nullptr), mysql_close);
    if (!db) throw std::runtime_error("Cannot initialize MariaDB client");
    const unsigned timeout = 2;
    for (auto option : {MYSQL_OPT_CONNECT_TIMEOUT, MYSQL_OPT_READ_TIMEOUT, MYSQL_OPT_WRITE_TIMEOUT}) {
        if (mysql_options(db.get(), option, &timeout))
            throw DatabaseError(mysql_error(db.get()), mysql_errno(db.get()));
    }
    if (!config.empty() &&
        (mysql_options(db.get(), MYSQL_READ_DEFAULT_FILE, config.c_str()) ||
         mysql_options(db.get(), MYSQL_READ_DEFAULT_GROUP, "sidewalk")))
        throw DatabaseError(mysql_error(db.get()), mysql_errno(db.get()));
    if (!mysql_real_connect(db.get(), nullptr, nullptr, nullptr, "sidewalk", 0, nullptr, 0))
        throw DatabaseError(mysql_error(db.get()), mysql_errno(db.get()));
    return db;
}

MYSQL_BIND bytes(enum_field_types type, const void* data, std::size_t size) {
    MYSQL_BIND binding{};
    binding.buffer_type = type;
    binding.buffer = const_cast<void*>(data);
    binding.buffer_length = static_cast<unsigned long>(size);
    return binding;
}

MYSQL_BIND text(const std::string& value) {
    return bytes(MYSQL_TYPE_STRING, value.data(), value.size());
}

MYSQL_BIND nullable(const std::optional<std::string>& value) {
    return value ? text(*value) : bytes(MYSQL_TYPE_NULL, nullptr, 0);
}

MYSQL_BIND nullable(const std::optional<double>& value) {
    return value ? bytes(MYSQL_TYPE_DOUBLE, &*value, sizeof(double))
                 : bytes(MYSQL_TYPE_NULL, nullptr, 0);
}

MYSQL_BIND number(const double& value) {
    return bytes(MYSQL_TYPE_DOUBLE, &value, sizeof(value));
}

MYSQL_BIND integer(const unsigned long long& value) {
    auto binding = bytes(MYSQL_TYPE_LONGLONG, &value, sizeof(value));
    binding.is_unsigned = 1;
    return binding;
}

Statement prepare(MYSQL* db, const char* sql) {
    Statement statement(mysql_stmt_init(db), mysql_stmt_close);
    if (!statement) throw DatabaseError(mysql_error(db), mysql_errno(db));
    if (mysql_stmt_prepare(statement.get(), sql, std::char_traits<char>::length(sql)))
        throw DatabaseError(mysql_stmt_error(statement.get()), mysql_stmt_errno(statement.get()));
    return statement;
}

template <std::size_t Size>
void execute(MYSQL_STMT* statement, std::array<MYSQL_BIND, Size> bindings) {
    if (mysql_stmt_param_count(statement) != Size)
        throw std::logic_error("Incorrect SQL parameter count");
    if (mysql_stmt_bind_param(statement, bindings.data()) || mysql_stmt_execute(statement))
        throw DatabaseError(mysql_stmt_error(statement), mysql_stmt_errno(statement));
}

void persist(MYSQL* db, const Event& event, const std::string& key,
             const std::string& device, const std::vector<unsigned char>& jpeg) {
    const auto frameTime = sqlTime(event.frame.receivedAt);
    const auto detectionTime = sqlTime(event.detectedAt);
    std::optional<std::string> fixTime;
    std::optional<double> latitude, longitude, latitudeError, longitudeError;
    if (const auto& fix = event.frame.fix) {
        if (fix->measuredAt) fixTime = sqlTime(*fix->measuredAt);
        latitude = fix->latitude;
        longitude = fix->longitude;
        latitudeError = fix->latitudeError;
        longitudeError = fix->longitudeError;
    }
    const double best = std::max_element(event.boxes.begin(), event.boxes.end(),
        [](const Detection& a, const Detection& b) { return a.confidence < b.confidence; })->confidence;
    const unsigned long long classId = Detector::classId;
    const std::string className = Detector::className;
    if (mysql_query(db, "START TRANSACTION"))
        throw DatabaseError(mysql_error(db), mysql_errno(db));
    try {
        const auto eventSql = prepare(db,
            "INSERT INTO detection_events (event_key,device_id,frame_at_utc,detected_at_utc,"
            "gps_fix_at_utc,latitude,longitude,latitude_error_m,longitude_error_m,"
            "class_id,class_name,max_confidence) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)");
        try {
            execute(eventSql.get(), std::array{text(key), text(device), text(frameTime), text(detectionTime),
                nullable(fixTime), nullable(latitude), nullable(longitude), nullable(latitudeError),
                nullable(longitudeError), integer(classId), text(className), number(best)});
        } catch (const DatabaseError& error) {
            if (error.code != 1062) throw;
            // An earlier attempt with this event key may already have committed all three tables.
            mysql_rollback(db);
            return;
        }
        const unsigned long long id = mysql_stmt_insert_id(eventSql.get());
        const auto boxSql = prepare(db, "INSERT INTO detection_boxes "
            "(event_id,box_number,x,y,width,height,confidence) VALUES (?,?,?,?,?,?,?)");
        unsigned long long boxNumber = 0;
        for (const auto& box : event.boxes) {
            const double confidence = box.confidence;
            execute(boxSql.get(), std::array{integer(id), integer(boxNumber), number(box.box.x),
                number(box.box.y), number(box.box.width), number(box.box.height), number(confidence)});
            ++boxNumber;
        }
        const auto imageSql = prepare(db, "INSERT INTO detection_images (event_id,jpeg) VALUES (?,?)");
        execute(imageSql.get(), std::array{integer(id), bytes(MYSQL_TYPE_BLOB, jpeg.data(), jpeg.size())});
        if (mysql_commit(db)) throw DatabaseError(mysql_error(db), mysql_errno(db));
    } catch (...) {
        mysql_rollback(db);
        throw;
    }
}
}

struct EventStorage::Impl {
    std::string device = deviceName();
    std::string config = setting("SIDEWALK_DB_CONFIG");
    std::string gpsHost = setting("SIDEWALK_GPSD_HOST", "localhost");
    std::string gpsPort = setting("SIDEWALK_GPSD_PORT", DEFAULT_GPSD_PORT);

    mutable std::mutex fixMutex;
    std::optional<GpsFix> fix;
    Clock::time_point fixReceived{};

    std::mutex queueMutex;
    std::condition_variable ready;
    std::deque<Event> queue;
    Clock::time_point nextEvent = Clock::time_point::min();
    bool closing = false;
    std::atomic<bool> failed{false};

    std::jthread gpsThread;
    std::jthread writer;

    void start() {
        writer = std::jthread([this] { writeEvents(); });
        gpsThread = std::jthread([this](std::stop_token stop) { readGps(stop); });
    }

    bool finish() {
        gpsThread.request_stop();
        {
            std::lock_guard lock(queueMutex);
            closing = true;
        }
        ready.notify_one();
        if (writer.joinable()) writer.join();
        if (gpsThread.joinable()) gpsThread.join();
        return !failed;
    }

    ~Impl() { finish(); }

    void readGps(std::stop_token stop) {
        bool warned = false;
        while (!stop.stop_requested()) {
            gps_data_t gps{};
            if (gps_open(gpsHost.c_str(), gpsPort.c_str(), &gps) == 0) {
                if (gps_stream(&gps, WATCH_ENABLE | WATCH_JSON, nullptr) == 0) {
                    warned = false;
                    while (!stop.stop_requested()) {
                        errno = 0;
                        if (!gps_waiting(&gps, 200000)) {
                            if (errno != 0 && errno != EINTR) break;
                            continue;
                        }
                        gps.set = 0;
                        const auto count = gps_read(&gps, nullptr, 0);
                        if (count < 0) break;
                        if (count > 0) updateFix(gps);
                    }
                }
                gps_close(&gps);
            }
            {
                std::lock_guard lock(fixMutex);
                fix.reset();
            }
            if (!warned && !stop.stop_requested()) {
                std::osyncstream(std::cerr) << "gpsd unavailable; events can be saved without coordinates\n";
                warned = true;
            }
            for (int i = 0; i < 10 && !stop.stop_requested(); ++i)
                std::this_thread::sleep_for(100ms);
        }
    }

    void updateFix(const gps_data_t& gps) {
        if ((gps.set & MODE_SET) && gps.fix.mode < MODE_2D) {
            std::lock_guard lock(fixMutex);
            fix.reset();
            return;
        }
        if (!(gps.set & LATLON_SET) || gps.fix.mode < MODE_2D ||
            !(std::abs(gps.fix.latitude) <= 90.0 && std::abs(gps.fix.longitude) <= 180.0)) return;
        GpsFix update{std::nullopt, gps.fix.latitude, gps.fix.longitude,
                      errorEstimate(gps.fix.epy), errorEstimate(gps.fix.epx)};
        if ((gps.set & TIME_SET) && gps.fix.time.tv_sec > 0) {
            update.measuredAt = WallClock::time_point{
                std::chrono::duration_cast<WallClock::duration>(
                    std::chrono::seconds(gps.fix.time.tv_sec) +
                    std::chrono::nanoseconds(gps.fix.time.tv_nsec))};
        }
        std::lock_guard lock(fixMutex);
        fix = update;
        fixReceived = Clock::now();
    }

    void writeEvents() {
        Connection db(nullptr, mysql_close);
        for (;;) {
            Event event;
            {
                std::unique_lock lock(queueMutex);
                ready.wait(lock, [&] { return closing || !queue.empty(); });
                if (queue.empty()) break;
                event = std::move(queue.front());
                queue.pop_front();
            }
            try {
                for (const auto& box : event.boxes) drawBox(event.image, box);
                std::vector<unsigned char> jpeg;
                if (!cv::imencode(".jpg", event.image, jpeg, {cv::IMWRITE_JPEG_QUALITY, 90}))
                    throw std::runtime_error("JPEG encoding failed");
                const auto key = eventKey();
                for (int attempt = 0;; ++attempt) {
                    try {
                        if (!db) db = connectDatabase(config);
                        persist(db.get(), event, key, device, jpeg);
                        break;
                    } catch (const DatabaseError&) {
                        db.reset();
                        if (attempt == 1) throw;
                        std::this_thread::sleep_for(250ms);
                    }
                }
                std::osyncstream(std::clog) << "Saved detection event " << key
                    << (event.frame.fix ? " with GPS\n" : " without a fresh GPS fix\n");
            } catch (const std::exception& error) {
                failed = true;
                std::osyncstream(std::cerr) << "Detection event could not be stored: " << error.what() << '\n';
            }
        }
    }
};

EventStorage::EventStorage() : impl_(std::make_unique<Impl>()) {
    impl_->start();
}

EventStorage::~EventStorage() = default;

FrameStamp EventStorage::stampFrame() const {
    std::lock_guard lock(impl_->fixMutex);
    const auto now = Clock::now();
    const auto utc = WallClock::now();
    if (impl_->fix && now - impl_->fixReceived <= 3s &&
        (!impl_->fix->measuredAt ||
            (utc >= *impl_->fix->measuredAt && utc - *impl_->fix->measuredAt <= 3s))) {
        return {utc, impl_->fix};
    }
    return {utc, std::nullopt};
}

void EventStorage::submit(const FrameStamp& frame, const cv::Mat& image,
                          const std::vector<Detection>& detections) {
    const auto detectedAt = WallClock::now();
    const auto now = Clock::now();
    std::lock_guard lock(impl_->queueMutex);
    if (now < impl_->nextEvent || impl_->closing) return;
    std::vector<Detection> boxes;
    std::copy_if(detections.begin(), detections.end(), std::back_inserter(boxes),
                 [](const Detection& box) { return box.confidence >= storageConfidence; });
    if (boxes.empty()) return;
    if (impl_->queue.size() == queueCapacity) {
        impl_->failed = true;
        std::osyncstream(std::cerr) << "Detection storage queue full; event dropped\n";
        return;
    }
    impl_->queue.push_back({frame, detectedAt, image.clone(), std::move(boxes)});
    impl_->nextEvent = now + 5s;
    impl_->ready.notify_one();
}

bool EventStorage::finish() { return impl_->finish(); }
