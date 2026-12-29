/*
 * Single-plugin VST3 proxy for Waves NX 7.1/Stereo under Carla 2.5.x + yabridge.
 *
 * Carla 2.5.10 loads only the first "Audio Module Class" from multi-plugin VST3
 * bundles like WaveShell1-VST3. This wrapper dlopens the real yabridge .so,
 * proxies IPluginFactory/2/3, and filters the class list so Carla sees only
 * "NX 7.1/Stereo" (plus any non-audio helper classes WaveShell needs).
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Linux x86_64 VST3 ABI (non-COM, System V ABI) */
typedef int32_t v3_result;
typedef uint8_t v3_tuid[16];

enum {
    V3_NO_INTERFACE    = -1,
    V3_OK              = 0,
    V3_INVALID_ARG     = 2,
    V3_NOT_IMPLEMENTED = 3,
    V3_INTERNAL_ERR    = 4
};

#define V3_ID(a, b, c, d) { \
    (uint8_t)(((a) & 0xFF000000u) >> 24), (uint8_t)(((a) & 0x00FF0000u) >> 16), \
    (uint8_t)(((a) & 0x0000FF00u) >>  8), (uint8_t)(((a) & 0x000000FFu)),       \
    (uint8_t)(((b) & 0xFF000000u) >> 24), (uint8_t)(((b) & 0x00FF0000u) >> 16), \
    (uint8_t)(((b) & 0x0000FF00u) >>  8), (uint8_t)(((b) & 0x000000FFu)),       \
    (uint8_t)(((c) & 0xFF000000u) >> 24), (uint8_t)(((c) & 0x00FF0000u) >> 16), \
    (uint8_t)(((c) & 0x0000FF00u) >>  8), (uint8_t)(((c) & 0x000000FFu)),       \
    (uint8_t)(((d) & 0xFF000000u) >> 24), (uint8_t)(((d) & 0x00FF0000u) >> 16), \
    (uint8_t)(((d) & 0x0000FF00u) >>  8), (uint8_t)(((d) & 0x000000FFu))        \
}

static const v3_tuid IID_FUNKNOWN = V3_ID(0x00000000u, 0x00000000u, 0xC0000000u, 0x00000046u);
static const v3_tuid IID_FACTORY1 = V3_ID(0x7A4D811Cu, 0x52114A1Fu, 0xAED9D2EEu, 0x0B43BF9Fu);
static const v3_tuid IID_FACTORY2 = V3_ID(0x0007B650u, 0xF24B4C0Bu, 0xA464EDB9u, 0xF00B2ABBu);
static const v3_tuid IID_FACTORY3 = V3_ID(0x4555A2ABu, 0xC1234E57u, 0x9B122910u, 0x36878931u);

struct v3_factory_info {
    char vendor[64];
    char url[256];
    char email[128];
    int32_t flags;
};

struct v3_class_info {
    v3_tuid class_id;
    int32_t cardinality;
    char category[32];
    char name[64];
};

struct v3_class_info_2 {
    v3_tuid class_id;
    int32_t cardinality;
    char category[32];
    char name[64];
    uint32_t class_flags;
    char sub_categories[128];
    char vendor[64];
    char version[64];
    char sdk_version[64];
};

struct v3_class_info_3 {
    v3_tuid class_id;
    int32_t cardinality;
    char category[32];
    int16_t name[64];
    uint32_t class_flags;
    char sub_categories[128];
    int16_t vendor[64];
    int16_t version[64];
    int16_t sdk_version[64];
};

struct factory_vtable {
    v3_result (*query_interface)(void *self, const v3_tuid iid, void **obj);
    uint32_t  (*add_ref)(void *self);
    uint32_t  (*release)(void *self);
    v3_result (*get_factory_info)(void *self, struct v3_factory_info *info);
    int32_t   (*count_classes)(void *self);
    v3_result (*get_class_info)(void *self, int32_t idx, struct v3_class_info *info);
    v3_result (*create_instance)(void *self, const v3_tuid cid, const v3_tuid iid, void **obj);
    v3_result (*get_class_info_2)(void *self, int32_t idx, struct v3_class_info_2 *info);
    v3_result (*get_class_info_utf16)(void *self, int32_t idx, struct v3_class_info_3 *info);
    v3_result (*set_host_context)(void *self, void *host);
};

typedef struct factory_vtable *factory_obj;

#define DEFAULT_REL_WAVESHELL_SO \
    ".vst3/yabridge/WaveShell1-VST3 17.9_x64.vst3/Contents/x86_64-linux/WaveShell1-VST3 17.9_x64.so"
