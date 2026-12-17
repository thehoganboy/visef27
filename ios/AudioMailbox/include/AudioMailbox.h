#ifndef HE_AUDIO_MAILBOX_H
#define HE_AUDIO_MAILBOX_H
#include <stdint.h>
typedef struct {
    float pan, proximity, ttc, volume;
    int64_t obstacle_id;
    int32_t active, critical, fault, blur;
    uint64_t earcon_sequence;
    int32_t earcon_type;
} HEAudioSnapshot;
typedef struct HEAudioMailbox HEAudioMailbox;
HEAudioMailbox *he_mailbox_create(void);
void he_mailbox_destroy(HEAudioMailbox *box);
void he_mailbox_publish(HEAudioMailbox *box, HEAudioSnapshot value);
void he_mailbox_earcon(HEAudioMailbox *box, int32_t type);
/* Exactly one try. On contention the renderer keeps its previous coherent value. */
int he_mailbox_read(HEAudioMailbox *box, HEAudioSnapshot *output);
void he_mailbox_progress(HEAudioMailbox *box);
uint64_t he_mailbox_progress_count(HEAudioMailbox *box);
#endif
