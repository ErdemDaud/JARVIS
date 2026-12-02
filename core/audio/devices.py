"""Audio device discovery."""

from __future__ import annotations


def _sd():
    import sounddevice as sd

    return sd


def list_devices() -> dict:
    """Input and output devices, with the current defaults marked."""
    try:
        sd = _sd()
        devices = sd.query_devices()
        default_in, default_out = sd.default.device
    except Exception as exc:
        return {"ok": False, "error": str(exc), "input": [], "output": []}

    inputs, outputs = [], []
    for index, device in enumerate(devices):
        entry = {
            "index": index,
            "name": device["name"],
            "channels_in": device["max_input_channels"],
            "channels_out": device["max_output_channels"],
            "sample_rate": int(device["default_samplerate"]),
            "host_api": sd.query_hostapis(device["hostapi"])["name"],
        }
        if device["max_input_channels"] > 0:
            inputs.append({**entry, "default": index == default_in})
        if device["max_output_channels"] > 0:
            outputs.append({**entry, "default": index == default_out})

    return {"ok": True, "input": inputs, "output": outputs}


def resolve(device: int | str | None, kind: str) -> int | None:
    """Turn a stored setting (index, name fragment or None) into a device index."""
    if device is None or device == "":
        return None
    if isinstance(device, int):
        return device
    if isinstance(device, str) and device.isdigit():
        return int(device)

    catalogue = list_devices()
    needle = str(device).lower()
    for entry in catalogue.get(kind, []):
        if needle in entry["name"].lower():
            return entry["index"]
    return None
