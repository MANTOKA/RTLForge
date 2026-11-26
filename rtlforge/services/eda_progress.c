/* Read-only simulation controls. No payloads, expressions, writes or arbitrary paths. */
#include <vpi_user.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>

static const char *signals[] = {
    "count", "frame", "frame_id", "case_id", "cycles", "cycle_count", "outputs",
    "state", "cs", "fsm_state", "phase", "busy", "done", "in_ready", "in_valid",
    "out_valid", "out_first", "out_last", "decode_fail", NULL
};

static int safe_name(const char *name) {
    if (!name) return 0;
    for (const char *p=name; *p; ++p)
        if (!isalnum((unsigned char)*p) && *p!='_' && *p!='.' && *p!='$') return 0;
    return 1;
}

static void controls(vpiHandle scope, int *first) {
    const char *full = vpi_get_str(vpiFullName, scope);
    char prefix[512];
    if (!safe_name(full) || strlen(full)>400) return;
    snprintf(prefix, sizeof(prefix), "%s", full);
    for (int i=0; signals[i]; ++i) {
        char path[600];
        snprintf(path, sizeof(path), "%s.%s", prefix, signals[i]);
        vpiHandle object = vpi_handle_by_name(path, NULL);
        if (!object) continue;
        int type = vpi_get(vpiType, object);
        if (type!=vpiReg && type!=vpiNet && type!=vpiIntegerVar && type!=vpiTimeVar) continue;
        if (vpi_get(vpiSize, object)>64) continue;
        s_vpi_value value = {.format=vpiDecStrVal};
        vpi_get_value(object, &value);
        const char *text=value.value.str;
        if (!text || strlen(text)>80) continue;
        int safe=1;
        for (const char *p=text; *p; ++p)
            if (!isdigit((unsigned char)*p) && *p!='-' && *p!='x' && *p!='X'
                    && *p!='z' && *p!='Z') safe=0;
        if (!safe) continue;
        vpi_printf("%s\"%s\":\"%s\"", *first ? "" : ",", path, text);
        *first=0;
    }
}

static PLI_INT32 sample(PLI_BYTE8 *unused) {
    (void)unused;
    s_vpi_time now = {.type=vpiSimTime};
    vpi_get_time(NULL, &now);
    uint64_t ticks=((uint64_t)now.high<<32)|now.low;
    vpi_printf("__RTLFORGE_SNAPSHOT__ {\"simulation_time_ticks\":%llu,"
               "\"time_precision_exponent\":%d,\"controls\":{",
               (unsigned long long)ticks, vpi_get(vpiTimePrecision, NULL));
    int first=1;
    const char *tb_name=getenv("RTLFORGE_SIM_TB_MODULE");
    const char *dut_type=getenv("RTLFORGE_SIM_DUT_MODULE");
    vpiHandle tb=(tb_name && safe_name(tb_name)) ? vpi_handle_by_name((PLI_BYTE8*)tb_name,NULL) : NULL;
    if (tb) {
        controls(tb, &first);
        char task[600];
        snprintf(task,sizeof(task),"%s.check_case",tb_name);
        vpiHandle handle=vpi_handle_by_name(task,NULL);
        if(handle && vpi_get(vpiType,handle)==vpiTask) controls(handle,&first);
        vpiHandle iterator=vpi_iterate(vpiModule,tb), child;
        while(iterator && (child=vpi_scan(iterator))) {
            const char *name=vpi_get_str(vpiDefName,child);
            if(dut_type && name && strcmp(name,dut_type)==0) controls(child,&first);
        }
    }
    vpi_printf("}}\n");
    return 0;
}

static PLI_INT32 final_sample(p_cb_data callback) {
    (void)callback;
    return sample(NULL);
}

static void register_probe(void) {
    s_vpi_systf_data task={0};
    task.type=vpiSysTask;
    task.tfname="$rtlforge_progress";
    task.calltf=sample;
    vpi_register_systf(&task);
    s_cb_data callback={0};
    callback.reason=cbEndOfSimulation;
    callback.cb_rtn=final_sample;
    vpi_register_cb(&callback);
}

void (*vlog_startup_routines[])(void) = {register_probe, NULL};
