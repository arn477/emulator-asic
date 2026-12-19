"""Cycle-accurate golden model of the Metronome protocol-emulator chip.

Written only from docs/ISA.md (no RTL consulted).  Python 3.11+, stdlib only.

Usage::

    c = Cluster()
    c.mem[0][0:3] = [...]            # program words (16 bit)
    c.step(run=[1, 0, 0, 0], ins=[0, 0, 0, 0])

``ins[k]`` is the already synchronised 4-bit input vector (bit0 = in0 ... bit3 = in3)
of lane k that is visible to instructions during this cycle.

Architectural state order (``Lane.ARCH_FIELDS`` / ``Lane.arch()``):
the 32-bit crc/poly are whole, r0..r7 are flattened, ``tx``/``rx`` are tuples of
9-bit entries (oldest first), ``state`` is one of "IDLE","FETCH","EXEC","MEM2".
``in0_prev`` and the internal instruction latch are deliberately not in ``arch()``.

Modelling choices where the spec is silent are marked ``# AMBIGUITY`` .
"""

M16 = 0xFFFF
REV8 = [int(format(i, "08b")[::-1], 2) for i in range(256)]

_NOPULL_MTS_OSR_MASK = 0x040F  # bit10 (to) and sreg field of an MTS


class Lane:
    ARCH_FIELDS = (
        "state", "pc", "r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7",
        "Z", "C", "lr", "osr", "ocnt", "otag", "isr", "icnt", "bit_", "lvl",
        "run", "crc", "poly", "out", "oe", "period", "frac", "tcnt", "acc",
        "pend", "mode", "dact", "dcnt", "late", "irq", "evt", "halted", "now",
        "tx", "rx",
    )

    def __init__(self, idx=0):
        self.lane = idx
        self.mem = [0] * 512
        self.in0_prev = 0
        self.cov = None  # optional set; receives (op, subop) keys at every issue
        self.reset()

    def reset(self):
        """lrst: everything but memory and in0_prev, FIFOs included."""
        self.state = "IDLE"
        self.pc = 0
        self.r = [0] * 8
        self.Z = 0
        self.C = 0
        self.lr = 0
        self.osr = 0
        self.ocnt = 0
        self.otag = 0
        self.isr = 0
        self.icnt = 0
        self.bit_ = 0
        self.lvl = 0
        self.run = 0
        self.crc = 0
        self.poly = 0
        self.out = 0
        self.oe = 0
        self.period = 0
        self.frac = 0
        self.tcnt = 0
        self.acc = 0
        self.pend = 0
        self.mode = 0
        self.dact = 0
        self.dcnt = 0
        self.late = 0
        self.irq = 0
        self.evt = 0
        self.halted = 0
        self.now = 0
        self.tx = []
        self.rx = []
        self.ir = 0       # instruction latch (not architectural)
        self._ma = 0      # LD/ST address held between EXEC and MEM2

    def arch(self):
        return (
            self.state, self.pc, *self.r,
            self.Z, self.C, self.lr, self.osr, self.ocnt, self.otag, self.isr,
            self.icnt, self.bit_, self.lvl, self.run, self.crc, self.poly,
            self.out, self.oe, self.period, self.frac, self.tcnt, self.acc,
            self.pend, self.mode, self.dact, self.dcnt, self.late, self.irq,
            self.evt, self.halted, self.now, tuple(self.tx), tuple(self.rx),
        )

    # ------------------------------------------------------------------ helpers
    def _cond(self, c, ins, edge, rxfull):
        k = c & 15
        if k == 0:
            v = 1
        elif k == 1:
            v = self.Z
        elif k == 2:
            v = self.C
        elif k == 3:
            v = self.icnt == 0
        elif k <= 7:
            v = (ins >> (k - 4)) & 1
        elif k == 8:
            v = edge
        elif k == 9:
            v = len(self.tx) > 0
        elif k == 10:
            v = not rxfull
        elif k == 11:
            v = self.ocnt == 0 and not ((self.mode & 2) and not self.otag and self.tx)
        elif k == 12:
            v = self.run == (self.mode >> 5)
        elif k == 13:
            v = self.evt
        elif k == 14:
            v = self.bit_
        else:
            v = self.otag
        return bool(v) != bool(c & 16)

    def _crc_step(self, b):
        c = self.crc
        self.crc = (c >> 1) ^ (self.poly if (c ^ b) & 1 else 0)

    def _run_step(self, b, mode):
        if mode & 16:
            self.run = min(self.run + 1, 7) if b == self.bit_ else 1
        else:
            self.run = min(self.run + 1, 7) if b else 0

    def _sr_read(self, i, ins):
        if i == 0:
            return self.period
        if i == 1:
            return self.frac
        if i == 2:
            return self.mode
        if i == 3:
            return self.crc & M16
        if i == 4:
            return self.crc >> 16
        if i == 5:
            return self.poly & M16
        if i == 6:
            return self.poly >> 16
        if i == 7:
            return self.lr
        if i == 8:
            return self.osr
        if i == 9:
            return self.isr
        if i == 10:
            return self.now
        if i == 11:
            return (self.oe << 9) | (self.out << 4) | (ins & 15)
        if i == 12:
            return (self.run << 8) | (self.icnt << 4) | self.ocnt
        if i == 13:
            return (self.late << 2) | self.lane
        return 0

    def _sr_write(self, i, v):
        if i == 0:
            self.period = v
        elif i == 1:
            self.frac = v & 255
        elif i == 2:
            self.mode = v & 255
        elif i == 3:
            self.crc = (self.crc & 0xFFFF0000) | v
        elif i == 4:
            self.crc = (self.crc & 0xFFFF) | (v << 16)
        elif i == 5:
            self.poly = (self.poly & 0xFFFF0000) | v
        elif i == 6:
            self.poly = (self.poly & 0xFFFF) | (v << 16)
        elif i == 7:
            self.lr = v & 511
        elif i == 8:
            self.osr = v & 255
            self.ocnt = 8
            self.otag = (v >> 8) & 1
        elif i == 9:
            self.isr = v & 255
        elif i == 12:
            self.ocnt = v & 15
            self.icnt = (v >> 4) & 15
            self.run = (v >> 8) & 7

    def _side(self, ir, out):
        side = (ir >> 9) & 3
        if side == 1:
            return out & ~16
        if side == 2:
            return out | 16
        if side == 3:
            return out ^ 16
        return out

    def _out(self, ir, mode):
        w = ir & 3
        code = (ir >> 5) & 3
        out = self.out
        if w == 0 or w == 3:
            slot = (ir >> 2) & 3
            if w == 3:
                b = self.bit_ ^ 1
            else:
                osr = self.osr
                if mode & 1:
                    b = osr >> 7
                    self.osr = (osr << 1) & 255
                else:
                    b = osr & 1
                    self.osr = osr >> 1
                oc = self.ocnt
                self.ocnt = 0 if oc <= 1 else oc - 1
            cur = (out >> slot) & 1
            if code == 0:
                v = b
            elif code == 1:
                v = b ^ 1
            elif code == 2:
                v = cur if b else cur ^ 1
            else:
                v = cur ^ 1 if b else cur
            out = (out & ~(1 << slot)) | (v << slot)
            if ir & 16:
                o = slot ^ 1
                out = (out & ~(1 << o)) | ((v ^ 1) << o)
            if ir & 0x100:
                self._crc_step(b)
            if ir & 0x80:
                self._run_step(b, mode)
            self.bit_ = b
        else:
            n = 2 if w == 1 else 4
            m = (1 << n) - 1
            osr = self.osr
            if mode & 1:
                d = (osr >> (8 - n)) & m
                self.osr = (osr << n) & 255
            else:
                d = osr & m
                self.osr = osr >> n
            oc = self.ocnt
            self.ocnt = 0 if oc <= n else oc - n
            out = (out & ~m) | ((d ^ m) if code == 1 else d)
            self.bit_ = d & 1
        self.out = self._side(ir, out)

    def _in(self, ir, ins, mode):
        """Returns the value to push (9 bit) or -1."""
        w = ir & 3
        code = (ir >> 5) & 3
        push = -1
        if w == 0 or w == 3:
            x = (ins >> ((ir >> 2) & 3)) & 1
            if code == 0:
                b = x
            elif code == 1:
                b = x ^ 1
            elif code == 2:
                b = 1 if x == self.lvl else 0
            else:
                b = 1 if x != self.lvl else 0
            self.lvl = x
            if ir & 0x100:
                self._crc_step(b)
            if ir & 0x80:
                self._run_step(b, mode)
            self.bit_ = b
            n = 1
            d = b
        else:
            n = 2 if w == 1 else 4
            m = (1 << n) - 1
            d = ins & m
            if code == 1:
                d ^= m
            self.bit_ = d & 1
        if w != 3:
            isr = self.isr
            if mode & 1:
                isr = ((isr << n) | d) & 255
            else:
                isr = (isr >> n) | (d << (8 - n))
            self.isr = isr
            if self.icnt + n >= 8:
                self.icnt = 0
                if mode & 4:
                    push = isr
            else:
                self.icnt += n
        self.out = self._side(ir, self.out)
        return push

    # --------------------------------------------------------------------- step
    def step(self, go_run, ins, rxfull=False, clr_late=0, clr_irq=0):
        """Advance one clock.  Returns (push, evtset): push is a 9-bit value to
        push into the RX side (or -1); evtset is a 4-bit mask of evt to set."""
        in0 = ins & 1
        edge = in0 != self.in0_prev
        self.in0_prev = in0
        go = bool(go_run) and not self.halted
        state = self.state
        mem = self.mem
        push = -1
        evtset = 0
        consume = False
        timeout = False
        sync_ph = -1
        irq_set = 0
        nopull = False
        period = self.period
        mode = self.mode
        tcnt = self.tcnt
        pend = self.pend
        frac = self.frac
        acc = self.acc
        ocnt0 = self.ocnt
        otag0 = self.otag
        tick = period != 0 and tcnt == 0

        if state == "IDLE":
            if go:
                self.state = "FETCH"
        elif state == "FETCH":
            self.ir = mem[self.pc]
            self.state = "EXEC"
        elif state == "MEM2":
            ir = self.ir
            rd = (ir >> 7) & 7
            self.ir = mem[self.pc]
            if not ir & 0x400:
                self.r[rd] = mem[self._ma]
            self.state = "EXEC"
        elif not go:  # EXEC
            self.state = "IDLE"
        else:  # EXEC and go: evaluate the instruction
            ir = self.ir
            op = ir >> 12
            pc = self.pc
            r = self.r
            npc = (pc + 1) & 511
            s = (ir >> 11) & 1 if (op != 4 and op != 15) else 0
            tp = tick or pend
            gate = (not s) or tp
            issue = False
            nstate = "EXEC"
            sub = 0

            if op == 0:
                w = ir & 3
                sub = w
                if gate and (w == 3 or self.ocnt):
                    issue = True
                    self._out(ir, mode)
            elif op == 1:
                w = ir & 3
                sub = w
                if gate:
                    n = (1, 2, 4, 1)[w]
                    if w == 3 or not ((mode & 4) and self.icnt + n >= 8 and rxfull):
                        issue = True
                        push = self._in(ir, ins, mode)
            elif op == 2:
                sub = (ir >> 10) & 1
                if gate:
                    issue = True
                    mask = (ir >> 5) & 31
                    val = ir & 31
                    if sub:
                        self.oe = (self.oe & ~mask) | (val & mask)
                    else:
                        self.out = (self.out & ~mask) | (val & mask)
            elif op == 3:
                c = self._cond(ir & 31, ins, edge, rxfull)
                t = (ir >> 5) & 1
                if s:
                    issue = c and tp
                elif t:
                    sub = 1
                    if c:
                        issue = True
                        self.Z = 0
                    elif tp:
                        issue = True
                        self.Z = 1
                        consume = True
                        timeout = True
                else:
                    issue = c
                if issue and (ir & 31) == 13:
                    self.evt = 0
            elif op == 4:
                issue = True
                if self._cond(ir, ins, edge, rxfull):
                    off = (ir >> 5) & 0x7F
                    if off & 0x40:
                        off -= 128
                    npc = (pc + off) & 511
            elif op == 5:
                sub = (ir >> 9) & 3
                if gate:
                    issue = True
                    if sub == 0:
                        npc = ir & 511
                    elif sub == 1:
                        self.lr = npc
                        npc = ir & 511
                    elif sub == 2:
                        npc = self.lr
                    else:
                        npc = r[ir & 7] & 511
            elif op == 6:
                if gate:
                    issue = True
                    rd = (ir >> 8) & 7
                    v = (r[rd] - 1) & M16
                    r[rd] = v
                    if v:
                        off = ir & 255
                        if off & 128:
                            off -= 256
                        npc = (pc + off) & 511
            elif op == 7:
                if gate:
                    issue = True
                    r[(ir >> 8) & 7] = ir & 255
            elif op == 8:
                if gate:
                    issue = True
                    rd = (ir >> 8) & 7
                    r[rd] = (r[rd] & 255) | ((ir & 255) << 8)
            elif op == 9:
                if gate:
                    issue = True
                    rd = (ir >> 8) & 7
                    imm = ir & 255
                    if imm & 128:
                        imm += 0xFF00
                    t = r[rd] + imm
                    res = t & M16
                    r[rd] = res
                    self.C = (t >> 16) & 1
                    self.Z = 1 if res == 0 else 0
            elif op == 10:
                if gate:
                    issue = True
                    a = r[(ir >> 8) & 7]
                    imm = ir & 255
                    self.Z = 1 if a == imm else 0
                    self.C = 1 if a >= imm else 0
            elif op == 11:
                sub = (ir >> 6) & 15
                if gate:
                    issue = True
                    rd = (ir >> 3) & 7
                    a = r[rd]
                    b = r[ir & 7]
                    fn = sub
                    write = True
                    carry = -1
                    if fn == 0:
                        res = b
                    elif fn == 1:
                        t = a + b
                        res = t & M16
                        carry = t >> 16
                    elif fn == 2 or fn == 6:
                        res = (a - b) & M16
                        carry = 1 if a >= b else 0
                        write = fn == 2
                    elif fn == 3 or fn == 7:
                        res = a & b
                        write = fn == 3
                    elif fn == 4:
                        res = a | b
                    elif fn == 5:
                        res = a ^ b
                    elif fn == 8:
                        res = (b << 1) & M16
                        carry = b >> 15
                    elif fn == 9:
                        res = b >> 1
                        carry = b & 1
                    elif fn == 10:
                        res = ((b << 1) | self.bit_) & M16
                        carry = b >> 15
                    elif fn == 11:
                        res = ~b & M16
                    elif fn == 12:
                        res = ((b & 255) << 8) | (b >> 8)
                    elif fn == 13:
                        res = REV8[b & 255]
                    else:
                        res = -1
                    if res >= 0:
                        if write:
                            r[rd] = res
                        self.Z = 1 if res == 0 else 0
                        if carry >= 0:
                            self.C = carry
            elif op == 12:
                sub = (ir >> 10) & 1
                if gate:
                    issue = True
                    nstate = "MEM2"
                    self._ma = (r[(ir >> 4) & 7] + (ir & 15)) & 511
                    if sub:
                        mem[self._ma] = r[(ir >> 7) & 7]
            elif op == 13:
                sub = (ir >> 10) & 1
                if gate:
                    issue = True
                    reg = (ir >> 7) & 7
                    sr = ir & 15
                    if sub:
                        self._sr_write(sr, r[reg])
                    else:
                        r[reg] = self._sr_read(sr, ins)
                if sub and (ir & 15) == 8:
                    nopull = True
            elif op == 14:
                sub = (ir >> 8) & 7
                arg = ir & 255
                if sub == 2 or sub == 4:
                    nopull = True
                if gate:
                    if sub == 0:
                        issue = True
                    elif sub == 1:
                        issue = True
                        self.out ^= arg & 31
                    elif sub == 2:
                        if self.tx:
                            issue = True
                            e = self.tx.pop(0)
                            self.osr = e & 255
                            self.ocnt = 8
                            self.otag = e >> 8
                    elif sub == 3:
                        if not rxfull:
                            issue = True
                            push = ((arg & 1) << 8) | self.isr
                            self.icnt = 0
                    elif sub == 4:
                        if self.tx:
                            issue = True
                            r[arg & 7] = self.tx.pop(0)
                    elif sub == 5:
                        if not rxfull:
                            issue = True
                            push = r[arg & 7] & 511
                    elif sub == 6:
                        issue = True
                        if arg & 128:
                            sync_ph = (period * ((arg & 3) + 1)) >> 2
                        else:
                            sync_ph = arg & 127
                    else:
                        issue = True
                        evtset = arg & 15
                        if arg & 16:
                            irq_set = 1
                        if arg & 32:
                            self.isr = 0
                            self.icnt = 0
                            self.run = 0
                        if arg & 64:
                            self.crc = 0xFFFFFFFF
                        if arg & 128:
                            self.halted = 1
            else:  # op 15 DLY
                sub = (ir >> 8) & 1
                n = ir & 255
                left = self.dcnt if self.dact else (n if n else 1)
                if (not sub) or tick or pend:
                    left -= 1
                    if sub:
                        consume = True
                if left == 0:
                    issue = True
                    self.dact = 0
                else:
                    self.dact = 1
                    self.dcnt = left

            if issue:
                if s:
                    consume = True
                self.pc = npc
                if nstate == "EXEC":
                    self.ir = mem[npc]
                else:
                    self.state = "MEM2"
                cov = self.cov
                if cov is not None:
                    cov.add((op, sub))
                    if s:
                        cov.add((op, "S"))
                    if op == 13:
                        cov.add((13, sub, ir & 15))
                    if op == 3 and (ir & 31) == 13:
                        cov.add((3, "evt"))

        # ---------------------------------------------------------------- timer
        late_set = 0
        if go:
            self.now = (self.now + 1) & M16
            if consume and pend and not timeout:
                late_set = 1
            if sync_ph >= 0:
                self.tcnt = (sync_ph if sync_ph > 1 else 1) - 1
                self.acc = 0
                self.pend = 0
            else:
                if not period:
                    pass
                elif (mode & 8) and edge:
                    h = period >> 1
                    self.tcnt = (h if h > 1 else 1) - 1
                    self.acc = 0
                elif tick:
                    t = acc + frac
                    self.acc = t & 255
                    self.tcnt = (period - 1 + (t >> 8)) & M16
                else:
                    self.tcnt = tcnt - 1
                if consume:
                    self.pend = 1 if (pend and tick) else 0
                else:
                    self.pend = 1 if (pend or tick) else 0

            # ------------------------------------------------------- auto pull
            if (mode & 2) and ocnt0 == 0 and not otag0 and self.tx and not nopull:
                e = self.tx.pop(0)
                self.osr = e & 255
                self.ocnt = 8
                self.otag = e >> 8

        self.late = 1 if (late_set or (self.late and not clr_late)) else 0
        self.irq = 1 if (irq_set or (self.irq and not clr_irq)) else 0
        return push, evtset


