#!/usr/bin/env python3
"""Reproduce the 0.3.52/57 Azahar SIGSEGV at DLP shutdown with the real cores, and check the fix.

A freestanding 3DS guest (nintendo3dscore/harness/n3ds_dlp_host_guest.c, built with the NDK clang,
no SDK) opens dlp:SRVR, initializes it and calls StartHosting, as a game in its Download Play menu
does. This starts the real HLE DLP connection worker in the core. The libretro probe frontend
(nintendo3dscore/harness/n3ds_core_probe.cpp) runs N frames and then calls retro_unload_game,
which is the incident path (retro_unload_game -> System::Shutdown).

Each trial is a fresh process on an ARM64 Android device. The frame count is swept so the unload
lands at different phases of the worker's 100 ms poll. For every trial the script records:

* how the process ended (exit code or signal);
* for a crash, the azahar_libretro.so frames from the crash log buffer, compared with the
  symbolized production report (DLP_Base::GetUDS -> ServiceManager::GetService on null);
* whether the worker logged "Ended" before the kernel destroyed the guest process. The fix joins the
  worker at the start of System::Shutdown, so with the candidate this ordering must hold in every
  trial, independently of the timing race;
* a hang: each trial has a device-side deadline. On expiry the process gets the bionic debugger
  signal (a backtrace in the crash log buffer, recorded as azahar_libretro.so offsets) and is then
  killed. Hangs are counted per core and never hidden by the deadline. The baseline also shows a
  rare hang in the renderer teardown (StatefulThreadWorker join, lost wakeup in the upstream
  CondvarWait polyfill), fixed in the candidate by azahar-2126.0-worker-stop-wakeup.patch; the
  candidate must therefore finish every trial with neither crash nor hang.

The real cores are used unchanged: the published pin (baseline) and the candidate.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
GUEST_SOURCE = ROOT / 'nintendo3dscore/harness/n3ds_dlp_host_guest.c'
GUEST_LAYOUT = ROOT / 'nintendo3dscore/harness/n3ds_dlp_host_guest.ld'
PROBE_SOURCE = ROOT / 'nintendo3dscore/harness/n3ds_core_probe.cpp'
REMOTE = '/data/local/tmp/emuorbit-n3ds-dlp'
# Symbolized frames of the production SIGSEGV (Build ID 26508b41..., core 239a490f...): unordered_map
# lookup inside ServiceManager::GetService<NWM_UDS>, DLP_Base::GetUDS, DLP_Base::RecvFrom,
# DLP_SRVR::ServerConnectionManager. The Play report also lists 0xdff67c, an inlined frame of the
# same lookup; debuggerd on the device prints the four distinct return addresses below.
INCIDENT_FRAMES = ['dff680', '10ec44c', '10ed35c', '1109f48']
INCIDENT_SIGNAL = ('11', 'SIGSEGV', 'SEGV_MAPERR', '0x20')
# Baseline: the published core of 0.3.51/56 and 0.3.52/57. Candidate: the core currently stored in
# the repository, read from the pinned-storage record so later recipe layers stay covered.
BASELINE_SHA256 = '239a490f6bec6d22dcd7f360c96fb0da5f809e1402f5b8573578390366408309'
MANIFEST = ROOT / 'config/nintendo3ds-source-scope.json'


def run(command, **kwargs):
    return subprocess.run(command, check=True, capture_output=True, text=True, **kwargs)


def build_guest(ndk_bin, work):
    obj, elf, image = work / 'guest.o', work / 'guest.elf', work / 'dlp_host.3dsx'
    run([str(ndk_bin / 'clang.exe'), '--target=armv6k-none-eabi', '-marm', '-mfloat-abi=soft', '-O2',
         '-ffreestanding', '-fno-builtin', '-nostdlib', '-fno-pic', '-fno-exceptions',
         '-fno-unwind-tables', '-fno-asynchronous-unwind-tables', '-Wall', '-Wextra', '-Werror',
         '-c', str(GUEST_SOURCE), '-o', str(obj)])
    run([str(ndk_bin / 'ld.lld'), '-T', str(GUEST_LAYOUT), '--no-undefined', '-o', str(elf), str(obj)])
    data = elf.read_bytes()
    phoff, = struct.unpack_from('<I', data, 28)
    phentsize, phnum = struct.unpack_from('<HH', data, 42)
    segments = {}
    for index in range(phnum):
        p_type, offset, vaddr, _, filesz, memsz, flags, _ = struct.unpack_from(
            '<8I', data, phoff + index * phentsize)
        if p_type == 1:
            segments[flags & 7] = (vaddr, data[offset:offset + filesz], memsz)
    align = lambda size: (size + 0xFFF) & ~0xFFF
    code = segments[5]
    rodata = segments.get(4, (0, b'', 0))
    rw = segments.get(6, (0, b'', 0))
    if code[0] != 0x00100000 or (4 in segments and rodata[0] != code[0] + align(len(code[1]))):
        raise SystemExit('guest layout does not match the 3DSX loader')
    header = struct.pack('<4sHHIIIIII', b'3DSX', 0x20, 8, 0, 0, len(code[1]), len(rodata[1]),
                         rw[2], rw[2] - len(rw[1]))
    image_bytes = header + struct.pack('<6I', *([0] * 6)) + code[1] + rodata[1] + rw[1]
    image_bytes += b'\0' * max(0, 0x2C - len(image_bytes))
    image.write_bytes(image_bytes)
    return image


def build_probe(ndk_bin, libretro_include, work):
    probe = work / 'n3ds_core_probe'
    run([str(ndk_bin / 'clang++.exe'), '--target=aarch64-linux-android21', '-std=c++20', '-O2', '-fPIE',
         '-pie', '-static-libstdc++', '-Wall', '-Wextra', '-Werror', '-Wl,-z,max-page-size=16384',
         '-Wl,-z,common-page-size=16384', f'-I{libretro_include}', str(PROBE_SOURCE), '-ldl', '-lEGL',
         '-lGLESv3', '-o', str(probe)])
    return probe


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def classify(log_text, exit_code):
    lines = log_text.splitlines()
    position = lambda pattern: next((i for i, line in enumerate(lines) if re.search(pattern, line)), None)
    started = position(r'ServerConnectionManager:\d+: Started')
    unload = position(r'retro_unload_game:\d+: Unloading game')
    ended = position(r'ServerConnectionManager:\d+: Ended')
    process_cleanup = position(r'~Process:\d+: Cleaning up process')
    shutdown_ok = position(r'Shutdown:\d+: Shutdown OK')
    return {
        'exit': exit_code,
        'worker_started': started is not None,
        'unload_reached': unload is not None,
        'worker_ended': ended is not None,
        'worker_joined_before_process_teardown': (ended is not None and process_cleanup is not None
                                                  and unload is not None and unload < ended < process_cleanup),
        # The worker ended after the unload began and before any kernel teardown that was reached.
        'worker_stopped_first': (ended is not None and unload is not None and unload < ended
                                 and (process_cleanup is None or ended < process_cleanup)),
        'shutdown_ok': shutdown_ok is not None,
        'probe_pass': 'PROBE_RESULT=PASS' in log_text,
    }


def crash_frames(adb):
    text = subprocess.run(adb + ['logcat', '-b', 'crash', '-d'], capture_output=True, text=True).stdout
    frames = re.findall(r'#\d+ pc 0*([0-9a-f]+)\s+\S*azahar_libretro\.so', text)
    signal = re.search(r'signal (\d+) \((\w+)\), code \S+ \((\w+)\), fault addr (0x[0-9a-f]+)', text)
    return frames, (signal.groups() if signal else None)


def main(args):
    ndk_bin = args.ndk / 'toolchains/llvm/prebuilt/windows-x86_64/bin'
    args.output.mkdir(parents=True, exist_ok=True)
    guest = build_guest(ndk_bin, args.output)
    probe = build_probe(ndk_bin, args.azahar_source / 'externals/libretro-common/libretro-common/include',
                        args.output)
    adb = [str(args.adb), '-s', args.serial]
    cores = {'baseline': args.baseline_core, 'candidate': args.candidate_core}
    scope = json.loads(MANIFEST.read_text('utf-8'))
    # The private tree records the stored binary; the public component source records only the recipe pin.
    expected = {'baseline': BASELINE_SHA256,
                'candidate': (scope.get('pinnedBinaryStorage') or {}).get('sha256')
                or scope.get('vulkanFenceLifetimeCore', scope['vulkanFenceWaitRecoveryCore'])['strippedSha256']}
    for variant, path in cores.items():
        if sha256(path) != expected[variant]:
            raise SystemExit(f'{variant} core identity differs from the pinned value')
    run(adb + ['shell', f'rm -rf {REMOTE} && mkdir -p {REMOTE}/runtime/system {REMOTE}/runtime/saves '
                        f'{REMOTE}/baseline {REMOTE}/candidate'])
    run(adb + ['push', str(probe), f'{REMOTE}/n3ds_core_probe'])
    run(adb + ['push', str(guest), f'{REMOTE}/dlp_host.3dsx'])
    for variant, path in cores.items():
        run(adb + ['push', str(path), f'{REMOTE}/{variant}/azahar_libretro.so'])
    run(adb + ['shell', f'chmod 700 {REMOTE}/n3ds_core_probe'])
    device = {key: run(adb + ['shell', 'getprop', prop]).stdout.strip()
              for key, prop in (('model', 'ro.product.model'), ('sdk', 'ro.build.version.sdk'))}

    frame_counts = [args.first_frames + step * args.frame_step for step in range(args.trials)]
    results = {'device': device, 'guest_sha256': sha256(guest), 'probe_sha256': sha256(probe),
               'cores': expected, 'renderer': args.renderer, 'frame_counts': frame_counts,
               'trials': {}}
    for variant in args.variants.split(','):
        trials = []
        for frames in frame_counts:
            run(adb + ['logcat', '-b', 'crash', '-c'])
            command = (f'cd {REMOTE} && timeout -k 5 -s 35 {args.deadline} ./n3ds_core_probe '
                       f'{REMOTE}/{variant}/azahar_libretro.so {REMOTE}/runtime/system '
                       f'{REMOTE}/runtime/saves {REMOTE}/dlp_host.3dsx {frames} {args.renderer} '
                       f'> {REMOTE}/trial.log 2>&1; echo EXIT=$?')
            started = time.monotonic()
            shell = subprocess.run(adb + ['shell', command], capture_output=True, text=True,
                                   timeout=args.deadline + 60)
            elapsed = round(time.monotonic() - started, 2)
            exit_match = re.search(r'EXIT=(\d+)', shell.stdout)
            exit_code = int(exit_match.group(1)) if exit_match else None
            log_text = subprocess.run(adb + ['shell', f'cat {REMOTE}/trial.log'], capture_output=True,
                                      text=True, errors='replace').stdout
            trial = classify(log_text, exit_code)
            trial.update({'frames': frames, 'seconds': elapsed})
            frames_seen, signal = ([], None)
            if exit_code not in (0, None) and exit_code >= 124:
                frames_seen, signal = crash_frames(adb)
            # toybox timeout exits 124, or 137 once -k sends KILL; a requested dump has no fault.
            if exit_code in (124, 137) and signal is None:
                trial['hang'] = True
                trial['hang_main_frames'] = frames_seen[:8]
                (args.output / f'{variant}-{frames}-hang.log').write_text(log_text, 'utf-8')
            elif exit_code not in (0, None) and exit_code >= 128:
                trial['crash_signal'] = signal
                trial['crash_frames'] = frames_seen[:8]
                trial['matches_incident'] = (frames_seen[:4] == INCIDENT_FRAMES
                                             and signal == INCIDENT_SIGNAL)
                (args.output / f'{variant}-{frames}-crash.log').write_text(log_text, 'utf-8')
            trials.append(trial)
            print(variant, frames, json.dumps({k: trial[k] for k in trial if k != 'seconds'}), flush=True)
        results['trials'][variant] = trials

    summary = {}
    for variant, trials in results['trials'].items():
        summary[variant] = {
            'trials': len(trials),
            'worker_started': sum(t['worker_started'] for t in trials),
            'crashes': sum(1 for t in trials if t.get('crash_signal')),
            'hangs': sum(1 for t in trials if t.get('hang')),
            'incident_signature_crashes': sum(1 for t in trials if t.get('matches_incident')),
            'clean_exit': sum(1 for t in trials if t['exit'] == 0 and t['probe_pass']),
            'joined_before_process_teardown': sum(t['worker_joined_before_process_teardown'] for t in trials),
            'worker_stopped_first': sum(t['worker_stopped_first'] for t in trials),
        }
    results['summary'] = summary
    (args.output / 'dlp-shutdown-results.json').write_text(json.dumps(results, indent=2), 'utf-8')
    print(json.dumps(summary, indent=2))
    candidate = summary['candidate']
    # Acceptance: no crash, no hang, and the DLP worker stopped before any teardown in every
    # candidate trial; the baseline must start the worker and never stop it first.
    passed = (candidate['crashes'] == 0 and candidate['hangs'] == 0
              and candidate['clean_exit'] == candidate['trials']
              and candidate['worker_started'] == candidate['trials']
              and candidate['worker_stopped_first'] == candidate['trials']
              and summary['baseline']['worker_started'] == summary['baseline']['trials']
              and summary['baseline']['worker_stopped_first'] == 0)
    print('DLP_SHUTDOWN_RESULT=' + ('PASS' if passed else 'FAIL'))
    print('DLP_SHUTDOWN_BASELINE_INCIDENT_REPRODUCED=' +
          str(summary['baseline']['incident_signature_crashes']))
    print('DLP_SHUTDOWN_RENDERER_TEARDOWN_HANGS=' +
          ','.join(f"{variant}:{summary[variant]['hangs']}" for variant in summary))
    return 0 if passed else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--ndk', type=Path, required=True)
    parser.add_argument('--azahar-source', type=Path, required=True)
    parser.add_argument('--baseline-core', type=Path, required=True)
    parser.add_argument('--candidate-core', type=Path, required=True)
    parser.add_argument('--adb', type=Path, required=True)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--trials', type=int, default=80)
    parser.add_argument('--first-frames', type=int, default=120)
    parser.add_argument('--frame-step', type=int, default=1)
    parser.add_argument('--deadline', type=int, default=30)
    parser.add_argument('--variants', default='baseline,candidate')
    parser.add_argument('--renderer', choices=('software', 'vulkan', 'opengles'), default='software')
    sys.exit(main(parser.parse_args()))