#define TARGET_PLUGIN_NAME "NX 7.1/Stereo"
#define MAX_FILTERED_CLASSES 64

struct wrapped_factory {
    const struct factory_vtable *vtbl;
    uint32_t refcount;
    factory_obj *real_f1;
    factory_obj *real_f2;
    factory_obj *real_f3;
    int32_t map[MAX_FILTERED_CLASSES];
    int32_t map_count;
};

static void *g_real_handle = NULL;
static bool (*g_real_entry)(void *) = NULL;
static bool (*g_real_exit)(void) = NULL;
static void *(*g_real_get_factory)(void) = NULL;
static int g_entry_count = 0;

static bool tuid_eq(const v3_tuid a, const v3_tuid b) {
    return memcmp(a, b, 16) == 0;
}

static v3_result wf_query_interface(void *self, const v3_tuid iid, void **obj) {
    struct wrapped_factory *wf = (struct wrapped_factory *)self;
    if (!obj) return V3_INVALID_ARG;
    if (tuid_eq(iid, IID_FUNKNOWN) ||
        tuid_eq(iid, IID_FACTORY1) ||
        (wf->real_f2 && tuid_eq(iid, IID_FACTORY2)) ||
        (wf->real_f3 && tuid_eq(iid, IID_FACTORY3))) {
        wf->refcount++;
        *obj = self;
        return V3_OK;
    }
    return (*wf->real_f1)->query_interface(wf->real_f1, iid, obj);
}

static uint32_t wf_add_ref(void *self) {
    struct wrapped_factory *wf = (struct wrapped_factory *)self;
    return ++wf->refcount;
}

static uint32_t wf_release(void *self) {
    struct wrapped_factory *wf = (struct wrapped_factory *)self;
    if (wf->refcount > 1) {
        return --wf->refcount;
    }
    if (wf->real_f3) (*wf->real_f3)->release(wf->real_f3);
    if (wf->real_f2) (*wf->real_f2)->release(wf->real_f2);
    if (wf->real_f1) (*wf->real_f1)->release(wf->real_f1);
    free(wf);
    return 0;
}

static v3_result wf_get_factory_info(void *self, struct v3_factory_info *info) {
    struct wrapped_factory *wf = (struct wrapped_factory *)self;
    return (*wf->real_f1)->get_factory_info(wf->real_f1, info);
}

static int32_t wf_count_classes(void *self) {
    struct wrapped_factory *wf = (struct wrapped_factory *)self;
    return wf->map_count;
}

static v3_result wf_get_class_info(void *self, int32_t idx, struct v3_class_info *info) {
    struct wrapped_factory *wf = (struct wrapped_factory *)self;
    if (idx < 0 || idx >= wf->map_count) return V3_INVALID_ARG;
    return (*wf->real_f1)->get_class_info(wf->real_f1, wf->map[idx], info);
}

static v3_result wf_create_instance(void *self, const v3_tuid cid, const v3_tuid iid, void **obj) {
    struct wrapped_factory *wf = (struct wrapped_factory *)self;
    return (*wf->real_f1)->create_instance(wf->real_f1, cid, iid, obj);
}

static v3_result wf_get_class_info_2(void *self, int32_t idx, struct v3_class_info_2 *info) {
    struct wrapped_factory *wf = (struct wrapped_factory *)self;
    if (!wf->real_f2) return V3_NOT_IMPLEMENTED;
    if (idx < 0 || idx >= wf->map_count) return V3_INVALID_ARG;
    return (*wf->real_f2)->get_class_info_2(wf->real_f2, wf->map[idx], info);
}

static v3_result wf_get_class_info_utf16(void *self, int32_t idx, struct v3_class_info_3 *info) {
    struct wrapped_factory *wf = (struct wrapped_factory *)self;
    if (!wf->real_f3) return V3_NOT_IMPLEMENTED;
    if (idx < 0 || idx >= wf->map_count) return V3_INVALID_ARG;
    return (*wf->real_f3)->get_class_info_utf16(wf->real_f3, wf->map[idx], info);
}

static v3_result wf_set_host_context(void *self, void *host) {
    struct wrapped_factory *wf = (struct wrapped_factory *)self;
    if (!wf->real_f3) return V3_NOT_IMPLEMENTED;
    return (*wf->real_f3)->set_host_context(wf->real_f3, host);
}

