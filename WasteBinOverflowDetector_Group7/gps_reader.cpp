#include <cerrno>
#include <chrono>
#include <cmath>
#include <gps.h>
#include <iomanip>
#include <iostream>
#include <string_view>

namespace {
int readFix(gps_data_t& gps) {
    if (gps_stream(&gps, WATCH_ENABLE | WATCH_JSON, nullptr) != 0) {
        std::cerr << "Could not subscribe to gpsd reports\n";
        return 1;
    }

    using namespace std::chrono;
    const auto deadline = steady_clock::now() + seconds{60};
    while (steady_clock::now() < deadline) {
        errno = 0;
        if (!gps_waiting(&gps, 1'000'000)) {
            if (errno == 0 || errno == EINTR) continue;
            std::cerr << "Error waiting for gpsd reports\n";
            return 1;
        }

        gps.set = 0;
        const int received = gps_read(&gps, nullptr, 0);
        if (received < 0) {
            std::cerr << "gpsd disconnected or returned a read error\n";
            return 1;
        }
        const auto& fix = gps.fix;
        if (received > 0 && (gps.set & LATLON_SET) && fix.mode >= MODE_2D &&
            std::isfinite(fix.latitude) && std::isfinite(fix.longitude)) {
            std::cout << std::fixed << std::setprecision(8)
                      << fix.latitude << ',' << fix.longitude << '\n';
            return 0;
        }
    }

    std::cerr << "No valid GPS fix received within 60 seconds\n";
    return 1;
}
}

int main(int argc, char** argv) {
    const bool help = argc == 2 && std::string_view(argv[1]) == "--help";
    if (argc > 3 || help) {
        std::cout << "Usage: gps_reader [host [port]]\n";
        return help ? 0 : 2;
    }
    const char* host = argc > 1 ? argv[1] : "localhost";
    const char* port = argc > 2 ? argv[2] : DEFAULT_GPSD_PORT;

    gps_data_t gps{};
    if (gps_open(host, port, &gps) != 0) {
        const int error = errno;
        std::cerr << "Could not connect to gpsd at " << host << ':' << port
                  << " (" << gps_errstr(error) << ")\n";
        return 1;
    }
    const int result = readFix(gps);
    gps_close(&gps);
    return result;
}
