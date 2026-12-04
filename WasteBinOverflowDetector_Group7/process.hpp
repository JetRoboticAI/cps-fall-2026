#pragma once

#include <atomic>
#include <cerrno>
#include <csignal>
#include <fcntl.h>
#include <iostream>
#include <stdexcept>
#include <sys/file.h>
#include <sys/stat.h>
#include <system_error>
#include <unistd.h>

namespace process {
inline std::atomic_flag terminated{};

inline void onSignal(int) { terminated.test_and_set(std::memory_order_relaxed); }

struct InstanceAlreadyRunning : std::runtime_error {
    explicit InstanceAlreadyRunning(const char* path)
        : std::runtime_error(std::string("Another instance holds the PID lock ") + path) {}
};

class PidLock {
public:
    explicit PidLock(const char* path) : pidPath(path) {
        fd_ = open(pidPath, O_WRONLY | O_CREAT | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK, 0644);
        if (fd_ < 0) fail("open");
        try {
            struct stat file {};
            if (fstat(fd_, &file) != 0) fail("inspect");
            if (!S_ISREG(file.st_mode) || file.st_nlink != 1)
                throw std::runtime_error("PID lock must be a regular file with one link");
            if (flock(fd_, LOCK_EX | LOCK_NB) != 0) {
                if (errno == EWOULDBLOCK) throw InstanceAlreadyRunning(pidPath);
                fail("lock");
            }
            const auto pid = std::to_string(getpid()) + '\n';
            std::size_t offset = 0;
            while (offset < pid.size()) {
                const auto written = pwrite(fd_, pid.data() + offset, pid.size() - offset, offset);
                if (written < 0 && errno == EINTR) continue;
                if (written < 0) fail("write");
                if (written == 0) throw std::runtime_error("Could not write PID");
                offset += static_cast<std::size_t>(written);
            }
            if (ftruncate(fd_, pid.size()) != 0) fail("size");
        } catch (...) {
            close(fd_);
            throw;
        }
    }

    ~PidLock() {
        if (ftruncate(fd_, 0) != 0)
            std::cerr << "Could not clear " << pidPath << '\n';
        // Keep the same inode for all launchers. Closing the descriptor releases the lock.
        close(fd_);
    }

    PidLock(const PidLock&) = delete;
    PidLock& operator=(const PidLock&) = delete;

private:
    [[noreturn]] void fail(const char* action) {
        throw std::system_error(errno, std::generic_category(), std::string(action) + ' ' + pidPath);
    }

    const char* pidPath;
    int fd_;
};

inline void installSignals() {
    struct sigaction action {};
    action.sa_handler = onSignal;
    sigemptyset(&action.sa_mask);
    for (int signal : {SIGINT, SIGTERM, SIGHUP, SIGQUIT}) {
        if (sigaction(signal, &action, nullptr) != 0)
            throw std::runtime_error("Could not install termination handler");
    }
}

}
