"""Constrained-random Metronome program generator (words are 16-bit ints).

Biased so that programs rarely deadlock: a prologue loads a small PERIOD, a mode
and a polynomial; waits are mostly WAIT.T (which always ends once PERIOD != 0);
branches are short; DLY counts are small; HALT is rare.
"""

PROFILES = ("mixed", "shift", "timer", "control", "data")

_W = {
    #            out in setp wait br jmp djnz ldi ldih addi cmpi alu ldst mfsmts misc sync ctl dly stream
    "mixed":   (10, 8, 4, 6, 7, 4, 3, 5, 2, 3, 3, 8, 4, 6, 8, 5, 2, 4, 3),
    "shift":   (25, 20, 2, 3, 6, 1, 2, 6, 1, 1, 1, 8, 1, 8, 3, 2, 1, 1, 6),
    "timer":   (5, 3, 2, 10, 5, 1, 2, 5, 1, 1, 1, 4, 1, 8, 4, 12, 1, 12, 1),
    "control": (3, 3, 3, 10, 22, 12, 10, 6, 1, 5, 6, 6, 1, 2, 3, 2, 4, 3, 1),
    "data":    (3, 3, 2, 3, 5, 1, 1, 8, 6, 8, 6, 20, 14, 12, 4, 1, 1, 1, 2),
}
_PS = {"mixed": 0.15, "shift": 0.10, "timer": 0.45, "control": 0.10, "data": 0.08}
_NAMES = ("out", "in", "setp", "wait", "br", "jmp", "djnz", "ldi", "ldih", "addi",
          "cmpi", "alu", "ldst", "mfsmts", "misc", "sync", "ctl", "dly", "stream")


class _Ctx:
    def __init__(self, rng, n, profile):
        self.rng = rng
        self.n = n
        self.profile = profile
        self.ps = _PS[profile]
        self.pign = 0.08
        self.i = 0


def _w(op, body, s=0):
    return ((op << 12) | (s << 11) | body) & 0xFFFF


def _S(c):
    return 1 if c.rng.random() < c.ps else 0


def _ign(c, mask):
    r = c.rng
    return (r.getrandbits(16) & mask) if r.random() < c.pign else 0


def _ldi(rd, imm):
    return _w(7, (rd << 8) | (imm & 255))


def _mts(reg, sreg):
    return _w(13, (1 << 10) | (reg << 7) | sreg)


def _small_period(c):
    r = c.rng
    if c.profile == "timer":
        return r.choice((1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 16))
    return r.choice((2, 2, 3, 3, 4, 5, 6, 7, 8, 9, 12))


def _mode(c):
    r = c.rng
    m = 0
    if r.random() < 0.5:
        m |= 1
    if r.random() < 0.35:
        m |= 2
    if r.random() < 0.12:
        m |= 4
    if r.random() < 0.15:
        m |= 8
    if r.random() < 0.25:
        m |= 16
    m |= r.choice((0, 0, 1, 2, 3, 4, 5, 6, 7)) << 5
    return m


def _prologue(c):
    r = c.rng
    out = [_ldi(7, _small_period(c)), _mts(7, 0)]
    if r.random() < 0.4:
        out += [_ldi(7, r.choice((0, 0, 0x40, 0x80, 0xC0, r.getrandbits(8)))), _mts(7, 1)]
    out += [_ldi(7, _mode(c)), _mts(7, 2)]
    poly = r.choice((0x8320, 0xA001, 0x0014, 0x0810, r.getrandbits(16)))
    out += [_ldi(7, poly & 255), _w(8, (7 << 8) | (poly >> 8)), _mts(7, 5)]
    if r.random() < 0.5:
        out += [_w(14, (7 << 8) | 0x40)]
    return out


# ------------------------------------------------------------------ generators
def _g_out(c):
    r = c.rng
    pre = []
    if r.random() < 0.35:
        pre = [_ldi(5, r.getrandbits(8)), _mts(5, 8)]
    w = r.choices((0, 1, 2, 3), (50, 15, 15, 20))[0]
    side = r.choices((0, 1, 2, 3), (55, 15, 15, 15))[0]
    body = (side << 9) | ((r.random() < 0.3) << 8) | ((r.random() < 0.2) << 7) \
        | (r.randrange(4) << 5) | ((r.random() < 0.2) << 4) | (r.randrange(4) << 2) | w
    return pre + [_w(0, body, _S(c))]


def _g_in(c):
    r = c.rng
    w = r.choices((0, 1, 2, 3), (55, 12, 13, 20))[0]
    side = r.choices((0, 1, 2, 3), (60, 13, 13, 14))[0]
    body = (side << 9) | ((r.random() < 0.3) << 8) | ((r.random() < 0.25) << 7) \
        | (r.randrange(4) << 5) | (r.randrange(4) << 2) | w | _ign(c, 0x10)
    return [_w(1, body, _S(c))]


