"""Turns one CSI row into the amplitude of each used subcarrier, shared by the other tools."""

import numpy as np

# Each measurement holds 64 subcarriers ordered 0..31, -32..-1, of which these carry a signal.
HT_LTF = np.r_[-28:0, 1:29]
LLTF = np.r_[-26:0, 1:27]
SUBCARRIERS = {len(HT_LTF): HT_LTF, len(LLTF): LLTF}  # by the length of read_amplitude's result


def read_amplitude(sig_mode, reported, data):
    """CSV fields `sig_mode`, `len` and `CSI_DATA` -> 56 (HT-LTF) or 52 (LLTF) amplitudes.

    The HT-LTF is used when the row has it. Rows that reported more bytes than they printed only
    kept the LLTF, which comes first. Returns None if the row is too short.
    """
    values = np.array(data[1:-1].split(), float)
    if values.size < 128:
        return None
    if int(sig_mode) and values.size >= 256:
        block, used = values[128:256], HT_LTF
    elif int(sig_mode) and int(reported) == 128:
        block, used = values[:128], HT_LTF
    else:
        block, used = values[:128], LLTF
    return np.hypot(block[0::2], block[1::2])[used % 64]
