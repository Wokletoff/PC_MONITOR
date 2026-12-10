#include "frame_sender.h"

#include <cstring>
#include <dlfcn.h>

// Only the opaque pointer types and the documented GLX/EGL calling signatures are needed.
using Proc = void (*)();
using EglSwap = unsigned int (*)(void*, void*);
using EglDamageSwap = unsigned int (*)(void*, void*, const int*, int);
using GlxLookup = Proc (*)(const unsigned char*);
using EglLookup = Proc (*)(const char*);

#define EXPORT extern "C" __attribute__((visibility("default")))

namespace {
thread_local bool in_swap = false;

struct SwapScope {
    bool outer = !in_swap;
    SwapScope() { in_swap = true; }
    ~SwapScope() { if (outer) in_swap = false; }
};

template<class Function>
Function next_symbol(const char* name) {
    return reinterpret_cast<Function>(dlsym(RTLD_NEXT, name));
}

EglDamageSwap next_damage_swap(const char* name) {
    if (const auto direct = next_symbol<EglDamageSwap>(name)) return direct;
    static const auto lookup = next_symbol<EglLookup>("eglGetProcAddress");
    return lookup ? reinterpret_cast<EglDamageSwap>(lookup(name)) : nullptr;
}

unsigned int swap_damage(EglDamageSwap swap, void* display, void* surface, const int* rects, int count) {
    if (!swap) return 0;
    SwapScope scope;
    const unsigned int result = swap(display, surface, rects, count);
    if (result && scope.outer) record_present(FrameApi::egl, reinterpret_cast<std::uintptr_t>(surface));
    return result;
}
}

EXPORT void glXSwapBuffers(void* display, unsigned long drawable) {
    static const auto swap = next_symbol<void (*)(void*, unsigned long)>("glXSwapBuffers");
    if (!swap) return;
    SwapScope scope;
    swap(display, drawable);
    if (scope.outer) record_present(FrameApi::glx, drawable);
}

EXPORT unsigned int eglSwapBuffers(void* display, void* surface) {
    static const auto swap = next_symbol<EglSwap>("eglSwapBuffers");
    if (!swap) return 0;
    SwapScope scope;
    const unsigned int result = swap(display, surface);
    if (result && scope.outer) record_present(FrameApi::egl, reinterpret_cast<std::uintptr_t>(surface));
    return result;
}

EXPORT unsigned int eglSwapBuffersWithDamageKHR(void* display, void* surface, const int* rects, int count) {
    static const auto swap = next_damage_swap("eglSwapBuffersWithDamageKHR");
    return swap_damage(swap, display, surface, rects, count);
}

EXPORT unsigned int eglSwapBuffersWithDamageEXT(void* display, void* surface, const int* rects, int count) {
    static const auto swap = next_damage_swap("eglSwapBuffersWithDamageEXT");
    return swap_damage(swap, display, surface, rects, count);
}

EXPORT Proc glXGetProcAddress(const unsigned char* name) {
    static const auto lookup = next_symbol<GlxLookup>("glXGetProcAddress");
    if (!lookup || !name) return nullptr;
    Proc found = lookup(name);
    if (found && std::strcmp(reinterpret_cast<const char*>(name), "glXSwapBuffers") == 0)
        return reinterpret_cast<Proc>(glXSwapBuffers);
    return found;
}

EXPORT Proc glXGetProcAddressARB(const unsigned char* name) {
    static const auto lookup = next_symbol<GlxLookup>("glXGetProcAddressARB");
    if (!lookup || !name) return nullptr;
    Proc found = lookup(name);
    if (found && std::strcmp(reinterpret_cast<const char*>(name), "glXSwapBuffers") == 0)
        return reinterpret_cast<Proc>(glXSwapBuffers);
    return found;
}

EXPORT Proc eglGetProcAddress(const char* name) {
    static const auto lookup = next_symbol<EglLookup>("eglGetProcAddress");
    if (!lookup || !name) return nullptr;
    Proc found = lookup(name);
    if (!found) return nullptr;
    if (std::strcmp(name, "eglSwapBuffers") == 0) return reinterpret_cast<Proc>(eglSwapBuffers);
    if (std::strcmp(name, "eglSwapBuffersWithDamageKHR") == 0)
        return reinterpret_cast<Proc>(eglSwapBuffersWithDamageKHR);
    if (std::strcmp(name, "eglSwapBuffersWithDamageEXT") == 0)
        return reinterpret_cast<Proc>(eglSwapBuffersWithDamageEXT);
    return found;
}
