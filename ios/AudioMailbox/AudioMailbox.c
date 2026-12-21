#include "AudioMailbox.h"
#include <stdatomic.h>
#include <stdlib.h>
#include <math.h>
struct HEAudioMailbox {
    atomic_flag held;
    atomic_uint_fast64_t progress;
    atomic_uint_fast64_t control;
    HEAudioSnapshot value;
};
HEAudioMailbox *he_mailbox_create(void) {
    HEAudioMailbox *box = calloc(1, sizeof(*box));
    if (box) {
        atomic_flag_clear(&box->held);
        atomic_init(&box->progress, 0);
        atomic_init(&box->control, 0);
        box->value.expires_at = INFINITY;
    }
    return box;
}
void he_mailbox_destroy(HEAudioMailbox *box) { free(box); }
void he_mailbox_publish(HEAudioMailbox *box, HEAudioSnapshot value) {
    while (atomic_flag_test_and_set_explicit(&box->held, memory_order_acquire)) {}
    HEAudioSnapshot prior = box->value;
    if (value.pan == prior.pan && value.proximity == prior.proximity &&
        value.ttc == prior.ttc && value.volume == prior.volume &&
        (value.distance_cm == prior.distance_cm || (isnan(value.distance_cm) && isnan(prior.distance_cm))) &&
        value.adaptive_eligible == prior.adaptive_eligible &&
        (value.warning_evidence_at == prior.warning_evidence_at || (isnan(value.warning_evidence_at) && isnan(prior.warning_evidence_at))) &&
        value.expires_at == prior.expires_at && value.obstacle_id == prior.obstacle_id &&
        value.active == prior.active && value.critical == prior.critical &&
        value.fault == prior.fault && value.blur == prior.blur && value.silenced == prior.silenced) {
        atomic_flag_clear_explicit(&box->held, memory_order_release);
        return;
    }
    value.control_stamp = ((prior.control_stamp & ~UINT64_C(1)) + 2) | (value.silenced != 0);
    /* Invalidate a cached render snapshot before changing the protected payload. */
    atomic_store_explicit(&box->control, value.control_stamp, memory_order_release);
    value.earcon_sequence = box->value.earcon_sequence;
    value.earcon_type = box->value.earcon_type;
    box->value = value;
    atomic_flag_clear_explicit(&box->held, memory_order_release);
}
void he_mailbox_earcon(HEAudioMailbox *box, int32_t type) {
    while (atomic_flag_test_and_set_explicit(&box->held, memory_order_acquire)) {}
    box->value.earcon_sequence++;
    box->value.earcon_type = type;
    atomic_flag_clear_explicit(&box->held, memory_order_release);
}
int he_mailbox_read(HEAudioMailbox *box, HEAudioSnapshot *output) {
    if (atomic_flag_test_and_set_explicit(&box->held, memory_order_acquire)) return 0;
    *output = box->value;
    atomic_flag_clear_explicit(&box->held, memory_order_release);
    return 1;
}


void he_mailbox_progress(HEAudioMailbox *box) {
    atomic_fetch_add_explicit(&box->progress, 1, memory_order_relaxed);
}
uint64_t he_mailbox_progress_count(HEAudioMailbox *box) {
    return atomic_load_explicit(&box->progress, memory_order_relaxed);
}
uint64_t he_mailbox_control_stamp(HEAudioMailbox *box) {
    return atomic_load_explicit(&box->control, memory_order_acquire);
}
