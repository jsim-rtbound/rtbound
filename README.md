# rtbound

**Prove a QNX 8.0 robot or medical controller meets its deadlines before it moves — including the priority-inheritance paths that tests rarely hit.**

QNX message passing is synchronous: a client `MsgSend()`s, a server thread `MsgReceive()`s, works on the client's behalf, and `MsgReply()`s. The server thread runs at the client's priority (priority inheritance), and the kernel raises a busy server thread when a higher-priority client becomes SEND-blocked on it. These rules prevent classic priority inversion. They also create timing paths that are easy to miss in design reviews and rarely show up in a test run:

* a **long, low-priority request** (a screen asking the log server for 1,000 events) is **pushed through at safety priority** the moment the safety monitor sends to the same server. Every thread between the two priorities waits for it, including a 1 ms servo loop that never talks to that server at all.
* a channel created with **`_NTO_CHF_FIXED_PRIORITY`** "to stop low-priority clients from boosting the server" makes a high-priority client **wait at the server's low priority**. Every mid-priority thread now runs ahead of the alarm it is waiting for.

rtbound reads a one-page description of your threads and servers and:

| command | what you get |
|---|---|
| `rtbound check system.ini` | a worst-case response-time **bound** for every periodic thread, a **replay** that tries 300 release phasings on the same model, and a line-by-line **why** for every deadline that is not guaranteed |
| `rtbound fix system.ini` | tries the QNX-level fixes (fixed-priority channel on/off, one more receive thread per server, deadline-monotonic priorities) and reports which fix it, which are not enough and **which break another thread** |
| `rtbound probe system.ini -o probe.c` | a QNX 8.0 C program that builds the same structure with real channels and `SCHED_FIFO` threads, runs it, and prints measured worst response times next to the bounds |

Pure Python 3.9+, no dependencies. BSD-3-Clause.

---

## 60 seconds with the cobot example

```ini
; examples/cobot.ini - a collaborative robot arm controller on one core (µs)
[client servo_loop]          ; joint loop, every 1 ms
priority = 50
period   = 1000
wcet     = 150
calls    = enc_srv.read

[client safety_mon]          ; force limits every 5 ms, logs every check
priority = 60
period   = 5000
wcet     = 100
calls    = log_srv.event

[client hmi]                 ; operator screen: "last 1,000 events"
priority = 12
period   = 50000
wcet     = 8000
calls    = log_srv.query

[server log_srv]
threads   = 1
priority  = 10
msg.event = 50
msg.query = 3000
; (planner and enc_srv omitted here; see the file)
```

```text
$ python -m rtbound check examples/cobot.ini
rtbound 0.1.0 - examples/cobot.ini: 4 clients, servers: enc_srv, log_srv
  client       prio    period  deadline    demand  blocking      bound   replayed  verdict
  safety_mon     60   5.00 ms   5.00 ms    150 us   3.00 ms    3.15 ms    3.15 ms  meets
  servo_loop     50   1.00 ms   1.00 ms    190 us   3.00 ms    3.34 ms    3.32 ms  MISSES (replayed)
  planner        30  10.00 ms  10.00 ms   2.00 ms   3.00 ms    6.63 ms    6.56 ms  meets
  hmi            12  50.00 ms  50.00 ms  11.00 ms      0 us   19.40 ms   19.40 ms  meets
  replay (300 phasings) stayed within every bound

why servo_loop takes up to 3.34 ms
      150 us  own computation
       40 us  enc_srv.read served on its behalf (inherits priority 50)
     3.00 ms  blocking: log_srv busy with hmi's query, raised to >= 50 by inheritance
      150 us  1 x safety_mon (150 us)  preempts (higher priority)
  ----------
     3.34 ms  bound   (deadline 1.00 ms)
```

The servo loop never sends to `log_srv`, yet it can be **3.3 ms late**: `hmi`'s 3 ms query is in progress when `safety_mon` sends its log event, the kernel raises the log server thread to 60, and the rest of the query runs above the servo loop. The replay reaches 3.32 ms, so this is a real schedule, not a pessimistic estimate.

```text
$ python -m rtbound fix examples/cobot.ini
missed: servo_loop
  not enough           create enc_srv's channel with _NTO_CHF_FIXED_PRIORITY (priority 10)
  not enough           give enc_srv 2 receive threads
  breaks another       create log_srv's channel with _NTO_CHF_FIXED_PRIORITY (priority 10)
      servo_loop 3.34 ms -> 290 us; but safety_mon 3.15 ms -> 39.94 ms misses
  fixes it             give log_srv 2 receive threads
      servo_loop 3.34 ms -> 340 us
  fixes it             deadline-monotonic priorities: servo_loop=60, safety_mon=50, planner=30, hmi=12
```

The "obvious" fix, a fixed-priority channel on the log server, saves the servo loop and **makes the safety monitor wait at priority 10, behind the planner and even the operator screen, for up to 40 ms**. A second receive thread on `log_srv` fixes it without side effects (`examples/cobot_pool.ini`: every bound drops below its deadline).

## The ventilator example: when the safety measure is the cause

