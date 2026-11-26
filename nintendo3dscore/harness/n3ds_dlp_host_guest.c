// Minimal freestanding 3DS guest (ARM11, no SDK) used by scripts/test-nintendo3ds-dlp-shutdown.py.
//
// It reaches the Download Play server exactly as a game does: srv: -> dlp:SRVR, Initialize with a
// shared memory block and an event, then StartHosting. That starts the HLE DLP connection worker
// thread inside the Azahar core. The guest then idles so the frontend can unload the content while
// that worker is still polling nwm::UDS, which is the condition of the 0.3.52/57 SIGSEGV
// (DLP_Base::GetUDS -> ServiceManager::GetService after System::Shutdown released the manager).
//
// The guest has no other effect: no files, saves, network rooms or graphics.

typedef unsigned int u32;
typedef signed int s32;
typedef unsigned char u8;
typedef unsigned long long u64;

static inline u32* ipc_buffer(void) {
    u32* tls;
    __asm__ volatile("mrc p15, 0, %0, c13, c0, 3" : "=r"(tls));
    return (u32*)((u8*)tls + 0x80);
}

static s32 svc_connect_to_port(u32* out_handle, const char* name) {
    register u32 r0 __asm__("r0") = 0;
    register u32 r1 __asm__("r1") = (u32)name;
    __asm__ volatile("svc 0x2D" : "+r"(r0), "+r"(r1) : : "r2", "r3", "r12", "memory");
    *out_handle = r1;
    return (s32)r0;
}

static s32 svc_send_sync_request(u32 handle) {
    register u32 r0 __asm__("r0") = handle;
    __asm__ volatile("svc 0x32" : "+r"(r0) : : "r1", "r2", "r3", "r12", "memory");
    return (s32)r0;
}

static s32 svc_create_event(u32* out_handle, u32 reset_type) {
    register u32 r0 __asm__("r0") = 0;
    register u32 r1 __asm__("r1") = reset_type;
    __asm__ volatile("svc 0x17" : "+r"(r0), "+r"(r1) : : "r2", "r3", "r12", "memory");
    *out_handle = r1;
    return (s32)r0;
}

static s32 svc_create_memory_block(u32* out_handle, u32 addr, u32 size, u32 my_permission,
                                   u32 other_permission) {
    register u32 r0 __asm__("r0") = other_permission;
    register u32 r1 __asm__("r1") = addr;
    register u32 r2 __asm__("r2") = size;
    register u32 r3 __asm__("r3") = my_permission;
    __asm__ volatile("svc 0x1E" : "+r"(r0), "+r"(r1), "+r"(r2), "+r"(r3) : : "r12", "memory");
    *out_handle = r1;
    return (s32)r0;
}

static void svc_sleep_thread(u64 nanoseconds) {
    register u32 r0 __asm__("r0") = (u32)nanoseconds;
    register u32 r1 __asm__("r1") = (u32)(nanoseconds >> 32);
    __asm__ volatile("svc 0x0A" : "+r"(r0), "+r"(r1) : : "r2", "r3", "r12", "memory");
}

__attribute__((noreturn)) static void idle_forever(void) {
    for (;;) {
        svc_sleep_thread(100000000ULL);
    }
}

// Packs up to 8 ASCII characters into the two little-endian words srv: expects.
static void put_service_name(u32* words, const char* name, u32 length) {
    words[0] = 0;
    words[1] = 0;
    for (u32 i = 0; i < length; ++i) {
        words[i / 4] |= (u32)(u8)name[i] << ((i % 4) * 8);
    }
}

static s32 get_service_handle(u32 srv, const char* name, u32 length, u32* out_handle) {
    u32* cmd = ipc_buffer();
    cmd[0] = 0x00050100;  // srv:GetServiceHandle
    put_service_name(&cmd[1], name, length);
    cmd[3] = length;
    cmd[4] = 0;
    s32 result = svc_send_sync_request(srv);
    if (result != 0) {
        return result;
    }
    if (cmd[1] != 0) {
        return (s32)cmd[1];
    }
    *out_handle = cmd[3];
    return 0;
}

__attribute__((section(".text.start"), noreturn)) void _start(void) {
    u32 srv = 0, fs = 0, dlp = 0, event = 0, memory = 0;
    u32* cmd = ipc_buffer();

    if (svc_connect_to_port(&srv, "srv:") != 0) {
        idle_forever();
    }
    cmd[0] = 0x00010002;  // srv:RegisterClient
    cmd[1] = 0x20;        // calling process id descriptor
    cmd[2] = 0;
    svc_send_sync_request(srv);

    if (get_service_handle(srv, "fs:USER", 7, &fs) != 0 ||
        get_service_handle(srv, "dlp:SRVR", 8, &dlp) != 0) {
        idle_forever();
    }

    cmd[0] = 0x08010002;  // fs:USER Initialize
    cmd[1] = 0x20;
    cmd[2] = 0;
    svc_send_sync_request(fs);

    // dlp:SRVR caches the DLP child of the registered program. Find the id the loader registered,
    // as a real game passes its own launch id.
    u32 program_id_key = 0xFFFFFFFF;
    for (u32 candidate = 0; candidate < 0x4000; ++candidate) {
        cmd[0] = 0x082F0040;  // fs:USER GetProgramLaunchInfo
        cmd[1] = candidate;
        if (svc_send_sync_request(fs) == 0 && cmd[1] == 0) {
            program_id_key = candidate;
            break;
        }
    }
    if (program_id_key == 0xFFFFFFFF) {
        idle_forever();
    }

    if (svc_create_event(&event, 0) != 0 ||
        svc_create_memory_block(&memory, 0, 0x1000, 3, 3) != 0) {
        idle_forever();
    }

    cmd[0] = 0x00010183;  // dlp:SRVR Initialize
    cmd[1] = 0x1000;      // shared memory size
    cmd[2] = 1;           // max clients
    cmd[3] = program_id_key;
    cmd[4] = 0;
    cmd[5] = 0;
    cmd[6] = 0;
    cmd[7] = 0x04000000;  // copy two handles
    cmd[8] = memory;
    cmd[9] = event;
    if (svc_send_sync_request(dlp) != 0 || cmd[1] != 0) {
        idle_forever();
    }

    cmd[0] = 0x00050080;  // dlp:SRVR StartHosting
    cmd[1] = 0;           // automatic accept
    cmd[2] = 1;           // channel
    svc_send_sync_request(dlp);

    // Keep every handle open, as a game in the Download Play menu does, and idle.
    idle_forever();
}
