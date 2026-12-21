// Test-only exact A0 C protocol, identifiers namespaced to coexist with production.
#ifndef HE008_A0_AUDIO_MAILBOX_H
#define HE008_A0_AUDIO_MAILBOX_H
#include <stdint.h>
typedef struct {
    float pan, proximity, ttc, volume;
    double expires_at;
    int64_t obstacle_id;
    int32_t active, critical, fault, blur, silenced;
    uint64_t control_stamp;
    uint64_t earcon_sequence;
    int32_t earcon_type;
} HE008A0AudioSnapshot;
typedef struct HE008A0AudioMailbox HE008A0AudioMailbox;
HE008A0AudioMailbox *he008_a0_mailbox_create(void);
void he008_a0_mailbox_destroy(HE008A0AudioMailbox *box);
void he008_a0_mailbox_publish(HE008A0AudioMailbox *box, HE008A0AudioSnapshot value);
void he008_a0_mailbox_earcon(HE008A0AudioMailbox *box, int32_t type);
/* Exactly one try. On contention the renderer keeps its previous coherent value. */
int he008_a0_mailbox_read(HE008A0AudioMailbox *box, HE008A0AudioSnapshot *output);
void he008_a0_mailbox_progress(HE008A0AudioMailbox *box);
uint64_t he008_a0_mailbox_progress_count(HE008A0AudioMailbox *box);
/* Low bit is explicit pause/mute; remaining bits identify the publication. */
uint64_t he008_a0_mailbox_control_stamp(HE008A0AudioMailbox *box);
#endif
