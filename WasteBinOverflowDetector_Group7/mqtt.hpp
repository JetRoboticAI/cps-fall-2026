#pragma once

#include <chrono>
#include <exception>
#include <functional>
#include <memory>
#include <mosquitto.h>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>

namespace hardware {
inline constexpr char modeTopic[] = "sidewalk/input/mode";
inline constexpr char buttonTopic[] = "sidewalk/input/button";
inline constexpr char modeRequestTopic[] = "sidewalk/input/request";
inline constexpr char outputTopic[] = "sidewalk/output";
inline constexpr int port = 1883;

class Mqtt {
public:
    using Handler = std::function<void(const mosquitto_message&)>;

    Mqtt(const char* id, const char* willTopic, std::string_view will, bool retain, Handler handler)
        : handler_(std::move(handler)), client_(mosquitto_new(id, true, this), mosquitto_destroy) {
        if (!client_) throw std::runtime_error("Cannot allocate MQTT client");
        check(mosquitto_will_set(client_.get(), willTopic, will.size(), will.data(), 1, retain));
        mosquitto_connect_callback_set(client_.get(), [](mosquitto*, void* self, int result) {
            static_cast<Mqtt*>(self)->connection_ = result;
        });
        mosquitto_message_callback_set(client_.get(), [](mosquitto*, void* self, const mosquitto_message* message) {
            auto& mqtt = *static_cast<Mqtt*>(self);
            if (mqtt.failure_) return;
            try { mqtt.handler_(*message); }
            catch (...) { mqtt.failure_ = std::current_exception(); }
        });
        check(mosquitto_connect(client_.get(), "127.0.0.1", port, 5));
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
        while (connection_ < 0 && std::chrono::steady_clock::now() < deadline) poll(100);
        if (connection_ != 0) throw std::runtime_error("Local MQTT broker did not accept connection");
    }

    void subscribe(const char* topic, int qos) {
        check(mosquitto_subscribe(client_.get(), nullptr, topic, qos));
    }

    void publish(const char* topic, std::string_view data, int qos = 0, bool retained = false) {
        check(mosquitto_publish(client_.get(), nullptr, topic, data.size(), data.data(), qos, retained));
    }

    void poll(int milliseconds) {
        check(mosquitto_loop(client_.get(), milliseconds, 1));
        if (failure_) std::rethrow_exception(failure_);
    }

    static std::string_view payload(const mosquitto_message& message) {
        if (message.payloadlen == 0) return {};
        return {static_cast<const char*>(message.payload), static_cast<std::size_t>(message.payloadlen)};
    }

private:
    static void check(int result) {
        if (result != MOSQ_ERR_SUCCESS)
            throw std::runtime_error(std::string("MQTT: ") + mosquitto_strerror(result));
    }

    struct Library {
        Library() { check(mosquitto_lib_init()); }
        ~Library() { mosquitto_lib_cleanup(); }
    } library_;
    Handler handler_;
    // Closing the socket without MQTT DISCONNECT also triggers the fail-safe last will.
    std::unique_ptr<mosquitto, decltype(&mosquitto_destroy)> client_;
    int connection_ = -1;
    std::exception_ptr failure_;
};
}
