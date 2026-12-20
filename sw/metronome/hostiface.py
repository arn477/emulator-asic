# SPDX-License-Identifier: Apache-2.0
"""Host-side load requirements of firmware (the "HOST INTERFACE: LOAD" sections of fw/*.asm).

Both loaders, test/harness.py (cocotb) and fpga/basys3/basys3.py (board), use these so they cannot diverge.
"""
from .isa import NWORDS


def eth_tx_zero_region(buf=128):
    """(first word, word count) of the memory the host must zero when it loads fw/eth_tx.asm.

    The send loop prefetches the word after the one it sends, so at the end of a frame it reads the word after the image;
    lane memory powers up random and the host cannot write a running lane. See fw/eth_tx.asm, "HOST INTERFACE: LOAD".
    """
    base = buf + 4
    return base, NWORDS - base
