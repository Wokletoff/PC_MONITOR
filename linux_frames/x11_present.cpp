#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <memory>
#include <new>
#include <unistd.h>
#include <xcb/present.h>
#include <xcb/xcb.h>

namespace {
template<class T>
using Reply = std::unique_ptr<T, decltype(&std::free)>;

template<class T>
Reply<T> take(T* reply) { return Reply<T>(reply, std::free); }

constexpr int batch_size = 128;
struct Frame { std::uint64_t time, duration; };
struct Batch {
    std::uint32_t event, pid, count;
    char title[516];
    Frame frames[batch_size];
};

struct Watch {
    xcb_connection_t* connection{};
    xcb_window_t root{}, window{};
    xcb_atom_t active_atom{}, pid_atom{}, name_atom{};
    xcb_present_event_t event{};
    std::uint32_t pid{};
    std::uint8_t opcode{};
    std::uint64_t last_ust{};
    char title[516]{};

    ~Watch() { if (connection) xcb_disconnect(connection); }

    Reply<xcb_get_property_reply_t> property(xcb_window_t target, xcb_atom_t atom,
                                             xcb_atom_t type, std::uint32_t length) {
        const auto cookie = xcb_get_property(connection, false, target, atom, type, 0, length);
        return take(xcb_get_property_reply(connection, cookie, nullptr));
    }

    std::uint32_t number(xcb_window_t target, xcb_atom_t atom, xcb_atom_t type) {
        const auto reply = property(target, atom, type, 1);
        std::uint32_t value = 0;
        if (reply && reply->format == 32 && xcb_get_property_value_length(reply.get()) == sizeof(value))
            std::memcpy(&value, xcb_get_property_value(reply.get()), sizeof(value));
        return value;
    }

    void focus() {
        const auto next = number(root, active_atom, XCB_ATOM_WINDOW);
        if (next == window) return;
        if (event) {
            const auto old = xcb_present_select_input_checked(connection, event, window, XCB_PRESENT_EVENT_MASK_NO_EVENT);
            take(xcb_request_check(connection, old));  // Предыдущее окно могло закрыться.
        }
        window = next;
        event = pid = 0;
        last_ust = 0;
        title[0] = '\0';
        if (!window) return;
        pid = number(window, pid_atom, XCB_ATOM_CARDINAL);
        if (pid == static_cast<std::uint32_t>(getpid())) return;
        auto name = property(window, name_atom, XCB_GET_PROPERTY_TYPE_ANY, 128);
        if (!name || !xcb_get_property_value_length(name.get()))
            name = property(window, XCB_ATOM_WM_NAME, XCB_GET_PROPERTY_TYPE_ANY, 128);
        if (name && name->format == 8) {
            const auto length = std::min<int>(xcb_get_property_value_length(name.get()), sizeof(title) - 1);
            std::memcpy(title, xcb_get_property_value(name.get()), length);
            title[length] = '\0';
        }
        const auto id = xcb_generate_id(connection);
        const auto request = xcb_present_select_input_checked(connection, id, window, XCB_PRESENT_EVENT_MASK_COMPLETE_NOTIFY);
        if (!take(xcb_request_check(connection, request))) event = id;
    }

    void record(const xcb_present_complete_notify_event_t& frame, Batch& batch) {
        if (!event || frame.event != event || frame.window != window
            || frame.kind != XCB_PRESENT_COMPLETE_KIND_PIXMAP || frame.mode == XCB_PRESENT_COMPLETE_MODE_SKIP) return;
        const auto previous = last_ust;
        last_ust = frame.ust;
        if (!previous || frame.ust <= previous || frame.ust - previous > 2'000'000) return;
        timespec now;
        if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return;
        batch.frames[batch.count++] = {std::uint64_t(now.tv_sec) * 1'000'000'000 + now.tv_nsec,
                                      (frame.ust - previous) * 1000};
    }
};
}

#define EXPORT extern "C" __attribute__((visibility("default")))

EXPORT Watch* pcmonitor_x11_open(int* fd) {
    auto watch = std::unique_ptr<Watch>(new (std::nothrow) Watch);
    if (!watch) return nullptr;
    int screen = 0;
    auto* connection = xcb_connect(nullptr, &screen);
    watch->connection = connection;
    if (!connection || xcb_connection_has_error(connection)) return nullptr;
    const auto* extension = xcb_get_extension_data(connection, &xcb_present_id);
    if (!extension || !extension->present) return nullptr;
    watch->opcode = extension->major_opcode;
    auto roots = xcb_setup_roots_iterator(xcb_get_setup(connection));
    while (screen-- > 0 && roots.rem) xcb_screen_next(&roots);
    if (!roots.rem) return nullptr;
    watch->root = roots.data->root;

    const auto active = xcb_intern_atom(connection, false, 18, "_NET_ACTIVE_WINDOW");
    const auto pid = xcb_intern_atom(connection, false, 11, "_NET_WM_PID");
    const auto name = xcb_intern_atom(connection, false, 12, "_NET_WM_NAME");
    const auto reply = [connection](xcb_intern_atom_cookie_t cookie) -> xcb_atom_t {
        const auto atom = take(xcb_intern_atom_reply(connection, cookie, nullptr));
        return atom ? atom->atom : 0;
    };
    watch->active_atom = reply(active);
    watch->pid_atom = reply(pid);
    watch->name_atom = reply(name);
    if (!watch->active_atom || !watch->pid_atom || !watch->name_atom) return nullptr;

    const std::uint32_t mask = XCB_EVENT_MASK_PROPERTY_CHANGE;
    const auto request = xcb_change_window_attributes_checked(connection, watch->root, XCB_CW_EVENT_MASK, &mask);
    if (take(xcb_request_check(connection, request))) return nullptr;
    watch->focus();
    *fd = xcb_get_file_descriptor(connection);
    return *fd >= 0 ? watch.release() : nullptr;
}

EXPORT int pcmonitor_x11_poll(Watch* watch, Batch* batch) {
    batch->count = 0;
    int remaining = batch_size;
    for (; remaining > 0; --remaining) {
        const auto event = take(xcb_poll_for_event(watch->connection));
        if (!event) break;
        if (event->response_type == XCB_PROPERTY_NOTIFY) {
            const auto* property = reinterpret_cast<const xcb_property_notify_event_t*>(event.get());
            if (property->window == watch->root && property->atom == watch->active_atom) {
                const auto previous = watch->event;
                watch->focus();
                if (watch->event != previous) batch->count = 0;
            }
        } else if (event->response_type == XCB_GE_GENERIC) {
            const auto* generic = reinterpret_cast<const xcb_ge_generic_event_t*>(event.get());
            if (generic->extension == watch->opcode && generic->event_type == XCB_PRESENT_COMPLETE_NOTIFY
                && generic->length >= 2)
                watch->record(*reinterpret_cast<const xcb_present_complete_notify_event_t*>(event.get()), *batch);
        }
    }
    batch->event = watch->event;
    batch->pid = watch->pid;
    std::memcpy(batch->title, watch->title, sizeof(batch->title));
    if (xcb_connection_has_error(watch->connection)) return -1;
    return remaining == 0;
}

EXPORT void pcmonitor_x11_close(Watch* watch) { delete watch; }