static const struct factory_vtable g_wf_vtable = {
    .query_interface      = wf_query_interface,
    .add_ref              = wf_add_ref,
    .release              = wf_release,
    .get_factory_info     = wf_get_factory_info,
    .count_classes        = wf_count_classes,
    .get_class_info       = wf_get_class_info,
    .create_instance      = wf_create_instance,
    .get_class_info_2     = wf_get_class_info_2,
    .get_class_info_utf16 = wf_get_class_info_utf16,
    .set_host_context     = wf_set_host_context,
};

__attribute__((visibility("default")))
bool ModuleEntry(void *sharedLibraryHandle) {
    (void)sharedLibraryHandle;
    if (g_entry_count > 0) {
        g_entry_count++;
        return true;
    }

    /* Allow overriding the WaveShell path via env var; otherwise use default yabridge location */
    char path_buf[PATH_MAX];
    const char *so_path = getenv("WAVES_NX_WAVESHELL_SO");
    if (!so_path || !so_path[0]) {
        const char *home = getenv("HOME");
        if (!home || !home[0]) {
            fprintf(stderr, "[waves-nx71-wrapper] HOME environment variable not set\n");
            return false;
        }
        snprintf(path_buf, sizeof(path_buf), "%s/%s", home, DEFAULT_REL_WAVESHELL_SO);
        so_path = path_buf;
    }

    g_real_handle = dlopen(so_path, RTLD_LAZY | RTLD_LOCAL);
    if (!g_real_handle) {
        fprintf(stderr, "[waves-nx71-wrapper] dlopen failed (%s): %s\n", so_path, dlerror());
        return false;
    }
    g_real_entry = (bool (*)(void *))dlsym(g_real_handle, "ModuleEntry");
    g_real_exit = (bool (*)(void))dlsym(g_real_handle, "ModuleExit");
    g_real_get_factory = (void *(*)(void))dlsym(g_real_handle, "GetPluginFactory");
    if (!g_real_entry || !g_real_exit || !g_real_get_factory) {
        fprintf(stderr, "[waves-nx71-wrapper] missing VST3 symbols\n");
        dlclose(g_real_handle);
        g_real_handle = NULL;
        return false;
    }
    if (!g_real_entry(g_real_handle)) {
        fprintf(stderr, "[waves-nx71-wrapper] real ModuleEntry failed\n");
        dlclose(g_real_handle);
        g_real_handle = NULL;
        return false;
    }
    g_entry_count = 1;
    return true;
}

__attribute__((visibility("default")))
bool ModuleExit(void) {
    if (g_entry_count <= 0) return true;
    g_entry_count--;
    if (g_entry_count > 0) return true;

    bool ok = true;
    if (g_real_exit) ok = g_real_exit();
    if (g_real_handle) {
        dlclose(g_real_handle);
        g_real_handle = NULL;
    }
    g_real_entry = NULL;
    g_real_exit = NULL;
    g_real_get_factory = NULL;
    return ok;
}

__attribute__((visibility("default")))
void *GetPluginFactory(void) {
    if (!g_real_get_factory) return NULL;
    factory_obj *real_f1 = (factory_obj *)g_real_get_factory();
    if (!real_f1) return NULL;

    struct wrapped_factory *wf = calloc(1, sizeof(*wf));
    if (!wf) {
        (*real_f1)->release(real_f1);
        return NULL;
    }
    wf->vtbl = &g_wf_vtable;
    wf->refcount = 1;
    wf->real_f1 = real_f1;

    void *iface = NULL;
    if ((*real_f1)->query_interface(real_f1, IID_FACTORY2, &iface) == V3_OK && iface) {
        wf->real_f2 = (factory_obj *)iface;
    }
    iface = NULL;
    if ((*real_f1)->query_interface(real_f1, IID_FACTORY3, &iface) == V3_OK && iface) {
        wf->real_f3 = (factory_obj *)iface;
    }

    /* Build an index map containing non-audio helper classes plus TARGET_PLUGIN_NAME */
    int32_t total = (*real_f1)->count_classes(real_f1);
    for (int32_t i = 0; i < total && wf->map_count < MAX_FILTERED_CLASSES; ++i) {
        struct v3_class_info ci;
        memset(&ci, 0, sizeof(ci));
        if ((*real_f1)->get_class_info(real_f1, i, &ci) != V3_OK) continue;
        if (strcmp(ci.category, "Audio Module Class") != 0 ||
            strcmp(ci.name, TARGET_PLUGIN_NAME) == 0) {
            wf->map[wf->map_count++] = i;
        }
    }
    return wf;
}