def _g_setp(c):
    r = c.rng
    body = ((r.random() < 0.3) << 10) | (r.getrandbits(5) << 5) | r.getrandbits(5)
    return [_w(2, body, _S(c))]


def _g_wait(c):
    r = c.rng
    cond = r.choices(range(16), (20, 5, 5, 5, 4, 4, 4, 4, 5, 4, 4, 4, 4, 5, 4, 4))[0]
    cond |= 16 if r.random() < 0.3 else 0
    s = 1 if r.random() < c.ps * 0.5 else 0
    t = 0 if (cond & 15) == 0 and not cond & 16 else (1 if r.random() < 0.85 else 0)
    if s and (cond & 15) not in (0, 1, 2, 3):
        s = 0
    body = (t << 5) | cond | _ign(c, 0x7C0)
    return [_w(3, body, s)]


def _g_br(c):
    r = c.rng
    cond = r.getrandbits(5)
    if r.random() < 0.7:
        off = r.randrange(-6, 9)
    else:
        off = r.randrange(-64, 64)
    if off == 0:
        off = r.choice((1, 2, -1))
    if cond == 0 and off < 0:
        off = -off      # an unconditional backward branch would spin for ever
    return [_w(4, ((off & 0x7F) << 5) | cond)]


def _near(c, span=16):
    r = c.rng
    n = max(c.n, 1)
    back = span if r.random() < 0.1 else 0   # mostly forward, so programs keep moving
    return (c.i + 1 + r.randrange(-back, span + 1)) % n


def _g_jmp(c):
    r = c.rng
    k = r.choices((0, 1, 2, 3), (40, 25, 20, 15))[0]
    s = _S(c)
    if k == 3:
        tgt = _near(c, 24)
        return [_ldi(6, tgt & 255), _w(5, (3 << 9) | 6 | _ign(c, 0x1F8), s)] \
            if tgt < 256 else [_w(5, (0 << 9) | tgt, s)]
    addr = _near(c)
    if k == 2:
        addr = _ign(c, 0x1FF)
    return [_w(5, (k << 9) | addr, s)]


def _g_djnz(c):
    """A counted loop whose counter is loaded outside the body, or a short forward branch."""
    r = c.rng
    rd = r.randrange(8)
    if r.random() < 0.7:
        body = [_ldi(r.choice([x for x in range(8) if x != rd]), r.getrandbits(8))
                for _ in range(r.randrange(0, 3))]
        body += [w for w in _g_out(c) + _g_in(c) if (w >> 12) < 2 and r.random() < 0.6]
        off = -len(body)
        pre = [_ldi(rd, r.randrange(1, 6))] + body
        return pre + [_w(6, (rd << 8) | (off & 255) if off else (rd << 8) | 1, _S(c))]
    off = r.randrange(1, 12) if r.random() < 0.85 else r.randrange(-128, 128)
    return [_w(6, (rd << 8) | (off & 255), _S(c))]


def _g_stream(c):
    """Automatic pull/push idioms, where most of the FIFO corner cases are."""
    r = c.rng
    x = r.random()
    if x < 0.15:
        # run length at its ceiling: full shifter of equal bits, counter preset to 6 or 7, counted 1-bit shifts
        return ([_ldi(7, r.choice((0, 255))), _mts(7, 8), _ldi(7, 8), _w(8, (7 << 8) | r.choice((6, 7))), _mts(7, 12)]
                + [_w(0, 1 << 7)] * r.randrange(3, 6))
    if x < 0.25:
        # events arriving while WAIT evt consumes the previous one
        return [_w(14, (7 << 8) | 15)] * r.randrange(2, 5) + [_w(3, 13)] * r.randrange(1, 3)
    out = [_ldi(7, (_mode(c) | 2) & (0xFB if r.random() < 0.6 else 0xFF)), _mts(7, 2)]
    for _ in range(r.randrange(1, 4)):
        x = r.random()
        if x < 0.45:
            shift = _w(0, (r.random() < 0.5) << 8 | r.choice((0, 0, 1, 2)), _S(c))
            out += [shift, _w(4, ((-1 & 0x7F) << 5) | 16 | 11)]      # br !oe, back to the shift
        elif x < 0.65:
            # shift counters rewritten around the automatic pull
            out += [_ldi(7, r.choice((0, 1, 4, 8))), _w(0, r.choice((1, 2))), _mts(7, 12), _mts(7, 12)]
        elif x < 0.8:
            out += [_w(14, (2 << 8)), _w(4, (2 << 5) | 15)]           # pull; br tag
        else:
            out += [_w(14, (3 << 8) | r.getrandbits(1))]
    return out