class Cluster:
    def __init__(self):
        self.lanes = [Lane(i) for i in range(4)]
        self.mem = [ln.mem for ln in self.lanes]
        self.src = [0, 0, 0, 0]      # per-lane 3-bit SRC: 0-3 host, 4+k lane k
        self.hostfull = [0, 0, 0, 0]  # sticky: host wrote to a full TX FIFO (FAULT[7:4])
        self.host_popped = {}

    def step(self, run=(0, 0, 0, 0), ins=(0, 0, 0, 0), lrst=0, evt_set=0,
             host_push=None, host_pop=None, clr_late=0, clr_irq=0):
        lanes = self.lanes
        src = self.src
        dest = [[], [], [], []]
        for d in range(4):
            s = src[d] & 7
            if s >= 4:
                dest[s - 4].append(d)
        rxfull = [False] * 4
        for k in range(4):
            dk = dest[k]
            if dk:
                rxfull[k] = any(len(lanes[d].tx) >= 8 for d in dk)
            else:
                rxfull[k] = len(lanes[k].rx) >= 8

        # host side decisions use the registered (old) levels
        hp = []
        if host_push:
            for n, (tag, byte) in host_push.items():
                if (lrst >> n) & 1 or (src[n] & 7) >= 4:
                    # AMBIGUITY: a lane linked to another lane ignores host pushes
                    continue
                if len(lanes[n].tx) >= 8:
                    self.hostfull[n] = 1
                else:
                    hp.append((n, ((tag & 1) << 8) | (byte & 255)))
        popped = {}
        if host_pop:
            for n in host_pop:
                if (lrst >> n) & 1:
                    continue
                rx = lanes[n].rx
                popped[n] = rx.pop(0) if rx else 0
        self.host_popped = popped

        evtmask = evt_set & 15
        pushes = []
        for k in range(4):
            ln = lanes[k]
            if (lrst >> k) & 1:
                ln.reset()
                ln.in0_prev = ins[k] & 1
                continue
            p, e = ln.step(run[k], ins[k], rxfull[k], (clr_late >> k) & 1, (clr_irq >> k) & 1)
            if p >= 0:
                pushes.append((k, p))
            evtmask |= e
        for k, p in pushes:
            if dest[k]:
                for d in dest[k]:
                    if not (lrst >> d) & 1:
                        lanes[d].tx.append(p)
            else:
                lanes[k].rx.append(p)
        for n, v in hp:
            lanes[n].tx.append(v)
        if evtmask:
            for k in range(4):
                if (evtmask >> k) & 1 and not (lrst >> k) & 1:
                    lanes[k].evt = 1
        return popped
