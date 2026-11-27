#!/usr/bin/env python3
"""Run the pinned Azahar fence pool and submit path on Android with a deterministic Vulkan driver."""
import argparse
from pathlib import Path
import runpy
import subprocess
import uuid


LIFETIME_PATCH = 'nintendo3dscore/patches/azahar-2126.0-vulkan-fence-lifetime.patch'
SCENARIOS = ('success', 'reset_oom', 'wait_oom', 'wait_lost', 'submit_lost')
DRIVER = r'''
#include <chrono>
#include <future>
#include <unordered_map>

enum class FenceState { unused, pending, signaled };
static std::unordered_map<VkFence, FenceState> fences;
static std::mutex driver_mutex;
static std::condition_variable driver_cv;
static std::string scenario;
static uintptr_t next_handle = 1;
static unsigned submits, resets, destroyed, waits;
static bool complete_submission = true;
static bool device_lost;

[[noreturn]] static void Fail(const char* message) {
    std::fprintf(stderr, "%s\n", message);
    std::abort();
}

static VKAPI_ATTR VkResult VKAPI_CALL Create(VkDevice, const VkFenceCreateInfo*,
    const VkAllocationCallbacks*, VkFence* fence) {
    std::scoped_lock lock{driver_mutex};
    *fence = reinterpret_cast<VkFence>(next_handle++);
    fences[*fence] = FenceState::unused;
    return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL Destroy(VkDevice, VkFence fence, const VkAllocationCallbacks*) {
    std::scoped_lock lock{driver_mutex};
    if (!device_lost && fences.at(fence) == FenceState::pending) Fail("destroyed in-flight fence");
    fences.erase(fence);
    ++destroyed;
}

static VKAPI_ATTR VkResult VKAPI_CALL End(VkCommandBuffer) { return VK_SUCCESS; }

static VKAPI_ATTR VkResult VKAPI_CALL Submit(VkQueue, uint32_t, const VkSubmitInfo*, VkFence fence) {
    std::scoped_lock lock{driver_mutex};
    if (device_lost) Fail("submitted after device loss");
    ++submits;
    if (scenario == "submit_lost") {
        device_lost = true;
        return VK_ERROR_DEVICE_LOST;
    }
    if (fences.at(fence) != FenceState::unused) Fail("reused fence without successful reset");
    fences[fence] = complete_submission ? FenceState::signaled : FenceState::pending;
    return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL WaitFence(VkDevice, uint32_t, const VkFence* fence,
                                               VkBool32, uint64_t) {
    std::unique_lock lock{driver_mutex};
    ++waits;
    if (scenario == "wait_lost") {
        device_lost = true;
        return VK_ERROR_DEVICE_LOST;
    }
    if (scenario == "wait_oom" && waits == 1) return VK_ERROR_OUT_OF_DEVICE_MEMORY;
    driver_cv.wait(lock, [&] { return complete_submission; });
    fences.at(*fence) = FenceState::signaled;
    return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL Reset(VkDevice, uint32_t, const VkFence* fence) {
    std::scoped_lock lock{driver_mutex};
    if (fences.at(*fence) != FenceState::signaled) Fail("reset in-flight fence");
    if (++resets == 1 && scenario == "reset_oom") return VK_ERROR_OUT_OF_DEVICE_MEMORY;
    fences.at(*fence) = FenceState::unused;
    return VK_SUCCESS;
}

static std::atomic<bool> libretro_device_lost{false};
namespace Vulkan {
struct RetroInterface {
    VkQueue queue = reinterpret_cast<VkQueue>(uintptr_t{0x5000});
    void (*lock_queue)(void*) = nullptr;
    void (*unlock_queue)(void*) = nullptr;
    void* handle = nullptr;
};
static RetroInterface retro_interface;
static const RetroInterface* vulkan_intf = &retro_interface;
constexpr u64 FENCE_RESERVE = 8;
struct Instance {
    vk::Device device;
    vk::Device GetDevice() const { return device; }
};
class MasterSemaphoreLibRetro {
public:
    explicit MasterSemaphoreLibRetro(const Instance&);
    ~MasterSemaphoreLibRetro();
    void Wait(u64 tick);
    void SubmitWork(vk::CommandBuffer, vk::Semaphore, vk::Semaphore, u64);
    u64 Completed() const { return gpu_tick.load(std::memory_order_acquire); }
private:
    void WaitThread(std::stop_token);
    vk::Fence GetFreeFence();
    const Instance& instance;
    std::deque<vk::Fence> free_queue;
    std::queue<std::pair<vk::Fence, u64>> wait_queue;
    std::mutex free_mutex, wait_mutex;
    std::condition_variable free_cv;
    std::condition_variable_any wait_cv;
    std::atomic<u64> gpu_tick{0};
    std::jthread wait_thread;
};
@@BODIES@@
} // namespace Vulkan

int main(int argc, char** argv) {
    if (argc != 2) return 64;
    alarm(10);
    scenario = argv[1];
    VULKAN_HPP_DEFAULT_DISPATCHER.vkCreateFence = Create;
    VULKAN_HPP_DEFAULT_DISPATCHER.vkDestroyFence = Destroy;
    VULKAN_HPP_DEFAULT_DISPATCHER.vkEndCommandBuffer = End;
    VULKAN_HPP_DEFAULT_DISPATCHER.vkQueueSubmit = Submit;
    VULKAN_HPP_DEFAULT_DISPATCHER.vkWaitForFences = WaitFence;
    VULKAN_HPP_DEFAULT_DISPATCHER.vkResetFences = Reset;
    Vulkan::Instance instance{vk::Device{reinterpret_cast<VkDevice>(uintptr_t{0x1000})}};
    const vk::CommandBuffer buffer{reinterpret_cast<VkCommandBuffer>(uintptr_t{0x4000})};
    {
        Vulkan::MasterSemaphoreLibRetro tracker{instance};
        if (scenario == "wait_oom") {
            complete_submission = false;
            tracker.SubmitWork(buffer, {}, {}, 1);
            auto waiter = std::async(std::launch::async, [&] { tracker.Wait(1); });
            if (waiter.wait_for(std::chrono::milliseconds(80)) != std::future_status::timeout ||
                tracker.Completed() != 0) Fail("GPU tick advanced before completion");
            {
                std::scoped_lock lock{driver_mutex};
                complete_submission = true;
            }
            driver_cv.notify_all();
            waiter.get();
            if (tracker.Completed() != 1 || waits < 2) Fail("wait was not retried");
        } else if (scenario.ends_with("_lost")) {
            tracker.SubmitWork(buffer, {}, {}, 1);
            tracker.Wait(1);
            tracker.SubmitWork(buffer, {}, {}, 2);
            if (!Vulkan::LibRetroDeviceLost() || tracker.Completed() != 0 || submits != 1 ||
                resets != 0) Fail("loss advanced a tick, reset a fence or submitted again");
        } else {
            for (u64 tick = 1; tick <= 12; ++tick) {
                tracker.SubmitWork(buffer, {}, {}, tick);
                tracker.Wait(tick);
            }
            if (tracker.Completed() != 12 || waits != 12) Fail("tracker stopped waiting");
            if (scenario == "reset_oom" && destroyed != 1) Fail("failed reset was not retired");
        }
    }
    if (!fences.empty()) Fail("fence leaked");
    std::printf("FENCE_LIFETIME %s PASS\n", scenario.c_str());
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('ndk', 'source-root', 'adb', 'output'):
        parser.add_argument(f'--{flag}', required=True, type=Path)
    parser.add_argument('--serial', required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    previous = runpy.run_path(str(Path(__file__).with_name('test-nintendo3ds-fence-wait-recovery.py')))
    previous['variant_sources'](args.source_root, args.output)
    source_path = previous['SOURCE']
    tree = args.output / 'tree'
    patch = previous['ROOT'] / LIFETIME_PATCH
    subprocess.run(['git', 'apply', f'--include={source_path}', str(patch)], cwd=tree, check=True)
    patched = (tree / source_path).read_text(encoding='utf-8')
    signatures = (
        'bool LibRetroDeviceLost() noexcept', 'MasterSemaphoreLibRetro::~MasterSemaphoreLibRetro()',
        'void MasterSemaphoreLibRetro::Wait(u64 tick)', 'void MasterSemaphoreLibRetro::SubmitWork(',
        'void MasterSemaphoreLibRetro::WaitThread(', 'vk::Fence MasterSemaphoreLibRetro::GetFreeFence(',
    )
    extract = previous['extract']
    constructor = 'MasterSemaphoreLibRetro::MasterSemaphoreLibRetro(const Instance& instance_) : instance{instance_}'
    body = constructor + ' ' + extract(patched.split(constructor, 1)[1], '{')
    bodies = '\n'.join([body, *(extract(patched, signature) for signature in signatures)])
    includes = previous['HARNESS'].split('static std::atomic<int> g_wait_calls', 1)[0]
    unit = args.output / 'fence-lifetime.cpp'
    binary = args.output / 'fence-lifetime'
    unit.write_text(includes + DRIVER.replace('@@BODIES@@', bodies), encoding='utf-8')
    clang = args.ndk / 'toolchains/llvm/prebuilt/windows-x86_64/bin/clang++.exe'
    subprocess.run([str(clang), '--target=aarch64-linux-android26', '-std=c++20', '-O2',
                    '-static-libstdc++', '-Wl,-z,max-page-size=16384',
                    '-isystem', str(args.source_root / 'externals/vulkan-headers/include'),
                    '-isystem', str(args.source_root / 'externals/fmt/include'),
                    '-isystem', str(args.source_root / 'src'), str(unit), '-o', str(binary)], check=True)
    adb = [str(args.adb), '-s', args.serial]
    remote = f'/data/local/tmp/emuorbit-fence-lifetime-{uuid.uuid4().hex}'
    subprocess.run([*adb, 'push', str(binary), remote], check=True)
    try:
        subprocess.run([*adb, 'shell', 'chmod', '700', remote], check=True)
        for scenario in SCENARIOS:
            subprocess.run([*adb, 'shell', remote, scenario], check=True, timeout=30)
    finally:
        subprocess.run([*adb, 'shell', 'rm', '-f', remote], check=True)


if __name__ == '__main__':
    main()
