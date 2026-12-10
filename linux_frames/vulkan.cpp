#include "frame_sender.h"

#include <cstring>
#include <mutex>
#include <unordered_map>
#include <vulkan/vk_layer.h>

namespace {
struct Instance {
    VkInstance handle{};
    PFN_vkGetInstanceProcAddr proc{};
    PFN_GetPhysicalDeviceProcAddr physical_proc{};
};

struct Device {
    PFN_vkGetDeviceProcAddr proc{};
    PFN_vkQueuePresentKHR present{};
};

std::mutex dispatch_mutex;
std::unordered_map<void*, Instance> instances;
std::unordered_map<void*, Device> devices;

template<class Handle>
void* dispatch_key(Handle handle) {
    // Dispatchable handles from the same instance or device share their loader dispatch table.
    return handle ? *reinterpret_cast<void**>(handle) : nullptr;
}

template<class Map, class Handle>
typename Map::mapped_type lookup(const Map& map, Handle handle) {
    std::lock_guard<std::mutex> guard(dispatch_mutex);
    const auto found = map.find(dispatch_key(handle));
    return found == map.end() ? typename Map::mapped_type{} : found->second;
}

template<class Info>
Info* layer_link(const void* start, VkStructureType type) {
    for (auto part = static_cast<const VkBaseInStructure*>(start); part; part = part->pNext) {
        if (part->sType != type) continue;
        auto* info = reinterpret_cast<const Info*>(part);
        if (info->function == VK_LAYER_LINK_INFO) return const_cast<Info*>(info);
    }
    return nullptr;
}

VKAPI_ATTR VkResult VKAPI_CALL create_instance(const VkInstanceCreateInfo* info,
                                               const VkAllocationCallbacks* allocator, VkInstance* instance) {
    auto* chain = layer_link<VkLayerInstanceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO);
    if (!chain || !chain->u.pLayerInfo) return VK_ERROR_INITIALIZATION_FAILED;
    const auto* link = chain->u.pLayerInfo;
    const auto next_proc = link->pfnNextGetInstanceProcAddr;
    const auto physical_proc = link->pfnNextGetPhysicalDeviceProcAddr;
    const auto create = reinterpret_cast<PFN_vkCreateInstance>(next_proc(nullptr, "vkCreateInstance"));
    if (!create) return VK_ERROR_INITIALIZATION_FAILED;
    chain->u.pLayerInfo = link->pNext;
    const VkResult result = create(info, allocator, instance);
    if (result == VK_SUCCESS) {
        std::lock_guard<std::mutex> guard(dispatch_mutex);
        instances.emplace(dispatch_key(*instance), Instance{*instance, next_proc, physical_proc});
    }
    return result;
}

VKAPI_ATTR void VKAPI_CALL destroy_instance(VkInstance instance, const VkAllocationCallbacks* allocator) {
    const Instance data = lookup(instances, instance);
    if (!data.proc) return;
    const auto destroy = reinterpret_cast<PFN_vkDestroyInstance>(data.proc(instance, "vkDestroyInstance"));
    {
        std::lock_guard<std::mutex> guard(dispatch_mutex);
        instances.erase(dispatch_key(instance));
    }
    if (destroy) destroy(instance, allocator);
}

VKAPI_ATTR VkResult VKAPI_CALL create_device(VkPhysicalDevice physical, const VkDeviceCreateInfo* info,
                                             const VkAllocationCallbacks* allocator, VkDevice* device) {
    auto* chain = layer_link<VkLayerDeviceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO);
    if (!chain || !chain->u.pLayerInfo) return VK_ERROR_INITIALIZATION_FAILED;
    const Instance instance = lookup(instances, physical);
    const auto* link = chain->u.pLayerInfo;
    const auto next_proc = link->pfnNextGetDeviceProcAddr;
    const auto create = reinterpret_cast<PFN_vkCreateDevice>(
        link->pfnNextGetInstanceProcAddr(instance.handle, "vkCreateDevice"));
    if (!create) return VK_ERROR_INITIALIZATION_FAILED;
    chain->u.pLayerInfo = link->pNext;
    const VkResult result = create(physical, info, allocator, device);
    if (result == VK_SUCCESS) {
        const auto present = reinterpret_cast<PFN_vkQueuePresentKHR>(next_proc(*device, "vkQueuePresentKHR"));
        std::lock_guard<std::mutex> guard(dispatch_mutex);
        devices.emplace(dispatch_key(*device), Device{next_proc, present});
    }
    return result;
}

