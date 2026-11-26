#!/usr/bin/env python3
"""Exercise the real Azahar libretro fence-wait thread with an injected Vulkan failure.

The 0.3.52/57 SIGABRT at game exit came from MasterSemaphoreLibRetro::WaitThread: Vulkan-Hpp threw
vk::SystemError (for example VK_ERROR_DEVICE_LOST) from waitForFences/resetFences on that worker
thread, nothing caught it and std::terminate aborted, while retro_unload_game was waiting in
RendererVulkan::~RendererVulkan -> Scheduler::Finish -> MasterSemaphoreLibRetro::Wait.

The real bodies of MasterSemaphoreLibRetro::WaitThread and ::Wait are extracted from
src/citra_libretro/libretro_vk.cpp of the pinned revision (baseline: after the worker-stop layer,
before azahar-2126.0-vulkan-fence-wait-recovery.patch; candidate: with it) and compiled with the
real Vulkan-Hpp headers, the real CondvarWait polyfill and production Vulkan-Hpp defines. Only the
Vulkan driver entry points (through the dynamic dispatcher) and logging are doubles. Each scenario
runs in its own process on an ARM64 Android device with an alarm, so aborts and hangs are observed.
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REVISION = 'fbd3fb02f71e5f9ed5134037fd59bad96c7d2b8a'
SOURCE = 'src/citra_libretro/libretro_vk.cpp'
SOURCE_BLOB = '76774ecdf4d4a0b450b1d6598dbfeeffb9392842'
PRIOR_PATCH = ROOT / 'nintendo3dscore/patches/azahar-2126.0-worker-stop-wakeup.patch'
PATCH = ROOT / 'nintendo3dscore/patches/azahar-2126.0-vulkan-fence-wait-recovery.patch'
REMOTE = '/data/local/tmp/emuorbit-n3ds-fence-wait'
SCENARIOS = ('success', 'wait_device_lost', 'reset_out_of_device_memory', 'after_failure_no_device_calls')
EXPECTED = {
    'baseline': {'success': 'EXIT0', 'wait_device_lost': 'SIGABRT',
                 'reset_out_of_device_memory': 'SIGABRT', 'after_failure_no_device_calls': 'SIGABRT'},
    'candidate': {'success': 'EXIT0', 'wait_device_lost': 'EXIT0',
                  'reset_out_of_device_memory': 'EXIT0', 'after_failure_no_device_calls': 'EXIT0'},
}

HARNESS = r'''
#include <atomic>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <mutex>
#include <queue>
#include <string>
#include <thread>
#include <unistd.h>
#define VULKAN_HPP_DISPATCH_LOADER_DYNAMIC 1
#define VULKAN_HPP_NO_CONSTRUCTORS
#define VULKAN_HPP_NO_STRUCT_SETTERS
#include <vulkan/vulkan.hpp>
VULKAN_HPP_DEFAULT_DISPATCH_LOADER_DYNAMIC_STORAGE
#define FMT_HEADER_ONLY
#include <fmt/format.h>
#include "common/common_types.h"
#include "common/polyfill_thread.h"

static void EmuLog(const char* level, const std::string& text) {
    std::fprintf(stdout, "LOG_%s %s\n", level, text.c_str());
    std::fflush(stdout);
}
#define LOG_ERROR(cls, ...) EmuLog("ERROR", fmt::format(__VA_ARGS__))
#define LOG_CRITICAL(cls, ...) EmuLog("CRITICAL", fmt::format(__VA_ARGS__))

static std::atomic<int> g_wait_calls{0};
static std::atomic<int> g_reset_calls{0};
static VkResult g_wait_result = VK_SUCCESS;
static VkResult g_reset_result = VK_SUCCESS;
static VKAPI_ATTR VkResult VKAPI_CALL FakeWaitForFences(VkDevice, uint32_t, const VkFence*, VkBool32,
                                                        uint64_t) {
    ++g_wait_calls;
    return g_wait_result;
}
static VKAPI_ATTR VkResult VKAPI_CALL FakeResetFences(VkDevice, uint32_t, const VkFence*) {
    ++g_reset_calls;
    return g_reset_result;
}

namespace Vulkan {
struct Instance {
    vk::Device device;
    vk::Device GetDevice() const { return device; }
};

class MasterSemaphoreLibRetro {
public:
    using Waitable = std::pair<vk::Fence, u64>;
    explicit MasterSemaphoreLibRetro(const Instance& instance_) : instance{instance_} {
        wait_thread = std::jthread([this](std::stop_token token) { WaitThread(token); });
    }
    ~MasterSemaphoreLibRetro() {
        wait_thread.request_stop();
        { std::scoped_lock lock{wait_mutex}; }
        wait_cv.notify_all();
        wait_thread.join();
    }
    void Wait(u64 tick);
    void Enqueue(vk::Fence fence, u64 value) {
        std::scoped_lock lock{wait_mutex};
        wait_queue.emplace(fence, value);
        wait_cv.notify_one();
    }

private:
    void WaitThread(std::stop_token token);

    const Instance& instance;
    std::deque<vk::Fence> free_queue;
    std::queue<Waitable> wait_queue;
    std::mutex free_mutex;
    std::mutex wait_mutex;
    std::condition_variable free_cv;
    std::condition_variable_any wait_cv;
    std::atomic<u64> gpu_tick{0};
    std::jthread wait_thread;
};

@@BODIES@@
} // namespace Vulkan

int main(int argc, char** argv) {
    std::setvbuf(stdout, nullptr, _IONBF, 0);
    if (argc != 2) {
        return 64;
    }
    alarm(10);
    const std::string scenario = argv[1];
    VULKAN_HPP_DEFAULT_DISPATCHER.vkWaitForFences = FakeWaitForFences;
    VULKAN_HPP_DEFAULT_DISPATCHER.vkResetFences = FakeResetFences;
    Vulkan::Instance instance{vk::Device{reinterpret_cast<VkDevice>(uintptr_t{0x1000})}};
    const vk::Fence fence1{reinterpret_cast<VkFence>(uintptr_t{0x2000})};
    const vk::Fence fence2{reinterpret_cast<VkFence>(uintptr_t{0x3000})};
    if (scenario == "wait_device_lost" || scenario == "after_failure_no_device_calls") {
        g_wait_result = VK_ERROR_DEVICE_LOST;
    } else if (scenario == "reset_out_of_device_memory") {
        g_reset_result = VK_ERROR_OUT_OF_DEVICE_MEMORY;
    } else if (scenario != "success") {
        return 64;
    }
    {
        Vulkan::MasterSemaphoreLibRetro semaphore{instance};
        semaphore.Enqueue(fence1, 1);
        semaphore.Wait(1);  // retro_unload_game waits here through Scheduler::Finish
        if (scenario == "after_failure_no_device_calls") {
            semaphore.Enqueue(fence2, 2);
            semaphore.Wait(2);
            if (g_wait_calls.load() != 1) {
                std::printf("FENCE_ERROR device called again after failure: %d\n", g_wait_calls.load());
                return 2;
            }
        }
    }
    std::printf("FENCE_DONE wait_calls=%d reset_calls=%d\n", g_wait_calls.load(), g_reset_calls.load());
    return 0;
}
'''


def run(command, **kwargs):
    return subprocess.run(command, check=True, capture_output=True, text=True, **kwargs)


def extract(source_text, signature):
    start = source_text.index(signature)
    depth, index = 0, source_text.index('{', start)
    while True:
        char = source_text[index]
        depth += char == '{'
        depth -= char == '}'
        index += 1
        if depth == 0:
            return source_text[start:index]


def variant_sources(source_root, work):
    blob = run(['git', '-C', str(source_root), 'rev-parse', f'{REVISION}:{SOURCE}']).stdout.strip()
    if blob != SOURCE_BLOB:
        raise SystemExit(f'pinned {SOURCE} blob changed: {blob}')
    tree = work / 'tree'
    shutil.rmtree(tree, ignore_errors=True)
    (tree / Path(SOURCE).parent).mkdir(parents=True)
    (tree / SOURCE).write_text(run(['git', '-C', str(source_root), 'show', f'{REVISION}:{SOURCE}']).stdout,
                               'utf-8', newline='\n')
    run(['git', 'apply', f'--include={SOURCE}', str(PRIOR_PATCH)], cwd=tree)
    baseline = (tree / SOURCE).read_text('utf-8')
    run(['git', 'apply', str(PATCH)], cwd=tree)
    candidate = (tree / SOURCE).read_text('utf-8')
    if baseline == candidate:
        raise SystemExit('the fence-wait patch did not change the source')
    return {'baseline': baseline, 'candidate': candidate}


def main(args):
    args.output.mkdir(parents=True, exist_ok=True)
    clang = args.ndk / 'toolchains/llvm/prebuilt/windows-x86_64/bin/clang++.exe'
    adb = [str(args.adb), '-s', args.serial]
    run(adb + ['shell', f'rm -rf {REMOTE} && mkdir -p {REMOTE}'])
    for variant, text in variant_sources(args.source_root, args.output).items():
        bodies = '\n\n'.join(extract(text, signature) for signature in (
            'void MasterSemaphoreLibRetro::Wait(u64 tick) {',
            'void MasterSemaphoreLibRetro::WaitThread(std::stop_token token) {'))
        unit = args.output / f'fence_wait_{variant}.cpp'
        unit.write_text(HARNESS.replace('@@BODIES@@', bodies), 'utf-8')
        binary = args.output / f'fence-wait-{variant}'
        run([str(clang), '--target=aarch64-linux-android26', '-std=c++20', '-O2', '-fPIE', '-pie',
             '-static-libstdc++', '-fexceptions', '-Wall', '-Wextra', '-Wl,-z,max-page-size=16384',
             '-isystem', str(args.source_root / 'externals/vulkan-headers/include'),
             '-isystem', str(args.source_root / 'externals/fmt/include'),
             '-isystem', str(args.source_root / 'src'), str(unit), '-o', str(binary)])
        run(adb + ['push', str(binary), f'{REMOTE}/fence-wait-{variant}'])
    run(adb + ['shell', f'chmod 700 {REMOTE}/fence-wait-*'])

    results = {}
    for variant in ('baseline', 'candidate'):
        results[variant] = {}
        for scenario in SCENARIOS:
            text = subprocess.run(adb + ['shell', f'cd {REMOTE} && ./fence-wait-{variant} {scenario}; echo EXIT=$?'],
                                  capture_output=True, text=True, timeout=60).stdout
            code = int(re.search(r'EXIT=(\d+)', text).group(1))
            outcome = {0: 'EXIT0', 134: 'SIGABRT', 142: 'SIGALRM'}.get(code, f'EXIT{code}')
            logged = re.findall(r'LOG_CRITICAL (.+)', text)
            results[variant][scenario] = {'outcome': outcome, 'critical_log': logged[:1]}
            print(variant, scenario, outcome, logged[:1], flush=True)
    (args.output / 'fence-wait-results.json').write_text(json.dumps(results, indent=2), 'utf-8')
    passed = all(results[v][s]['outcome'] == EXPECTED[v][s] for v in EXPECTED for s in SCENARIOS)
    passed = passed and all('VkResult' in (results['candidate'][s]['critical_log'] or [''])[0]
                            for s in SCENARIOS if s != 'success')
    print('FENCE_WAIT_RESULT=' + ('PASS' if passed else 'FAIL'))
    return 0 if passed else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--ndk', type=Path, required=True)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--adb', type=Path, required=True)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--output', type=Path, required=True)
    sys.exit(main(parser.parse_args()))
