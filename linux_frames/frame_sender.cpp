#include "frame_sender.h"

#include <cstddef>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
#include <cerrno>

namespace {
constexpr std::size_t batch_size = 32;
constexpr std::uint64_t batch_time_ns = 100'000'000;
constexpr std::uint64_t retry_time_ns = 1'000'000'000;

struct Sample {
    std::uint64_t timestamp;
    std::uint64_t stream;
    std::uint64_t duration;
};

struct Packet {
    char tag[8] = {'P', 'C', 'M', 'O', 'N', '0', '0', '1'};
    Sample samples[batch_size];
};
static_assert(sizeof(Sample) == 24 && offsetof(Packet, samples) == 8);

class Sender {
public:
    explicit Sender(FrameApi api) noexcept
        : enabled_(api == FrameApi::vulkan ? !vulkan_disabled() : std::getenv("PCMONITOR_CAPTURE") != nullptr),
          check_(std::getenv("PCMONITOR_FRAME_CHECK") != nullptr) {
        address_.sun_family = AF_UNIX;
        const int length = std::snprintf(address_.sun_path + 1, sizeof(address_.sun_path) - 1,
                                         "pcmonitor-frames-v1-%lu", static_cast<unsigned long>(getuid()));
        address_size_ = offsetof(sockaddr_un, sun_path) + 1 + length;
    }

    ~Sender() { disconnect(); }

    void record(FrameApi api, std::uint64_t drawable) noexcept {
        if (!enabled_) return;
        timespec time;
        if (clock_gettime(CLOCK_MONOTONIC, &time) != 0) return;
        const std::uint64_t now = std::uint64_t(time.tv_sec) * 1'000'000'000 + time.tv_nsec;
        if (fd_ < 0 && (now < retry_at_ || !open(now))) return;

        // Distinguish API streams even when their underlying drawable IDs match.
        const std::uint64_t stream = drawable * 0x9e3779b97f4a7c15ULL ^ std::uint64_t(api);
        const std::uint64_t duration = frame_duration(stream, now);
        if (duration == 0 || duration > 2 * retry_time_ns) return;
        packet_.samples[count_++] = {now, stream, duration};
        if (count_ < batch_size && now - packet_.samples[0].timestamp < batch_time_ns) return;

        const std::size_t bytes = offsetof(Packet, samples) + count_ * sizeof(Sample);
        if (send(fd_, &packet_, bytes, MSG_DONTWAIT | MSG_NOSIGNAL) >= 0) {
            if (check_ && !reported_frames_) {
                std::fputs("PCMonitor: кадры переданы в приёмник.\n", stderr);
                reported_frames_ = true;
            }
        } else if (errno != EAGAIN && errno != EWOULDBLOCK && errno != ENOBUFS && errno != EINTR) {
            disconnect();
            retry_at_ = now + retry_time_ns;
        }
        count_ = 0;
    }

private:
    static bool vulkan_disabled() noexcept {
        const char* value = std::getenv("PCMONITOR_DISABLE_VULKAN");
        return value && std::strcmp(value, "1") == 0;
    }

    struct StreamTime { std::uint64_t id{}; std::uint64_t last{}; };

    std::uint64_t frame_duration(std::uint64_t stream, std::uint64_t now) noexcept {
        for (auto& item : streams_) {
            if (item.last && item.id == stream) {
                const auto duration = now - item.last;
                item.last = now;
                return duration;
            }
        }
        streams_[next_stream_] = {stream, now};
        next_stream_ = (next_stream_ + 1) % 8;
        return 0;
    }

    bool open(std::uint64_t now) noexcept {
        fd_ = socket(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
        if (fd_ >= 0 && connect(fd_, reinterpret_cast<sockaddr*>(&address_), address_size_) == 0)
            return true;
        if (check_ && !reported_failure_) {
            std::fprintf(stderr, "PCMonitor: приёмник недоступен (%s). Проверьте FPS в разделе «Диагностика».\n",
                         std::strerror(errno));
            reported_failure_ = true;
        }
        disconnect();
        retry_at_ = now + retry_time_ns;
        return false;
    }

    void disconnect() noexcept {
        if (fd_ >= 0) close(fd_);
        fd_ = -1;
    }

    const bool enabled_;
    const bool check_;
    bool reported_frames_{};
    bool reported_failure_{};
    sockaddr_un address_{};
    socklen_t address_size_{};
    Packet packet_{};
    StreamTime streams_[8]{};
    std::size_t next_stream_{};
    std::size_t count_{};
    int fd_ = -1;
    std::uint64_t retry_at_{};
};
}

void record_present(FrameApi api, std::uint64_t drawable) noexcept {
    // Each shared library contains its own sender. GLX and EGL use the same opt-in.
    thread_local Sender sender(api);
    sender.record(api, drawable);
}