VKAPI_ATTR void VKAPI_CALL destroy_device(VkDevice device, const VkAllocationCallbacks* allocator) {
    const Device data = lookup(devices, device);
    if (!data.proc) return;
    const auto destroy = reinterpret_cast<PFN_vkDestroyDevice>(data.proc(device, "vkDestroyDevice"));
    {
        std::lock_guard<std::mutex> guard(dispatch_mutex);
        devices.erase(dispatch_key(device));
    }
    if (destroy) destroy(device, allocator);
}

VKAPI_ATTR VkResult VKAPI_CALL queue_present(VkQueue queue, const VkPresentInfoKHR* info) {
    const Device data = lookup(devices, queue);
    if (!data.present) return VK_ERROR_EXTENSION_NOT_PRESENT;
    const VkResult result = data.present(queue, info);
    if (result == VK_SUCCESS || result == VK_SUBOPTIMAL_KHR) {
        for (std::uint32_t i = 0; i < info->swapchainCount; ++i) {
            if (info->pResults && info->pResults[i] != VK_SUCCESS && info->pResults[i] != VK_SUBOPTIMAL_KHR) continue;
#if VK_USE_64_BIT_PTR_DEFINES
            const auto stream = reinterpret_cast<std::uintptr_t>(info->pSwapchains[i]);
#else
            const auto stream = info->pSwapchains[i];
#endif
            record_present(FrameApi::vulkan, stream);
        }
    }
    return result;
}

VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL device_proc(VkDevice device, const char* name) {
    const Device data = lookup(devices, device);
    if (!name || !data.proc) return nullptr;
    if (std::strcmp(name, "vkGetDeviceProcAddr") == 0) return reinterpret_cast<PFN_vkVoidFunction>(device_proc);
    if (std::strcmp(name, "vkDestroyDevice") == 0) return reinterpret_cast<PFN_vkVoidFunction>(destroy_device);
    if (std::strcmp(name, "vkQueuePresentKHR") == 0)
        return data.present ? reinterpret_cast<PFN_vkVoidFunction>(queue_present) : nullptr;
    return data.proc(device, name);
}

VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL instance_proc(VkInstance instance, const char* name) {
    if (!name) return nullptr;
    if (std::strcmp(name, "vkGetInstanceProcAddr") == 0) return reinterpret_cast<PFN_vkVoidFunction>(instance_proc);
    if (std::strcmp(name, "vkCreateInstance") == 0) return reinterpret_cast<PFN_vkVoidFunction>(create_instance);
    if (!instance) return nullptr;
    if (std::strcmp(name, "vkGetDeviceProcAddr") == 0) return reinterpret_cast<PFN_vkVoidFunction>(device_proc);
    if (std::strcmp(name, "vkDestroyInstance") == 0) return reinterpret_cast<PFN_vkVoidFunction>(destroy_instance);
    if (std::strcmp(name, "vkCreateDevice") == 0) return reinterpret_cast<PFN_vkVoidFunction>(create_device);
    if (std::strcmp(name, "vkDestroyDevice") == 0) return reinterpret_cast<PFN_vkVoidFunction>(destroy_device);
    const Instance data = lookup(instances, instance);
    const auto next = data.proc ? data.proc(instance, name) : nullptr;
    if (next && std::strcmp(name, "vkQueuePresentKHR") == 0) return reinterpret_cast<PFN_vkVoidFunction>(queue_present);
    return next;
}

VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL physical_proc(VkInstance instance, const char* name) {
    const Instance data = lookup(instances, instance);
    return data.physical_proc ? data.physical_proc(instance, name) : nullptr;
}
}

extern "C" __attribute__((visibility("default"))) VKAPI_ATTR VkResult VKAPI_CALL
vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface* version) {
    if (!version || version->loaderLayerInterfaceVersion < 2) return VK_ERROR_INITIALIZATION_FAILED;
    version->loaderLayerInterfaceVersion = 2;
    version->pfnGetInstanceProcAddr = instance_proc;
    version->pfnGetDeviceProcAddr = device_proc;
    version->pfnGetPhysicalDeviceProcAddr = physical_proc;
    return VK_SUCCESS;
}
