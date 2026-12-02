"""Voice activity detection.

Silero v5 is the default: it runs on 512-sample frames at 16 kHz — exactly the
capture block size — and is far steadier than a level gate in a room with a fan
or a keyboard. If it cannot be loaded we fall back to an adaptive energy gate so
the assistant still works.
"""

from __future__ import annotations

import numpy as np

FRAME = 512  # samples @ 16 kHz == 32 ms


class EnergyVAD:
    """Adaptive noise-floor gate. Deliberately simple, always available."""

    name = "energy"

    def __init__(self, sensitivity: float = 0.45):
        self.noise_floor = 0.004
        self.sensitivity = sensitivity

    def reset(self) -> None:
        self.noise_floor = 0.004

    def __call__(self, frame: np.ndarray) -> float:
        rms = float(np.sqrt(np.mean(np.square(frame))) + 1e-9)
        # Track the floor quickly downwards, slowly upwards.
        if rms < self.noise_floor:
            self.noise_floor += (rms - self.noise_floor) * 0.25
        else:
            self.noise_floor += (rms - self.noise_floor) * 0.002

        threshold = max(self.noise_floor * (3.5 - self.sensitivity), 0.006)
        ratio = rms / threshold
        return float(min(1.0, ratio / 2.0))


class SileroVAD:
    name = "silero"

    def __init__(self):
        import torch
        from silero_vad import load_silero_vad

        self._torch = torch
        self._model = load_silero_vad()
        self._model.eval()

    def reset(self) -> None:
        try:
            self._model.reset_states()
        except Exception:
            pass

    def __call__(self, frame: np.ndarray) -> float:
        if frame.shape[0] != FRAME:
            if frame.shape[0] < FRAME:
                frame = np.pad(frame, (0, FRAME - frame.shape[0]))
            else:
                frame = frame[:FRAME]
        with self._torch.no_grad():
            tensor = self._torch.from_numpy(frame.astype(np.float32))
            return float(self._model(tensor, 16000).item())


def create(preferred: str = "silero", sensitivity: float = 0.45):
    """Build the best available detector, reporting which one was used."""
    if preferred == "silero":
        try:
            return SileroVAD(), "silero"
        except Exception as exc:
            print(f"[vad] Silero unavailable ({exc}); using the energy gate.")
    return EnergyVAD(sensitivity), "energy"