def _imm(c):
    r = c.rng
    return r.randrange(16) if r.random() < 0.5 else r.getrandbits(8)


def _g_ldi(c):
    return [_w(7, (c.rng.randrange(8) << 8) | _imm(c), _S(c))]


def _g_ldih(c):
    return [_w(8, (c.rng.randrange(8) << 8) | c.rng.getrandbits(8), _S(c))]


def _g_addi(c):
    r = c.rng
    imm = r.choice((1, 1, 2, 255, 254, 128, 127, 0)) if r.random() < 0.6 else r.getrandbits(8)
    return [_w(9, (r.randrange(8) << 8) | imm, _S(c))]


def _g_cmpi(c):
    return [_w(10, (c.rng.randrange(8) << 8) | _imm(c), _S(c))]


def _g_alu(c):
    r = c.rng
    fn = r.randrange(16) if r.random() < 0.95 else r.choice((14, 15))
    body = (fn << 6) | (r.randrange(8) << 3) | r.randrange(8) | _ign(c, 0x400)
    return [_w(11, body, _S(c))]


def _g_ldst(c):
    r = c.rng
    body = ((r.random() < 0.5) << 10) | (r.randrange(8) << 7) | (r.randrange(8) << 4) | r.randrange(16)
    return [_w(12, body, _S(c))]


def _g_mfsmts(c):
    r = c.rng
    to = 1 if r.random() < 0.5 else 0
    sreg = r.randrange(16)
    reg = r.randrange(8)
    if to and sreg == 0:
        return [_ldi(7, _small_period(c)), _mts(7, 0)]
    if to and sreg == 2:
        return [_ldi(7, _mode(c)), _mts(7, 2)]
    if to and sreg == 12:
        return [_ldi(7, r.getrandbits(8)), _mts(7, 12)]
    body = (to << 10) | (reg << 7) | sreg | _ign(c, 0x70)
    return [_w(13, body, _S(c))]


def _g_misc(c):
    r = c.rng
    sub = r.choices((0, 1, 2, 3, 4, 5), (8, 12, 8, 9, 8, 9))[0]
    if sub == 0:
        arg = _ign(c, 0xFF)
    elif sub == 1:
        arg = r.getrandbits(5) | _ign(c, 0xE0)
    elif sub == 2:
        arg = _ign(c, 0xFF)
    elif sub == 3:
        arg = r.getrandbits(1) | _ign(c, 0xFE)
    else:
        arg = r.randrange(8) | _ign(c, 0xF8)
    return [_w(14, (sub << 8) | arg, _S(c))]


def _g_sync(c):
    r = c.rng
    if r.random() < 0.3:
        arg = 0x80 | r.randrange(4) | _ign(c, 0x7C)
    else:
        arg = r.choice((0, 1, 2, 3, 4, 5, 6, 8, 12, r.randrange(128)))
    return [_w(14, (6 << 8) | arg, _S(c))]


def _g_ctl(c):
    r = c.rng
    arg = 0
    for b, p in ((0, .2), (1, .2), (2, .2), (3, .2), (4, .15), (5, .1), (6, .15)):
        if r.random() < p:
            arg |= 1 << b
    if r.random() < (0.01 if c.profile == "control" else 0.004):
        arg |= 0x80
    return [_w(14, (7 << 8) | arg, _S(c))]


def _g_dly(c):
    r = c.rng
    t = 1 if r.random() < (0.4 if c.profile == "timer" else 0.25) else 0
    x = r.random()
    n = r.randrange(0, 7) if x < 0.7 else (r.randrange(7, 31) if x < 0.95 else r.getrandbits(8))
    return [_w(15, (t << 8) | n | _ign(c, 0xE00) | _ign(c, 0x800))]


_GENS = (_g_out, _g_in, _g_setp, _g_wait, _g_br, _g_jmp, _g_djnz, _g_ldi, _g_ldih,
         _g_addi, _g_cmpi, _g_alu, _g_ldst, _g_mfsmts, _g_misc, _g_sync, _g_ctl, _g_dly, _g_stream)


def random_program(rng, n=512, profile="mixed"):
    """Return a list of n 16-bit instruction words."""
    if profile not in _W:
        raise ValueError("unknown profile %r" % (profile,))
    c = _Ctx(rng, n, profile)
    words = _prologue(c)
    weights = _W[profile]
    while len(words) < n:
        c.i = len(words)
        g = rng.choices(_GENS, weights)[0]
        words.extend(g(c))
    return [w & 0xFFFF for w in words[:n]]
