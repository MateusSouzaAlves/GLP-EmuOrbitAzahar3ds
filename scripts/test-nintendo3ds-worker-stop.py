#!/usr/bin/env python3
"""Show the lost-wakeup hang of the real Azahar worker-pool teardown and check the EmuOrbit guard.

On Android the pinned Azahar uses its std::jthread polyfill. Its CondvarWait wakes a stopped
waiter from the stop callback without taking the waiter's mutex, so a worker between its predicate
check and the wait can miss the wakeup and ~StatefulThreadWorker joins forever (seen in
retro_unload_game -> gpu.reset() -> ~RendererSoftware on both 3DS cores, NR-72).

The header src/common/thread_worker.h of the pinned revision is used unchanged (baseline) and with
nintendo3dscore/patches/azahar-2126.0-worker-stop-wakeup.patch applied (candidate). Both are compiled
with the same NDK clang as the core into nintendo3dscore/harness/n3ds_worker_stop_stress.cpp, which
creates, uses and destroys a six-worker pool many times under a stall watchdog, on an ARM64 Android
device. The baseline must hang; the candidate must finish every run.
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
HEADER = 'src/common/thread_worker.h'
HEADER_BLOB = '5ef3cd5bc0eee832cef270ba42f3d92106c17cd4'
PATCH = ROOT / 'nintendo3dscore/patches/azahar-2126.0-worker-stop-wakeup.patch'
STRESS = ROOT / 'nintendo3dscore/harness/n3ds_worker_stop_stress.cpp'
REMOTE = '/data/local/tmp/emuorbit-n3ds-worker-stop'


def run(command, **kwargs):
    return subprocess.run(command, check=True, capture_output=True, text=True, **kwargs)


def prepare_headers(source_root, output):
    blob = run(['git', '-C', str(source_root), 'rev-parse', f'{REVISION}:{HEADER}']).stdout.strip()
    if blob != HEADER_BLOB:
        raise SystemExit(f'pinned {HEADER} blob changed: {blob}')
    original = run(['git', '-C', str(source_root), 'show', f'{REVISION}:{HEADER}']).stdout
    baseline = output / 'baseline/common/thread_worker.h'
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text(original, 'utf-8', newline='\n')
    scratch = output / 'patched-tree'
    shutil.rmtree(scratch, ignore_errors=True)
    (scratch / 'src/common').mkdir(parents=True)
    (scratch / HEADER).write_text(original, 'utf-8', newline='\n')
    run(['git', 'apply', f'--include={HEADER}', str(PATCH)], cwd=scratch)
    candidate = output / 'candidate/common/thread_worker.h'
    candidate.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(scratch / HEADER, candidate)
    if candidate.read_bytes() == baseline.read_bytes():
        raise SystemExit('the patch did not change thread_worker.h')
    return {'baseline': baseline.parent.parent, 'candidate': candidate.parent.parent}


def build(ndk_bin, source_root, overlay, binary):
    run([str(ndk_bin / 'clang++.exe'), '--target=aarch64-linux-android21', '-std=c++20', '-O2', '-fPIE',
         '-pie', '-static-libstdc++', '-Wall', '-Wextra', '-Werror', '-Wl,-z,max-page-size=16384',
         '-isystem', str(overlay), '-isystem', str(source_root / 'src'), str(STRESS), '-o', str(binary)])


def main(args):
    ndk_bin = args.ndk / 'toolchains/llvm/prebuilt/windows-x86_64/bin'
    args.output.mkdir(parents=True, exist_ok=True)
    overlays = prepare_headers(args.source_root, args.output)
    adb = [str(args.adb), '-s', args.serial]
    run(adb + ['shell', f'rm -rf {REMOTE} && mkdir -p {REMOTE}'])
    for variant, overlay in overlays.items():
        binary = args.output / f'stress-{variant}'
        build(ndk_bin, args.source_root, overlay, binary)
        run(adb + ['push', str(binary), f'{REMOTE}/stress-{variant}'])
    run(adb + ['shell', f'chmod 700 {REMOTE}/stress-baseline {REMOTE}/stress-candidate'])
    device = {key: run(adb + ['shell', 'getprop', prop]).stdout.strip()
              for key, prop in (('model', 'ro.product.model'), ('sdk', 'ro.build.version.sdk'))}

    results = {'device': device, 'revision': REVISION, 'header_blob': HEADER_BLOB,
               'iterations': args.iterations, 'workers': args.workers, 'runs': {}}
    for variant in overlays:
        runs = []
        for _ in range(args.runs):
            command = (f'cd {REMOTE} && timeout {args.deadline} ./stress-{variant} {args.iterations} '
                       f'{args.workers} {args.stall_ms}; echo EXIT=$?')
            text = subprocess.run(adb + ['shell', command], capture_output=True, text=True,
                                  timeout=args.deadline + 60).stdout
            hang = re.search(r'WORKER_STOP_HANG iteration=(\d+)', text)
            done = re.search(r'WORKER_STOP_DONE iterations=(\d+)', text)
            exit_code = re.search(r'EXIT=(\d+)', text)
            entry = {'exit': int(exit_code.group(1)) if exit_code else None,
                     'polyfill': 'WORKER_STOP_POLYFILL=1' in text,
                     'hang_iteration': int(hang.group(1)) if hang else None,
                     'completed_iterations': int(done.group(1)) if done else None}
            runs.append(entry)
            print(variant, json.dumps(entry), flush=True)
        results['runs'][variant] = runs
    (args.output / 'worker-stop-results.json').write_text(json.dumps(results, indent=2), 'utf-8')

    baseline, candidate = results['runs']['baseline'], results['runs']['candidate']
    passed = (all(run_['polyfill'] for run_ in baseline + candidate)
              and any(run_['hang_iteration'] is not None for run_ in baseline)
              and all(run_['exit'] == 0 and run_['completed_iterations'] == args.iterations
                      for run_ in candidate))
    print('WORKER_STOP_BASELINE_HANGS=' + str(sum(r['hang_iteration'] is not None for r in baseline)) +
          '/' + str(len(baseline)))
    print('WORKER_STOP_CANDIDATE_TEARDOWNS=' + str(sum(r['completed_iterations'] or 0 for r in candidate)))
    print('WORKER_STOP_RESULT=' + ('PASS' if passed else 'FAIL'))
    return 0 if passed else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--ndk', type=Path, required=True)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--adb', type=Path, required=True)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--iterations', type=int, default=200000)
    parser.add_argument('--workers', type=int, default=6)
    parser.add_argument('--runs', type=int, default=3)
    parser.add_argument('--stall-ms', type=int, default=3000)
    parser.add_argument('--deadline', type=int, default=900)
    sys.exit(main(parser.parse_args()))