`examples/ventilator.ini` models a pressure loop (2 ms), an alarm monitor (answer due in 5 ms), a 30-second trend graph and a UI. The sensor hub's channel was created with `_NTO_CHF_FIXED_PRIORITY` at priority 20, and the hub reads the oxygen cell through a bus server that the trend graph also uses for a 4 ms block read.

```text
$ python -m rtbound check examples/ventilator.ini
  client       prio    period  deadline    demand  blocking      bound   replayed  verdict
  alarm_mon      45  10.00 ms   5.00 ms    430 us   4.00 ms    5.67 ms    5.34 ms  MISSES (replayed)
  pressure_ctl   40   2.00 ms   2.00 ms    310 us      0 us     510 us     510 us  meets
  ...
why alarm_mon takes up to 5.67 ms
      200 us  own computation
      230 us  sensor_hub.read served at sensor_hub's fixed priority 20
     4.00 ms  blocking: bus_srv busy with trend's block, raised to >= 20 by inheritance
     1.24 ms  4 x pressure_ctl (310 us)  runs while alarm_mon waits at fixed priority 20 (inversion)
```

`rtbound fix` shows that removing the fixed priority repairs the alarm but **pushes the pressure loop from 510 µs to 4.74 ms**, and that a second receive thread on `bus_srv` brings the alarm to 1.05 ms with nothing else broken. With the default 60 test phasings the alarm never looked late; at 300 it does. rtbound reports the bound either way.

## Measure it on QNX 8.0

The bound is only as good as the model. `probe` turns the same file into a QNX program, so you can check the model against the kernel:

```sh
python -m rtbound probe examples/cobot.ini -o probe.c
qcc -Vgcc_ntox86_64 -O2 -o probe probe.c        # QNX SDP 8.0; use -Vgcc_ntoaarch64le for Raspberry Pi 4
# copy to the target (QEMU image from mkqnximage, or hardware) and run as root:
./probe 10
```

What the probe does (see `rtbound/probe.py`):

* every server is a channel from `ChannelCreate()` (with `_NTO_CHF_FIXED_PRIORITY` when the model says so) served by `threads` receive threads;
* every client is a `SCHED_FIFO` thread released by `clock_nanosleep(TIMER_ABSTIME)` that spins for its WCET, then `MsgSend()`s its calls in order;
* server threads spin for the service time, make their nested `MsgSend()` calls and `MsgReply()`;
* all threads are pinned to CPU 0 with `ThreadCtl(_NTO_TCTL_RUNMASK)` because the analysis is for one core; spin loops are calibrated at start-up so preemption stretches them like real work;
* at the end it prints jobs, rtbound's bound, measured worst response time, worst wake-up lateness and deadline misses per client.

CI compiles the generated program for all three examples with `gcc -fsyntax-only -Wall -Wextra -Werror` against `tests/qnx_stub/`, a header that declares only the QNX kernel calls used (signatures from the QNX 8.0 C Library Reference). A real build uses `qcc` and the SDP headers.

## What exactly is modelled

One CPU, preemptive fixed priorities, FIFO within a priority, and these QNX rules:

1. A receive thread runs at the sender's priority, unless the channel has `_NTO_CHF_FIXED_PRIORITY`.
2. Receive queues are ordered by sender priority.
3. When a higher-priority client becomes SEND-blocked and every receive thread is busy, the busy thread is raised to that priority, and the raise follows nested `MsgSend()` calls.
4. A request that passes through a fixed-priority server continues at that server's priority.

The bound is a response-time analysis extended with: server work counted in the client's demand, a blocking term for one in-flight request per lower client that can be raised, an inversion term for clients that run while the analysed client waits at a fixed server's priority, and release jitter for clients that suspend below the analysed level. `docs/MODEL.md` has the equations and the reasoning behind each term.

### How we know the bound holds

* **Textbook cases**: with no servers rtbound gives the classic response-time analysis values.
* **Witnesses**: on both examples the replay reaches the bound to within a few percent. The blocking is a real schedule.
* **Soundness sweep**: 150 random systems (1-3 servers, nested calls, fixed and inheriting channels, 1-2 receive threads, 2-5 clients). 392 client bounds were checked against the replay, and **none was exceeded**. This runs in CI (`tests/test_rtbound.py::Soundness`).

## What it does not do (yet)

* Multicore. The probe pins everything to one CPU for the same reason.
* Interrupts, interrupt service threads, pulses and timers other than the periodic release.
* Kernel overheads: context switch, `MsgSend()` copy cost, clock tick granularity. Add them to WCETs for now, or let the probe show you the gap.
* Adaptive partitioning (APS) budgets.
* WCETs are inputs. rtbound does not measure your code; the probe measures the model.

## Repository layout

```
rtbound/model.py   system file format and loader
rtbound/rta.py     the analysis
rtbound/sim.py     discrete-event replay of the same QNX rules
rtbound/probe.py   QNX 8.0 C program generator
rtbound/cli.py     check / fix / probe
examples/          cobot.ini, cobot_pool.ini, ventilator.ini
tests/             textbook, examples, soundness sweep, probe compile check
docs/MODEL.md      equations
```

Run the tests with `python -m pytest -q` (or `python -m unittest discover -s tests`).
