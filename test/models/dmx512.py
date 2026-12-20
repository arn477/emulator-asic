"""DMX512-A (ANSI E1.11) receiver model, written from the standard, independent of sw/ and fw/.

Source (fetched and read): ANSI E1.11-2008 (R2018), "USITT DMX512-A", ESTA, free download at
https://tsp.esta.org/tsp/documents/docs/ANSI-ESTA_E1-11_2008R2018.pdf  (the 2004 edition, E1-11.pdf on the same site, has the same values).
Clause 8.2 / table 5: slot = start bit (low), 8 data bits LSB first, 2 stop bits (high). Clause 8.3, 8.4, 8.8-8.10 and
tables 6 (transmitter output) and 7 (receiver input):

                                    transmitter (table 6)      receiver (table 7)
  bit rate / bit time               245..255 kbit/s, 3.92..4.08 us   same
  1  SPACE for BREAK                >= 92 us (typical 176)     >= 88 us
  2  MARK after BREAK (MAB)         >= 12 us                   >= 8 us
  9  MARK time between slots        0 .. < 1 s                 0 .. < 1 s
 10  MARK before BREAK              0 .. < 1 s                 0 .. < 1 s
 11/13 break-to-break, packet time  >= 1204 us, <= 1 s         >= 1196 us, <= 1.25 s

dmx_decode is pure Python (no simulator); DmxReceiver watches a chip pin from a cocotb test.
"""
try:
    import cocotb
    from cocotb.triggers import Timer, First, Event
    from cocotb.utils import get_sim_time
except Exception:  # pure self-test without cocotb
    cocotb = Timer = First = Event = get_sim_time = None

BIT_PS = 4_000_000            # 250 kbaud
BREAK_RX_MIN_US = 88          # receivers must accept this much
BREAK_TX_MIN_US = 92          # transmitters must send at least this
MAB_RX_MIN_US = 8             # receivers must accept this much
MAB_TX_MIN_US = 12
PACKET_MIN_US = 1204          # break start to the next break start
MARK_MAX_US = 1_000_000       # between slots
BIT_TOL = 0.02                # bit time 3.92..4.08 us = +-2 % (table 6)


def dmx_decode(edges, t_end, init=1):
    """edges: [(t_ps, level)] of the line, init: level before the first edge, t_end: end of the capture (ps).
    -> list of packets {break_us, mab_us, start_ps, slots: [bytes], errors: [str]}. Slots that were not
    finished by t_end are ignored. A packet with errors stays in the list, the error strings say what is wrong."""
    # run-length view: (level, t_from, t_to)
    runs, level, t = [], init, None
    for te, lv in edges:
        if lv == level:
            continue
        if t is not None:
            runs.append((level, t, te))
        level, t = lv, te
    if t is not None:
        runs.append((level, t, t_end))

    def level_at(ts):
        v = init
        for te, lv in edges:
            if te > ts:
                break
            v = lv
        return v

    packets, cur, errors, i = [], None, [], 0
    while i < len(runs):
        lv, a, b = runs[i]
        if lv == 1:                       # a mark we did not expect (the one after the last slot): skip
            i += 1
            continue
        if (b - a) / 1e6 >= BREAK_RX_MIN_US:                       # BREAK: a low run no slot can contain (<= 9 bits)
            cur = dict(break_us=(b - a) / 1e6, mab_us=None, start_ps=a, slots=[], errors=[])
            packets.append(cur)
            if i + 1 < len(runs) and runs[i + 1][0] == 1:
                cur["mab_us"] = (runs[i + 1][2] - runs[i + 1][1]) / 1e6
                if cur["mab_us"] < MAB_RX_MIN_US:
                    cur["errors"].append(f"MAB {cur['mab_us']:.2f} us below the receiver minimum {MAB_RX_MIN_US}")
                i += 2
            else:
                i += 1
            continue
        if cur is None:
            errors.append(f"low pulse of {(b - a) / 1e6:.1f} us before any break")
            i += 1
            continue
        t0 = a                                                    # start edge of a slot: sample the grid
        if t0 + 11 * BIT_PS > t_end:
            break
        bits = [level_at(int(t0 + (k + 0.5) * BIT_PS)) for k in range(11)]
        if bits[0] != 0 or bits[9] != 1 or bits[10] != 1:
            cur["errors"].append(f"slot {len(cur['slots'])}: framing {bits}")
        cur["slots"].append(sum(bits[1 + k] << k for k in range(8)))
        # every edge inside the slot must sit on the bit grid
        for te, lv in edges:
            if t0 < te < t0 + 10.5 * BIT_PS:
                k = max(1, round((te - t0) / BIT_PS))      # the edge is k bit times after the start edge
                off = abs(te - t0 - k * BIT_PS)
                if off > k * BIT_TOL * BIT_PS:             # a bit time inside 3.92..4.08 us puts it within k * 2 %
                    cur["errors"].append(f"slot {len(cur['slots']) - 1}: edge {off / 1000:.0f} ns off the 4 us grid (limit 2 % per bit)")
        while i < len(runs) and runs[i][1] < t0 + 10.5 * BIT_PS:   # skip the runs of this slot
            i += 1
        # the next run is a low one: the next slot or the next break; the mark in front of it must be <= 1 s
        if i < len(runs) and runs[i][1] - (t0 + 11 * BIT_PS) > MARK_MAX_US * 1e6:
            cur["errors"].append("mark between slots longer than 1 s")
    return packets + ([dict(break_us=None, mab_us=None, start_ps=0, slots=[], errors=errors)] if errors else [])


def check_packet_timing(packets):
    """Transmitter limits on a decoded list: -> [error]."""
    errs = []
    for k, p in enumerate(packets):
        if p["break_us"] is None:
            continue
        if p["break_us"] < BREAK_TX_MIN_US:
            errs.append(f"packet {k}: break {p['break_us']:.1f} us < {BREAK_TX_MIN_US}")
        if p["mab_us"] is None or p["mab_us"] < MAB_TX_MIN_US:
            errs.append(f"packet {k}: MAB {p['mab_us']} us < {MAB_TX_MIN_US}")
        errs += [f"packet {k}: {e}" for e in p["errors"]]
        if k + 1 < len(packets):
            d = (packets[k + 1]["start_ps"] - p["start_ps"]) / 1e6
            if d < PACKET_MIN_US:
                errs.append(f"packet {k}: break to break {d:.1f} us < {PACKET_MIN_US}")
    return errs


class DmxReceiver:
    """Passive receiver on a chip output pin: records every edge, decodes on demand."""

    def __init__(self, chip, pin):
        self.chip, self.pin = chip, pin
        self.edges = []
        self._ev = Event()
        self._task = cocotb.start_soon(self._mon())

    async def _mon(self):
        while True:
            await self.chip.pin_change(self.pin)
            self.edges.append((int(get_sim_time("ps")), self.chip.pin(self.pin)))
            self._ev.set()

    def packets(self):
        return dmx_decode(self.edges, int(get_sim_time("ps")))
