// Test-only exact A0 C protocol, identifiers namespaced to coexist with production.
#include "LegacyAudioMailbox.h"
#include <stdatomic.h>
#include <stdlib.h>
#include <math.h>
struct HE008A0AudioMailbox {
    atomic_flag held;
    atomic_uint_fast64_t progress;
    atomic_uint_fast64_t control;
    HE008A0AudioSnapshot value;
};
HE008A0AudioMailbox *he008_a0_mailbox_create(void) {
    HE008A0AudioMailbox *box = calloc(1, sizeof(*box));
    if (box) {
        atomic_flag_clear(&box->held);
        atomic_init(&box->progress, 0);
        atomic_init(&box->control, 0);
        box->value.expires_at = INFINITY;
    }
    return box;
}
void he008_a0_mailbox_destroy(HE008A0AudioMailbox *box) { free(box); }
void he008_a0_mailbox_publish(HE008A0AudioMailbox *box, HE008A0AudioSnapshot value) {
    while (atomic_flag_test_and_set_explicit(&box->held, memory_order_acquire)) {}
    HE008A0AudioSnapshot prior = box->value;
    if (value.pan == prior.pan && value.proximity == prior.proximity &&
        value.ttc == prior.ttc && value.volume == prior.volume &&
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
void he008_a0_mailbox_earcon(HE008A0AudioMailbox *box, int32_t type) {
    while (atomic_flag_test_and_set_explicit(&box->held, memory_order_acquire)) {}
    box->value.earcon_sequence++;
    box->value.earcon_type = type;
    atomic_flag_clear_explicit(&box->held, memory_order_release);
}
int he008_a0_mailbox_read(HE008A0AudioMailbox *box, HE008A0AudioSnapshot *output) {
    if (atomic_flag_test_and_set_explicit(&box->held, memory_order_acquire)) return 0;
    *output = box->value;
    atomic_flag_clear_explicit(&box->held, memory_order_release);
    return 1;
}


void he008_a0_mailbox_progress(HE008A0AudioMailbox *box) {
    atomic_fetch_add_explicit(&box->progress, 1, memory_order_relaxed);
}
uint64_t he008_a0_mailbox_progress_count(HE008A0AudioMailbox *box) {
    return atomic_load_explicit(&box->progress, memory_order_relaxed);
}
uint64_t he008_a0_mailbox_control_stamp(HE008A0AudioMailbox *box) {
    return atomic_load_explicit(&box->control, memory_order_acquire);
}
