#pragma once

#include <cstdint>

enum class FrameApi : std::uint64_t { glx = 1, egl = 2, vulkan = 3 };

void record_present(FrameApi api, std::uint64_t drawable) noexcept;
