/* Declarations of the QNX 8.0 kernel calls used by the generated probe.
 * Used ONLY for `gcc -fsyntax-only` in CI on Linux; a real build uses qcc and
 * the SDP headers.  Signatures follow the QNX 8.0 C Library Reference. */
#ifndef RTBOUND_QNX_STUB_NEUTRINO_H
#define RTBOUND_QNX_STUB_NEUTRINO_H
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>
#include <time.h>

typedef long rcvid_t;
#ifndef EOK
#define EOK 0          /* QNX <errno.h> defines EOK */
#endif
struct _msg_info;
struct _clockperiod { uint32_t nsec; int32_t fract; };

#define _NTO_CHF_FIXED_PRIORITY 0x0001u
#define _NTO_SIDE_CHANNEL       0x40000000u
#define _NTO_TCTL_RUNMASK       4

int ChannelCreate(unsigned flags);
int ConnectAttach(uint32_t nd, pid_t pid, int chid, unsigned index, int flags);
long MsgSend(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
rcvid_t MsgReceive(int chid, void *msg, size_t bytes, struct _msg_info *info);
int MsgReply(rcvid_t rcvid, long status, const void *msg, size_t bytes);
int ThreadCtl(int cmd, void *data);
int ClockPeriod(clockid_t id, const struct _clockperiod *newval, struct _clockperiod *old, int reserved);
#endif
