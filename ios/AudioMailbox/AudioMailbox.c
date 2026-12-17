#include "AudioMailbox.h"
#include <stdatomic.h>
#include <stdlib.h>
struct HEAudioMailbox {
    atomic_flag held;
    atomic_uint_fast64_t progress;
    HEAudioSnapshot value;
};
HEAudioMailbox *he_mailbox_create(void) {
    HEAudioMailbox *box = calloc(1, sizeof(*box));
    if (box) { atomic_flag_clear(&box->held); atomic_init(&box->progress, 0); }
    return box;
}
void he_mailbox_destroy(HEAudioMailbox *box) { free(box); }
void he_mailbox_publish(HEAudioMailbox *box, HEAudioSnapshot value) {
    while (atomic_flag_test_and_set_explicit(&box->held, memory_order_acquire)) {}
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
