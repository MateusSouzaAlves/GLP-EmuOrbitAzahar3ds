# Source refresh — 2026-10-24

<!-- doc-status: legal; reviewed: 2026-10-24 -->

Scope: Update existing public production module and its source/build/compliance material; shared host remains explicit.

The snapshot is component source, not a whole-app GPL compliance statement.
The Android frontend/common host scope remains unresolved. Existing per-file
licenses, upstream pins and historical commits/tags remain intact. No BIOS,
games, user progress, production keys, credentials or binary releases are
part of this publication.

A clean source-dependency/patch replay check is recorded separately from
compiling binaries, game/save testing, Play signing and legal conclusions.
Source-only changes do not change the application version or user data.

Verify this snapshot from its root with:

```sh
python -B scripts/verify-source-snapshot.py
```

Initialize recorded gitlinks recursively for builds. This check verifies files
and recorded pins; it does not claim a full app build or license certification.

## Native renderer refresh — 2026-11-20

Only the pinned renderer patch, exact new build recipe/pins and matching
component source/compliance records were added. Historical expected binaries,
source tags and the unresolved full Android host boundary remain intact.
The fixed core was compiled and its contract/packaging guards passed locally;
normal R8 save/driver checks are separate. No crash cause is attributed to RAM.

## Native pipeline refresh — 2026-11-24

Only the pinned Vulkan pipeline-failure patch, the exact build recipe/pins and
matching compliance records were added on top of the 2026-11-20 refresh.
Historical expected binaries, source tags and the unresolved full Android host
boundary remain intact. The fixed core was rebuilt from a clean build directory
at the recorded canonical paths and matched its pinned SHA-256; driver, save and
device checks are separate. No driver failure cause is asserted.

## Native shutdown refresh — 2026-11-26

Only the three pinned shutdown patches (Download Play worker stop, worker stop
wakeup, Vulkan fence-wait recovery), the exact build recipe/pins, their tests and
harness sources and matching compliance records were added on top of the
2026-11-24 refresh. Historical expected binaries, source tags and the unresolved
full Android host boundary remain intact. The fixed core was rebuilt from a clean
build directory at the recorded canonical paths and matched its pinned SHA-256;
driver, save and device checks are separate.
