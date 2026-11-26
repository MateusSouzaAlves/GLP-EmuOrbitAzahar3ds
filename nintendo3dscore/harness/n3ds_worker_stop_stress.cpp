// Stress test for the teardown of the real Azahar Common::StatefulThreadWorker, used by
// scripts/test-nintendo3ds-worker-stop.py. The script compiles this file twice against the pinned
// source tree: once with the original common/thread_worker.h and once with the EmuOrbit patch.
//
// Each iteration creates a worker pool like the software renderer's, gives every worker one task,
// waits until the pool is idle and destroys it. Destroying the pool is the step that hung in
// retro_unload_game (jthread::join inside ~StatefulThreadWorker). A watchdog reports the first
// iteration whose teardown makes no progress and ends the process, so a lost wakeup is observed
// instead of assumed.

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <thread>
#include <unistd.h>

#include "common/thread_worker.h"

namespace Common {
// The real implementation names the OS thread; the stress test does not need it.
void SetCurrentThreadName(const char*) {}
} // namespace Common

namespace {

long long NowMilliseconds() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

} // namespace

int main(int argc, char** argv) {
    std::setvbuf(stdout, nullptr, _IONBF, 0);
    const long iterations = argc > 1 ? std::strtol(argv[1], nullptr, 10) : 100000;
    const long workers = argc > 2 ? std::strtol(argv[2], nullptr, 10) : 6;
    const long stall_ms = argc > 3 ? std::strtol(argv[3], nullptr, 10) : 3000;
    if (iterations < 1 || workers < 2 || workers > 64 || stall_ms < 100) {
        std::fprintf(stderr, "usage: %s [iterations] [workers 2-64] [stall-ms >= 100]\n", argv[0]);
        return 64;
    }
#ifdef __cpp_lib_jthread
    std::printf("WORKER_STOP_POLYFILL=0\n");
#else
    std::printf("WORKER_STOP_POLYFILL=1\n");
#endif

    std::atomic<long> current{0};
    std::atomic<long long> last_progress{NowMilliseconds()};
    std::atomic<bool> finished{false};
    std::thread watchdog([&] {
        while (!finished.load()) {
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
            if (NowMilliseconds() - last_progress.load() > stall_ms) {
                std::printf("WORKER_STOP_HANG iteration=%ld\n", current.load());
                std::fflush(stdout);
                _exit(3);
            }
        }
    });

    const auto started = NowMilliseconds();
    for (long iteration = 0; iteration < iterations; ++iteration) {
        current.store(iteration);
        {
            Common::ThreadWorker pool(static_cast<std::size_t>(workers), "stress");
            for (long task = 0; task < workers; ++task) {
                pool.QueueWork([] {});
            }
            pool.WaitForRequests();
        } // teardown under test
        last_progress.store(NowMilliseconds());
    }
    finished.store(true);
    watchdog.join();
    std::printf("WORKER_STOP_DONE iterations=%ld workers=%ld seconds=%.1f\n", iterations, workers,
                (NowMilliseconds() - started) / 1000.0);
    return 0;
}
