#!/usr/bin/env python3
"""Exercise the real Azahar pipeline-build code with an injected Vulkan failure, without games or network.

The actual translation unit src/video_core/renderer_vulkan/vk_graphics_pipeline.cpp of the pinned
revision is compiled, before and after the distributable patch, with its real Vulkan-Hpp headers and
production defines. Only the Vulkan driver entry points (through the dynamic dispatcher), the render
pass cache and logging are replaced by bounded doubles. The real bodies of PipelineCache::BindPipeline,
RasterizerVulkan::AccelerateDrawBatchInternal and the non-accelerated draw tail are extracted from the
same patched sources and run against the real GraphicsPipeline. Each scenario runs in its own forked
process on an ARM64 Android device with an alarm, so aborts and deadlocks are observed, not assumed.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import uuid

ROOT = Path(__file__).resolve().parents[1]
REVISION = 'fbd3fb02f71e5f9ed5134037fd59bad96c7d2b8a'
RENDERER = 'src/video_core/renderer_vulkan/'
BLOBS = {
    RENDERER + 'vk_graphics_pipeline.cpp': '7c078802d5247e185d2e013d2d3920a607ae817e',
    RENDERER + 'vk_graphics_pipeline.h': '5f817094e1ef0ede9763c67b78042e671f746243',
    RENDERER + 'vk_pipeline_cache.cpp': 'e61359acf920f41ede888d8972aa4fbcc7cf9fe4',
    RENDERER + 'vk_pipeline_cache.h': '8222391b62105115e3d52fc0aee062f7142628f0',
    RENDERER + 'vk_rasterizer.cpp': '63c9f43e87b368bebcd8fbd4ea17042721627eca',
}
PRIOR_PATCH = ROOT / 'nintendo3dscore/patches/azahar-2126.0-vulkan-zero-title-recovery.candidate.patch'
PATCH = ROOT / 'nintendo3dscore/patches/azahar-2126.0-vulkan-pipeline-unavailable.patch'
OVERLAY_FILES = (RENDERER + 'vk_graphics_pipeline.cpp', RENDERER + 'vk_graphics_pipeline.h')
DEFINES = ['ANDROID', 'NDEBUG', 'MICROPROFILE_ENABLED=0', 'HAVE_LIBRETRO', 'HAVE_LIBRETRO_VFS',
           'ENABLE_VULKAN', 'ENABLE_OPENGL', 'ENABLE_SOFTWARE_RENDERER', 'ENABLE_BUILTIN_KEYBLOB',
           'BOOST_ALL_NO_LIB', 'BOOST_ASIO_DISABLE_CONCEPTS', 'BOOST_DATE_TIME_NO_LIB',
           'BOOST_ERROR_CODE_HEADER_ONLY', 'BOOST_NO_CXX98_FUNCTION_BASE', 'BOOST_REGEX_NO_LIB',
           'BOOST_SYSTEM_NO_LIB']
INCLUDES = ['src', 'externals/vulkan-headers/include', 'externals/vma/include', 'externals/fmt/include',
            'externals/microprofile', 'externals/boost', 'externals/xxHash',
            'externals/dynarmic/externals/robin-map/include', 'externals/json', 'externals/nihstro/include',
            'externals/libretro-common/libretro-common/include']
EXPECTED = {
    'baseline': {
        'sync_success': 'EXIT0', 'async_success': 'EXIT0', 'compile_required_then_async_success': 'EXIT0',
        'async_failure_out_of_device_memory': 'SIGABRT', 'sync_failure_out_of_host_memory': 'SIGABRT',
        'async_failure_unknown': 'SIGABRT', 'renderpass_failure': 'SIGABRT',
        'non_vulkan_exception_not_swallowed': 'SIGABRT', 'bind_success_draws': 'EXIT0',
        'bind_async_failure_after_record': 'SIGABRT',
    },
    'candidate': {
        'sync_success': 'EXIT0', 'async_success': 'EXIT0', 'compile_required_then_async_success': 'EXIT0',
        'async_failure_out_of_device_memory': 'EXIT0', 'sync_failure_out_of_host_memory': 'EXIT0',
        'async_failure_unknown': 'EXIT0', 'renderpass_failure': 'EXIT0',
        'non_vulkan_exception_not_swallowed': 'SIGABRT', 'bind_success_draws': 'EXIT0',
        'bind_async_failure_after_record': 'EXIT0',
    },
}


def execute(args, cwd, log, timeout=300):
    result = subprocess.run([str(v) for v in args], cwd=cwd, capture_output=True, timeout=timeout)
    log.write_bytes(result.stdout + result.stderr)
    if result.returncode:
        raise RuntimeError('Pipeline contract step failed; inspect ' + str(log))
    return result.stdout


def skip_literal(text, index):
    """Return the index after a string/char literal or comment starting at index, else index."""
    if text.startswith('//', index):
        return text.index('\n', index)
    if text.startswith('/*', index):
        return text.index('*/', index) + 2
    if text[index] in '"\'':
        quote, cursor = text[index], index + 1
        while text[cursor] != quote:
            cursor += 2 if text[cursor] == '\\' else 1
        return cursor + 1
    return index


def match_brace(text, opening):
    depth, index = 1, opening + 1
    while depth:
        after = skip_literal(text, index)
        if after != index:
            index = after
            continue
        depth += (text[index] == '{') - (text[index] == '}')
        index += 1
    return index - 1


def function(text, signature):
    """Extract an actual upstream function, including function-try-block handlers."""
    start = text.index(signature)
    if text.find(signature, start + 1) != -1:
        raise ValueError('Ambiguous upstream signature: ' + signature)
    end = match_brace(text, text.index('{', start))
    while (handler := re.match(r'\s*catch\s*\(', text[end + 1:])):
        end = match_brace(text, text.index('{', end + 1 + handler.end()))
    return text[start:end + 1]


def block(text, begin, finish):
    start = text.index(begin)
    end = text.index(finish, start) + len(finish)
    if text.find(begin, start + 1) != -1:
        raise ValueError('Ambiguous upstream block: ' + begin)
    return text[start:end]


FIXTURE = r'''
#include <atomic>
#include <condition_variable>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <tuple>
#include <vector>
#include <sys/wait.h>
#include <unistd.h>
#include "common/logging/backend.h"
#include "common/logging/log.h"
#include "common/microprofile.h"
#include "common/thread.h"
#include "common/vector_math.h"
#include "video_core/renderer_vulkan/pica_to_vk.h"
#include "video_core/renderer_vulkan/vk_graphics_pipeline.h"
#include "video_core/renderer_vulkan/vk_instance.h"
#include "video_core/renderer_vulkan/vk_render_manager.h"
#include "video_core/renderer_vulkan/vk_shader_util.h"

VULKAN_HPP_DEFAULT_DISPATCH_LOADER_DYNAMIC_STORAGE

#define CHECK(value) do { if (!(value)) { std::printf("CHECK_FAILED %s:%d %s\n", __FILE__, __LINE__, #value); std::fflush(stdout); return 1; } } while (false)

namespace fake {
std::atomic<int> creates{0}, destroys{0}, binds{0}, null_binds{0}, draws{0}, vertex_binds{0}, descriptor_binds{0}, dynamic_calls{0};
VkResult sync_result = VK_SUCCESS;
VkResult async_result = VK_SUCCESS;
int renderpass_mode = 0;
std::atomic<bool> gated{false};
std::mutex gate_mutex;
std::condition_variable gate_cv;
bool gate_open = false;
std::atomic<uintptr_t> next_handle{0x1000};
std::mutex log_mutex;
std::vector<std::string> logs;
void OpenGate() { { std::scoped_lock lock{gate_mutex}; gate_open = true; } gate_cv.notify_all(); }
bool LogContains(const std::string& text) {
    std::scoped_lock lock{log_mutex};
    for (const auto& line : logs) if (line.find(text) != std::string::npos) return true;
    return false;
}
} // namespace fake

namespace Common::Log {
void FmtLogMessageImpl(Class, Level level, const char*, unsigned int, const char*, fmt::string_view format,
                       const fmt::format_args& args) {
    const std::string message = fmt::vformat(format, args);
    std::scoped_lock lock{fake::log_mutex};
    fake::logs.push_back(message);
    std::printf("CORE_LOG level=%d %s\n", static_cast<int>(level), message.c_str());
    std::fflush(stdout);
}
void Stop() {}
} // namespace Common::Log
namespace Common { void SetCurrentThreadName(const char*) {} }

static VKAPI_ATTR VkResult VKAPI_CALL CreateGraphicsPipelines(VkDevice device, VkPipelineCache, uint32_t count,
        const VkGraphicsPipelineCreateInfo* info, const VkAllocationCallbacks*, VkPipeline* out) {
    if (!device || count != 1 || !info || !info->renderPass || info->stageCount != 2) std::abort();
    const bool fail_on_compile = (info->flags & VK_PIPELINE_CREATE_FAIL_ON_PIPELINE_COMPILE_REQUIRED_BIT_EXT) != 0;
    if (!fail_on_compile && fake::gated) {
        std::unique_lock lock{fake::gate_mutex};
        fake::gate_cv.wait(lock, [] { return fake::gate_open; });
    }
    fake::creates++;
    const VkResult result = fail_on_compile ? fake::sync_result : fake::async_result;
    *out = result == VK_SUCCESS ? reinterpret_cast<VkPipeline>(fake::next_handle++) : VK_NULL_HANDLE;
    return result;
}
static VKAPI_ATTR void VKAPI_CALL DestroyPipeline(VkDevice, VkPipeline pipeline, const VkAllocationCallbacks*) {
    if (!pipeline) std::abort();
    fake::destroys++;
}
static VKAPI_ATTR void VKAPI_CALL DestroyShaderModule(VkDevice, VkShaderModule, const VkAllocationCallbacks*) {}
static VKAPI_ATTR void VKAPI_CALL BindPipeline(VkCommandBuffer, VkPipelineBindPoint, VkPipeline pipeline) {
    fake::binds++;
    if (!pipeline) fake::null_binds++;
}
static VKAPI_ATTR void VKAPI_CALL Draw(VkCommandBuffer, uint32_t, uint32_t, uint32_t, uint32_t) { fake::draws++; }
static VKAPI_ATTR void VKAPI_CALL DrawIndexed(VkCommandBuffer, uint32_t, uint32_t, uint32_t, int32_t, uint32_t) { fake::draws++; }
static VKAPI_ATTR void VKAPI_CALL BindVertexBuffers(VkCommandBuffer, uint32_t, uint32_t, const VkBuffer*, const VkDeviceSize*) { fake::vertex_binds++; }
static VKAPI_ATTR void VKAPI_CALL BindDescriptorSets(VkCommandBuffer, VkPipelineBindPoint, VkPipelineLayout, uint32_t, uint32_t,
        const VkDescriptorSet*, uint32_t, const uint32_t*) { fake::descriptor_binds++; }
static VKAPI_ATTR void VKAPI_CALL SetViewport(VkCommandBuffer, uint32_t, uint32_t, const VkViewport*) { fake::dynamic_calls++; }
static VKAPI_ATTR void VKAPI_CALL SetScissor(VkCommandBuffer, uint32_t, uint32_t, const VkRect2D*) { fake::dynamic_calls++; }
static VKAPI_ATTR void VKAPI_CALL SetStencilValue(VkCommandBuffer, VkStencilFaceFlags, uint32_t) { fake::dynamic_calls++; }
static VKAPI_ATTR void VKAPI_CALL SetBlendConstants(VkCommandBuffer, const float[4]) { fake::dynamic_calls++; }
static VKAPI_ATTR void VKAPI_CALL SetCullMode(VkCommandBuffer, VkCullModeFlags) { fake::dynamic_calls++; }
static VKAPI_ATTR void VKAPI_CALL SetFrontFace(VkCommandBuffer, VkFrontFace) { fake::dynamic_calls++; }
static VKAPI_ATTR void VKAPI_CALL SetCompareOp(VkCommandBuffer, VkCompareOp) { fake::dynamic_calls++; }
static VKAPI_ATTR void VKAPI_CALL SetEnable(VkCommandBuffer, VkBool32) { fake::dynamic_calls++; }
static VKAPI_ATTR void VKAPI_CALL SetTopology(VkCommandBuffer, VkPrimitiveTopology) { fake::dynamic_calls++; }
static VKAPI_ATTR void VKAPI_CALL SetStencilOp(VkCommandBuffer, VkStencilFaceFlags, VkStencilOp, VkStencilOp, VkStencilOp,
        VkCompareOp) { fake::dynamic_calls++; }

static void InstallDriver() {
    auto& d = VULKAN_HPP_DEFAULT_DISPATCHER;
    d.vkCreateGraphicsPipelines = CreateGraphicsPipelines;
    d.vkDestroyPipeline = DestroyPipeline;
    d.vkDestroyShaderModule = DestroyShaderModule;
    d.vkCmdBindPipeline = BindPipeline;
    d.vkCmdDraw = Draw;
    d.vkCmdDrawIndexed = DrawIndexed;
    d.vkCmdBindVertexBuffers = BindVertexBuffers;
    d.vkCmdBindDescriptorSets = BindDescriptorSets;
    d.vkCmdSetViewport = SetViewport;
    d.vkCmdSetScissor = SetScissor;
    d.vkCmdSetStencilCompareMask = SetStencilValue;
    d.vkCmdSetStencilWriteMask = SetStencilValue;
    d.vkCmdSetStencilReference = SetStencilValue;
    d.vkCmdSetBlendConstants = SetBlendConstants;
    d.vkCmdSetCullModeEXT = SetCullMode;
    d.vkCmdSetFrontFaceEXT = SetFrontFace;
    d.vkCmdSetDepthCompareOpEXT = SetCompareOp;
    d.vkCmdSetDepthTestEnableEXT = SetEnable;
    d.vkCmdSetDepthWriteEnableEXT = SetEnable;
    d.vkCmdSetPrimitiveTopologyEXT = SetTopology;
    d.vkCmdSetStencilTestEnableEXT = SetEnable;
    d.vkCmdSetStencilOpEXT = SetStencilOp;
}

namespace Vulkan {
// Link seams for the classes the real translation unit uses but this contract does not construct.
Instance::~Instance() = default;
const FormatTraits& Instance::GetTraits(Pica::PipelineRegs::VertexAttributeFormat, u32) const {
    static const FormatTraits traits{.native = vk::Format::eR32G32B32A32Sfloat};
    return traits;
}
RenderManager::RenderManager(const Instance& instance_, Scheduler& scheduler_)
    : instance{instance_}, scheduler{scheduler_} {}
RenderManager::~RenderManager() = default;
vk::RenderPass RenderManager::GetRenderpass(VideoCore::PixelFormat, VideoCore::PixelFormat, bool) {
    if (fake::renderpass_mode == 1) throw vk::OutOfDeviceMemoryError("injected vkCreateRenderPass failure");
    if (fake::renderpass_mode == 2) throw std::runtime_error("injected non-Vulkan failure");
    return vk::RenderPass{reinterpret_cast<VkRenderPass>(uintptr_t{0x52})};
}
vk::ShaderModule Compile(std::string_view, vk::ShaderStageFlagBits, vk::Device, std::string_view) {
    std::abort();
}

class FakeInstance final : public Instance {
public:
    explicit FakeInstance(bool cache_control) : Instance(NoInit{}) {
        pipeline_creation_cache_control = cache_control;
        extended_dynamic_state = true;
        min_vertex_stride_alignment = 4;
    }
    vk::Device GetDevice() const override {
        return vk::Device{reinterpret_cast<VkDevice>(uintptr_t{0xD0})};
    }
};

enum class StateFlags : u32 { Pipeline = 1u << 0, DescriptorSets = 1u << 1 };
constexpr StateFlags operator|(StateFlags a, StateFlags b) {
    return static_cast<StateFlags>(static_cast<u32>(a) | static_cast<u32>(b));
}
// Records in submission order and executes on one separate thread, like the VulkanWorker.
struct FakeScheduler {
    std::vector<std::function<void(vk::CommandBuffer)>> commands;
    u32 dirty = ~0u;
    template <typename T>
    void Record(T&& command) { commands.emplace_back(std::forward<T>(command)); }
    bool IsStateDirty(StateFlags flags) const { return (dirty & static_cast<u32>(flags)) != 0; }
    void MarkStateNonDirty(StateFlags flags) { dirty &= ~static_cast<u32>(flags); }
    void Execute() {
        std::thread worker([this] {
            const vk::CommandBuffer cmdbuf{reinterpret_cast<VkCommandBuffer>(uintptr_t{0xCB})};
            for (auto& command : commands) command(cmdbuf);
        });
        worker.join();
        commands.clear();
    }
};
struct FakeDiskCache {
    GraphicsPipeline* next{};
    GraphicsPipeline* GetPipeline(const PipelineInfo&) { return next; }
};
constexpr std::size_t NumRasterizerSets = 3;
constexpr std::size_t NumDynamicOffsets = 2;
MICROPROFILE_DEFINE(Vulkan_Bind, "Vulkan", "Pipeline Bind", MP_RGB(192, 32, 32));

class PipelineCache {
public:
    PipelineCache(const Instance& instance_, FakeScheduler& scheduler_) : instance{instance_}, scheduler{scheduler_} {}
    bool BindPipeline(PipelineInfo& info, bool wait_built = false);
CANDIDATE_ACCESSOR
    const Instance& instance;
    FakeScheduler& scheduler;
    vk::UniquePipelineLayout pipeline_layout;
    PipelineInfo current_info{};
    GraphicsPipeline* current_pipeline{};
    bool bound_pipeline_unavailable{};
    std::array<vk::DescriptorSet, NumRasterizerSets> bound_descriptor_sets{};
    std::array<u32, NumDynamicOffsets> offsets{};
    std::array<u64, MAX_SHADER_STAGES> shader_hashes{};
    FakeDiskCache* curr_disk_cache{};
};

EXTRACTED_BIND_PIPELINE

EXTRACTED_DRAW_PARAMS

struct HardwareVertex { std::array<float, 20> data{}; };
struct FakeStreamBuffer {
    std::vector<u8> bytes = std::vector<u8>(1u << 16);
    int maps = 0, commits = 0;
    std::tuple<u8*, u64, bool> Map(u64, u64) { maps++; return {bytes.data(), 0, false}; }
    void Commit(u64) { commits++; }
    vk::Buffer Handle() const { return vk::Buffer{reinterpret_cast<VkBuffer>(uintptr_t{0xBF})}; }
};
class RasterizerVulkan {
public:
    RasterizerVulkan(PipelineCache& cache, FakeScheduler& scheduler_) : pipeline_cache{cache}, scheduler{scheduler_} {}
    bool AccelerateDrawBatchInternal(bool is_indexed);
    bool DrawTail(bool accelerate, bool is_indexed);
    void SetupIndexArray() {}
    PipelineCache& pipeline_cache;
    FakeScheduler& scheduler;
    PipelineInfo pipeline_info{};
    struct { struct { u32 num_vertices = 3; } pipeline; } regs;
    struct { u32 vs_input_index_min = 0; } vertex_info;
    std::array<u32, 16> binding_offsets{};
    std::array<vk::Buffer, 16> vertex_buffers{};
    FakeStreamBuffer stream_buffer;
    std::vector<HardwareVertex> vertex_batch;
    bool async_shaders = true;
};

EXTRACTED_ACCELERATE

bool RasterizerVulkan::DrawTail(bool accelerate, bool is_indexed) {
EXTRACTED_DRAW_TAIL
}

alignas(64) static unsigned char scheduler_storage[64];

struct Env {
    FakeInstance instance;
    RenderManager renderpass_cache;
    Common::ThreadWorker worker{1, "Pipeline workers"};
    Shader vertex{instance};
    Shader fragment{instance};
    explicit Env(bool cache_control)
        : instance{cache_control}, renderpass_cache{instance, *reinterpret_cast<Scheduler*>(scheduler_storage)} {
        vertex.module = vk::ShaderModule{reinterpret_cast<VkShaderModule>(uintptr_t{0x51})};
        fragment.module = vk::ShaderModule{reinterpret_cast<VkShaderModule>(uintptr_t{0x52})};
        vertex.MarkDone();
        fragment.MarkDone();
    }
    std::unique_ptr<GraphicsPipeline> Make() {
        PipelineInfo info{};
        info.state.attachments.color = VideoCore::PixelFormat::RGBA8;
        info.state.attachments.depth = VideoCore::PixelFormat::D24S8;
        return std::make_unique<GraphicsPipeline>(instance, renderpass_cache, info, vk::PipelineCache{},
            vk::PipelineLayout{reinterpret_cast<VkPipelineLayout>(uintptr_t{0x1A})},
            std::array<Shader*, 3>{&vertex, &fragment, nullptr}, &worker);
    }
};
} // namespace Vulkan

using namespace Vulkan;

static int SyncSuccess() {
    Env env{true};
    auto pipeline = env.Make();
    CHECK(pipeline->TryBuild(false));
    CHECK(pipeline->IsDone() && pipeline->Handle() && fake::creates == 1);
    return 0;
}
static int AsyncSuccess() {
    Env env{false};
    auto pipeline = env.Make();
    CHECK(pipeline->TryBuild(true));
    pipeline->WaitDone();
    env.worker.WaitForRequests();
    CHECK(pipeline->Handle() && fake::creates == 1);
    return 0;
}
static int CompileRequiredThenAsyncSuccess() {
    fake::sync_result = VK_PIPELINE_COMPILE_REQUIRED_EXT;
    Env env{true};
    auto pipeline = env.Make();
    CHECK(!pipeline->TryBuild(false));
    pipeline->WaitDone();
    env.worker.WaitForRequests();
    CHECK(pipeline->Handle() && fake::creates == 2);
    return 0;
}
static int AsyncFailure(VkResult code, const char* expected_log) {
    fake::async_result = code;
    Env env{false};
    auto pipeline = env.Make();
    CHECK(pipeline->TryBuild(true));
    pipeline->WaitDone();
    env.worker.WaitForRequests();
#if EMUORBIT_CANDIDATE
    CHECK(pipeline->IsUnavailable() && !pipeline->Handle() && fake::creates == 1);
    CHECK(!pipeline->TryBuild(true) && !pipeline->TryBuild(false) && fake::creates == 1);
    CHECK(fake::LogContains(expected_log));
#else
    (void)expected_log;
#endif
    return 0;
}
static int SyncFailure() {
    fake::sync_result = VK_ERROR_OUT_OF_HOST_MEMORY;
    Env env{true};
    auto pipeline = env.Make();
    const bool built = pipeline->TryBuild(false);
    env.worker.WaitForRequests();
#if EMUORBIT_CANDIDATE
    CHECK(!built && pipeline->IsDone() && pipeline->IsUnavailable() && fake::creates == 1);
    CHECK(fake::LogContains("VkResult -1 (ErrorOutOfHostMemory)"));
#else
    (void)built;
#endif
    return 0;
}
static int RenderpassFailure(int mode) {
    fake::renderpass_mode = mode;
    Env env{false};
    auto pipeline = env.Make();
    CHECK(pipeline->TryBuild(true));
    pipeline->WaitDone();
    env.worker.WaitForRequests();
#if EMUORBIT_CANDIDATE
    CHECK(pipeline->IsUnavailable() && fake::creates == 0);
    CHECK(fake::LogContains("VkResult -2 (ErrorOutOfDeviceMemory)"));
#endif
    return 0;
}
static int BindSuccessDraws() {
    Env env{true};
    auto pipeline = env.Make();
    FakeScheduler scheduler;
    PipelineCache cache{env.instance, scheduler};
    FakeDiskCache disk{pipeline.get()};
    cache.curr_disk_cache = &disk;
    RasterizerVulkan rasterizer{cache, scheduler};
    CHECK(rasterizer.AccelerateDrawBatchInternal(false));
    scheduler.Execute();
    CHECK(fake::binds == 1 && fake::null_binds == 0 && fake::draws == 1 && fake::vertex_binds == 1);
    rasterizer.vertex_batch.resize(3);
    CHECK(rasterizer.DrawTail(false, false));
    scheduler.Execute();
    CHECK(fake::binds == 1 && fake::draws == 2 && rasterizer.stream_buffer.maps == 1 && rasterizer.vertex_batch.empty());
    CHECK(fake::dynamic_calls > 0 && fake::descriptor_binds == 2);
    return 0;
}
static int BindAsyncFailureAfterRecord() {
    fake::async_result = VK_ERROR_OUT_OF_DEVICE_MEMORY;
    fake::gated = true;
    Env env{false};
    auto failing = env.Make();
    FakeScheduler scheduler;
    PipelineCache cache{env.instance, scheduler};
    FakeDiskCache disk{failing.get()};
    cache.curr_disk_cache = &disk;
    RasterizerVulkan rasterizer{cache, scheduler};
    rasterizer.async_shaders = false;
    // The bind and draw commands are recorded while the build is still pending.
    CHECK(rasterizer.AccelerateDrawBatchInternal(false));
    CHECK(scheduler.commands.size() == 2);
    fake::OpenGate();
    scheduler.Execute();
    env.worker.WaitForRequests();
#if EMUORBIT_CANDIDATE
    CHECK(fake::binds == 0 && fake::null_binds == 0 && fake::draws == 0);
    CHECK(cache.IsBoundPipelineUnavailable());
    // Once known, the pipeline is rejected before recording, in both draw paths.
    CHECK(rasterizer.AccelerateDrawBatchInternal(false));
    rasterizer.vertex_batch.resize(3);
    CHECK(rasterizer.DrawTail(false, false));
    CHECK(scheduler.commands.empty() && rasterizer.stream_buffer.maps == 0 && rasterizer.vertex_batch.empty());
    // A later valid pipeline binds and draws normally again.
    fake::async_result = VK_SUCCESS;
    auto valid = env.Make();
    disk.next = valid.get();
    CHECK(rasterizer.AccelerateDrawBatchInternal(false));
    scheduler.Execute();
    env.worker.WaitForRequests();
    CHECK(fake::binds == 1 && fake::null_binds == 0 && fake::draws == 1 && !cache.IsBoundPipelineUnavailable());
    CHECK(fake::creates == 2);
#endif
    return 0;
}

struct Scenario { const char* name; int (*run)(); const char* expected; };
static int Run(const Scenario& scenario) {
    std::fflush(stdout);
    const pid_t pid = fork();
    if (pid == 0) {
        alarm(15);
        InstallDriver();
        std::_Exit(scenario.run());
    }
    int status = 0;
    waitpid(pid, &status, 0);
    std::string observed;
    if (WIFEXITED(status)) observed = "EXIT" + std::to_string(WEXITSTATUS(status));
    else if (WIFSIGNALED(status) && WTERMSIG(status) == SIGABRT) observed = "SIGABRT";
    else if (WIFSIGNALED(status) && WTERMSIG(status) == SIGALRM) observed = "TIMEOUT";
    else observed = "SIGNAL" + std::to_string(WTERMSIG(status));
    const bool pass = observed == scenario.expected;
    std::printf("SCENARIO %s expected=%s observed=%s result=%s\n", scenario.name, scenario.expected,
                observed.c_str(), pass ? "PASS" : "FAIL");
    std::fflush(stdout);
    return pass ? 0 : 1;
}

int main() {
    const Scenario scenarios[] = {
SCENARIO_TABLE
    };
    int failures = 0;
    for (const auto& scenario : scenarios) failures += Run(scenario);
    std::printf("HARNESS_SUMMARY variant=%s scenarios=%zu failures=%d\n", VARIANT_NAME,
                sizeof(scenarios) / sizeof(scenarios[0]), failures);
    return failures == 0 ? 0 : 1;
}
'''

RUNNERS = {
    'sync_success': 'SyncSuccess',
    'async_success': 'AsyncSuccess',
    'compile_required_then_async_success': 'CompileRequiredThenAsyncSuccess',
    'async_failure_out_of_device_memory':
        '[] { return AsyncFailure(VK_ERROR_OUT_OF_DEVICE_MEMORY, "VkResult -2 (ErrorOutOfDeviceMemory)"); }',
    'sync_failure_out_of_host_memory': 'SyncFailure',
    'async_failure_unknown': '[] { return AsyncFailure(VK_ERROR_UNKNOWN, "VkResult -13 (ErrorUnknown)"); }',
    'renderpass_failure': '[] { return RenderpassFailure(1); }',
    'non_vulkan_exception_not_swallowed': '[] { return RenderpassFailure(2); }',
    'bind_success_draws': 'BindSuccessDraws',
    'bind_async_failure_after_record': 'BindAsyncFailureAfterRecord',
}


def prepare(source, output):
    originals = {}
    for path, blob_id in BLOBS.items():
        raw = execute(['git', 'show', REVISION + ':' + path], source, output / (Path(path).name + '.read.log'))
        if hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest() != blob_id:
            raise ValueError('Exact pinned upstream source required: ' + path)
        originals[path] = raw
    trees = {}
    for name in ('baseline', 'candidate'):
        tree = output / name / 'overlay'
        for path, raw in originals.items():
            target = tree / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw.replace(b'\r\n', b'\n'))
        # The production chain applies the prior recovery patch before this one.
        execute(['git', 'apply', '--check', PRIOR_PATCH], tree, output / (name + '-prior-check.log'))
        execute(['git', 'apply', PRIOR_PATCH], tree, output / (name + '-prior-apply.log'))
        if name == 'candidate':
            execute(['git', 'apply', '--check', PATCH], tree, output / 'candidate-patch-check.log')
            execute(['git', 'apply', PATCH], tree, output / 'candidate-patch-apply.log')
        trees[name] = tree
    return trees


def generate(name, tree, output):
    read = lambda path: (tree / path).read_text('utf-8')
    cache = read(RENDERER + 'vk_pipeline_cache.cpp')
    rasterizer = read(RENDERER + 'vk_rasterizer.cpp')
    accessor = ''
    if name == 'candidate':
        accessor = '    ' + function(read(RENDERER + 'vk_pipeline_cache.h'),
                                     '[[nodiscard]] bool IsBoundPipelineUnavailable()')
    draw = function(rasterizer, 'bool RasterizerVulkan::Draw(bool accelerate, bool is_indexed)')
    table = '\n'.join('        {"%s", %s, "%s"},' % (scenario, RUNNERS[scenario], expected)
                      for scenario, expected in EXPECTED[name].items())
    fixture = (FIXTURE.replace('CANDIDATE_ACCESSOR', accessor)
               .replace('EXTRACTED_BIND_PIPELINE', function(cache, 'bool PipelineCache::BindPipeline'))
               .replace('EXTRACTED_DRAW_PARAMS', block(rasterizer, 'struct DrawParams {', '};'))
               .replace('EXTRACTED_ACCELERATE',
                        function(rasterizer, 'bool RasterizerVulkan::AccelerateDrawBatchInternal'))
               .replace('EXTRACTED_DRAW_TAIL', block(draw, '    // Draw the vertex batch', '    return succeeded;'))
               .replace('SCENARIO_TABLE', table)
               .replace('VARIANT_NAME', '"%s"' % name))
    path = output / name / 'fixture.cpp'
    path.write_text(fixture, encoding='utf-8')
    return path


def verify_dependencies(source, tree, depfile):
    """Every included pinned source must be unmodified; overlay files must win over the checkout."""
    text = depfile.read_text('utf-8').replace('\\\n', ' ')
    paths = [Path(p.replace('\\ ', ' ')) for p in re.split(r'(?<!\\)\s+', text.split(':', 1)[1]) if p]
    used_overlay = set()
    for path in paths:
        resolved = path.resolve()
        if resolved.is_relative_to(tree.resolve()):
            used_overlay.add(resolved.relative_to(tree.resolve()).as_posix())
        elif resolved.is_relative_to((source / 'src').resolve()):
            relative = resolved.relative_to(source.resolve()).as_posix()
            if relative in OVERLAY_FILES:
                raise ValueError('Checkout copy shadowed the overlay: ' + relative)
            changed = subprocess.run(['git', 'diff', '--quiet', REVISION, '--', relative], cwd=source)
            if changed.returncode:
                raise ValueError('Included pinned source differs from the revision: ' + relative)
    return sorted(used_overlay)


def build(name, tree, source, compiler, output):
    work = output / name
    clangxx = Path(compiler)
    clang = clangxx.with_name(clangxx.name.replace('clang++', 'clang'))
    target = '--target=aarch64-none-linux-android26'
    defines = ['-D' + d for d in DEFINES] + ['-DEMUORBIT_CANDIDATE=%d' % (name == 'candidate')]
    includes = ['-I' + str(tree / 'src')] + ['-I' + str(source / i) for i in INCLUDES]
    # Same wrapper CMake generates for target_precompile_headers: a system header, so the
    # precompiled set keeps the production warning treatment while compiled as text here.
    pch = work / 'cmake_pch.hxx'
    pch.write_text('#pragma clang system_header\n#ifdef __cplusplus\n#include "%s"\n#endif\n'
                   % (source / 'src/video_core/precompiled_headers.h').as_posix(), encoding='utf-8')
    # Production compiles video_core with -O3 and -w (warnings disabled after -Werror).
    common = [target, '-std=gnu++20', '-O3', '-fPIE', '-funwind-tables', '-fstack-protector-strong', '-pthread',
              '-w', *defines, *includes, '-include', str(pch)]
    unit = tree / RENDERER / 'vk_graphics_pipeline.cpp'
    objects = []
    for label, src, extra in (('pipeline', unit, []), ('fixture', generate(name, tree, output), [])):
        obj = work / (label + '.o')
        execute([clangxx, *common, *extra, '-MD', '-MF', work / (label + '.d'), '-c', src, '-o', obj],
                work, work / (label + '-compile.log'))
        objects.append(obj)
    overlay_used = verify_dependencies(source, tree, work / 'pipeline.d')
    if overlay_used != sorted(OVERLAY_FILES):
        raise ValueError('Unexpected overlay usage: ' + repr(overlay_used))
    verify_dependencies(source, tree, work / 'fixture.d')
    fmt_obj = work / 'fmt.o'
    execute([clangxx, target, '-std=gnu++20', '-O2', '-fPIE', '-I' + str(source / 'externals/fmt/include'),
             '-c', source / 'externals/fmt/src/format.cc', '-o', fmt_obj], work, work / 'fmt-compile.log')
    xxh_obj = work / 'xxhash.o'
    execute([clang, target, '-O2', '-fPIE', '-c', source / 'externals/xxHash/xxhash.c', '-o', xxh_obj],
            work, work / 'xxhash-compile.log')
    binary = work / ('pipeline-contract-' + name)
    execute([clangxx, target, '-static-libstdc++', '-pie', *objects, fmt_obj, xxh_obj, '-o', binary],
            work, work / 'link.log')
    return binary


def run_on_device(binary, adb, serial, output, name):
    base = [adb, '-s', serial]
    remote = '/data/local/tmp/emuorbit-pipeline-contract-' + uuid.uuid4().hex
    execute([*base, 'shell', 'mkdir', remote], output, output / (name + '-mkdir.log'))
    try:
        execute([*base, 'push', binary, remote + '/' + binary.name], output, output / (name + '-push.log'))
        execute([*base, 'shell', 'chmod', '700', remote + '/' + binary.name], output, output / (name + '-chmod.log'))
        result = subprocess.run([str(v) for v in (*base, 'shell', remote + '/' + binary.name)],
                                capture_output=True, timeout=600)
        (output / (name + '-result.log')).write_bytes(result.stdout + result.stderr)
        return result.stdout.decode('utf-8', 'replace')
    finally:
        execute([*base, 'shell', 'rm', '-rf', remote], output, output / (name + '-remove.log'))


def evaluate(name, text):
    observed = dict(re.findall(r'^SCENARIO (\S+) expected=\S+ observed=(\S+) result=\S+\r?$', text, re.M))
    if observed != EXPECTED[name]:
        raise RuntimeError('%s scenarios differ from the contract: %r' % (name, observed))
    if not re.search(r'^HARNESS_SUMMARY variant=%s scenarios=%d failures=0\r?$' % (name, len(EXPECTED[name])),
                     text, re.M):
        raise RuntimeError(name + ' summary missing or failed')
    return observed


def main(args):
    output = args.output.resolve()
    if output.exists() or output == output.parent or output.is_relative_to(ROOT):
        raise ValueError('Fresh private external output directory required')
    output.mkdir(parents=True)
    source = args.source_root.resolve()
    submodules = execute(['git', 'submodule', 'status', '--recursive'], source, output / 'submodules.log')
    if any(not line.startswith(b' ') for line in submodules.splitlines()):
        raise ValueError('Pinned submodules must be initialized and clean')
    trees = prepare(source, output)
    results, logs = {}, {}
    for name, tree in trees.items():
        binary = build(name, tree, source, args.compiler, output)
        text = run_on_device(binary, args.adb, args.serial, output, name)
        results[name] = evaluate(name, text)
        logs[name] = sorted(set(re.findall(r'^CORE_LOG level=\d+ (.*?)\r?$', text, re.M)))
    if not any('VkResult -2 (ErrorOutOfDeviceMemory)' in line for line in logs['candidate']):
        raise RuntimeError('Candidate did not log the Vulkan result code')
    model = execute([args.adb, '-s', args.serial, 'shell', 'getprop', 'ro.product.model'], output,
                    output / 'device-model.log').decode().strip()
    sdk = execute([args.adb, '-s', args.serial, 'shell', 'getprop', 'ro.build.version.sdk'], output,
                  output / 'device-sdk.log').decode().strip()
    result = {
        'status': 'PASS', 'source_revision': REVISION, 'source_blobs': BLOBS,
        'patch_sha256': hashlib.sha256(PATCH.read_bytes()).hexdigest(),
        'prior_patch_sha256': hashlib.sha256(PRIOR_PATCH.read_bytes()).hexdigest(),
        'device': {'model': model, 'sdk': sdk}, 'scenarios': results, 'candidate_core_logs': logs['candidate'],
        'scope': ('Real vk_graphics_pipeline.cpp translation unit and Vulkan-Hpp exception path, plus actual '
                  'BindPipeline/draw bodies, against bounded driver doubles on ARM64 Android; not the shipped core '
                  'binary, a real GPU driver, gameplay, saves or the incident device'),
    }
    (output / 'result.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print('PIPELINE_UNAVAILABLE_CONTRACT_PASS')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--compiler', type=Path, required=True)
    parser.add_argument('--adb', type=Path, required=True)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--output', type=Path, required=True)
    main(parser.parse_args())
