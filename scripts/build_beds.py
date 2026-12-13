"""Rebuild the four noise beds of assets/caller/noise/. Usage: python3 -I scripts/build_beds.py <work dir>
(needs numpy and ffmpeg). Source clips and their pinned sha256 are read from the committed manifest.json; missing ones are
fetched into <work dir>/dl/audio and the beds, manifest and attribution are written to <work dir>/out. Downloads are
untrusted: use a new, empty work dir outside the repository. Nothing under assets/ is written."""
import hashlib
import json
import os
import shutil
import subprocess  # noqa: S404  # nosec B404
import sys
import urllib.request
import wave

import numpy as np

FFMPEG = shutil.which("ffmpeg") or sys.exit("ffmpeg not found")

BASE = os.path.abspath(sys.argv[1])
SR, N, X_WRAP, TARGET_RMS, CEILING = 24000, 60 * 24000, 2 * 24000, 10 ** (-23 / 20), 10 ** (-1 / 20)
MANIFEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "caller", "noise", "manifest.json")
with open(MANIFEST) as handle:
    SOURCES = {s["clip_id"]: s for s in json.load(handle)["sources"]}

# layers: (clip order, gain dB, circular offset s).  ride: strength, limit dB
SCENES = {
    "driving": dict(layers=[(["404975", "217977", "404975", "217978", "217981"], 0, 0)],
                    xfade=2.0, highpass=40, ride=(0.8, 6)),
    "shopping_centre": dict(layers=[(["260122", "178460", "338254", "174229", "340358"], 0, 0),
                                    (["338254", "340358", "260122", "174229", "178460"], -2, 19),
                                    (["178460", "260122", "340358", "338254", "174229"], -3, 37)],
                            xfade=1.5, highpass=80, ride=(0.6, 6)),
    "music": dict(layers=[(["399085", "411661", "270793", "330933"], 0, 0)],
                  xfade=1.5, highpass=40, ride=(0.6, 6)),
    "children": dict(layers=[(["415026", "84359"], -2, 0),
                             (["61503", "61504", "190894"], 0, 7),
                             (["190894", "61503", "61504"], -3, 31)],
                     xfade=1.5, highpass=100, ride=(0.6, 9)),
}

def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()

def load(clip):
    path = os.path.join(BASE, "dl/audio", clip + ".wav")
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        url = SOURCES[clip]["download_url"]
        if not url.startswith("https://"):
            sys.exit(f"not an https source: {url}")
        urllib.request.urlretrieve(url, path)  # noqa: S310  # nosec B310 -- https only, hash-checked below
    if sha(path) != SOURCES[clip]["sha256"]:
        sys.exit(f"sha256 mismatch: {path}")
    raw = subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-f", "wav", "-i", path, "-ac", "1", "-ar", str(SR),  # noqa: S603  # nosec B603
                          "-f", "f64le", "-"], capture_output=True, check=True).stdout
    x = np.frombuffer(raw, dtype="<f8")
    # trim leading/trailing quiet (20 ms frames more than 35 dB under the loudest)
    f = SR // 50
    r = np.sqrt([np.mean(x[i:i + f] ** 2) for i in range(0, len(x) - f, f)])
    loud = np.nonzero(r > r.max() * 10 ** (-35 / 20))[0]
    x = x[loud[0] * f:(loud[-1] + 1) * f]
    x = x - x.mean()
    return x / np.sqrt(np.mean(x ** 2)) * 0.05

def ramps(n):
    t = (np.arange(n) + 0.5) / n * np.pi / 2
    return np.sin(t), np.cos(t)          # equal-power in, out

def loop(clips, xfade):
    """Join clips in order (cycling) with cross-fades, then wrap the overrun onto the start."""
    buf, i = load(clips[0]), 1
    while len(buf) < N + X_WRAP:
        nxt = load(clips[i % len(clips)])
        n = min(int(xfade * SR), len(nxt) // 3, len(buf) // 3)
        up, down = ramps(n)
        buf = np.concatenate([buf[:-n], buf[-n:] * down + nxt[:n] * up, nxt[n:]])
        i += 1
    y = buf[:N].copy()
    up, down = ramps(X_WRAP)
    y[:X_WRAP] = buf[N:N + X_WRAP] * down + y[:X_WRAP] * up
    return y

def smooth(x, n):
    """Circular moving average (keeps the loop seamless)."""
    k = np.zeros(len(x))
    k[:n] = 1.0 / n
    return np.fft.irfft(np.fft.rfft(x) * np.fft.rfft(np.roll(k, -(n // 2))), len(x))

def highpass(x, hz):
    """Circular zero-phase 4th-order Butterworth magnitude."""
    f = np.fft.rfftfreq(len(x), 1 / SR)
    h = (f / hz) ** 4 / np.sqrt(1 + (f / hz) ** 8)
    return np.fft.irfft(np.fft.rfft(x) * h, len(x))

def build(spec):
    y = sum(np.roll(loop(c, spec["xfade"]), int(off * SR)) * 10 ** (db / 20) for c, db, off in spec["layers"])
    y = highpass(y, spec["highpass"])
    strength, limit = spec["ride"]
    env = np.sqrt(np.maximum(smooth(y ** 2, SR), 1e-12))
    g = np.clip(20 * strength * np.log10(np.median(env) / env), -limit, limit)
    y = y * 10 ** (smooth(g, SR // 2) / 20)
    y *= min(TARGET_RMS / np.sqrt(np.mean(y ** 2)), CEILING / np.abs(y).max())
    return np.round(y * 32767).astype("<i2")

def stats(pcm):
    x = pcm.astype(float) / 32768

    def db(v):
        return round(float(20 * np.log10(v + 1e-12)), 2)

    sec = [db(np.sqrt(np.mean(x[i:i + SR] ** 2))) for i in range(0, N, SR)]
    d = np.abs(np.diff(x))
    return {"duration_s": N / SR, "rms_dbfs": db(np.sqrt(np.mean(x ** 2))), "peak_dbfs": db(np.abs(x).max()),
            "one_second_rms_dbfs_min_max": [min(sec), max(sec)],
            "seam_step": round(float(abs(x[0] - x[-1])), 6), "median_step": round(float(np.median(d)), 6),
            "p999_step": round(float(np.quantile(d, 0.999)), 6),
            "energy_below_150hz": round(float((lambda p, f: p[f < 150].sum() / p.sum())(np.abs(np.fft.rfft(x)) ** 2, np.fft.rfftfreq(N, 1 / SR))), 3)}

os.makedirs(os.path.join(BASE, "out"), exist_ok=True)
beds, used = [], []
for name, spec in SCENES.items():
    pcm = build(spec)
    path = os.path.join(BASE, "out", name + ".wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    ids = sorted({c for layer in spec["layers"] for c in layer[0]}, key=int)
    used += ids
    beds.append({"scene": name, "file": name + ".wav", "sha256": sha(path), "format": "PCM16 mono 24000 Hz", "source_clip_ids": ids,
                 "how_built": {"layers": [{"clip_order": c, "gain_db": d, "circular_offset_s": o} for c, d, o in spec["layers"]],
                               "crossfade_s": spec["xfade"], "highpass_hz": spec["highpass"],
                               "level_riding_strength_limit_db": spec["ride"],
                               "steps": "per clip: mono 24 kHz, trim quiet ends, remove DC, RMS-match; cycle with equal-power cross-fades; "
                                        "2 s wrap cross-fade so end joins start; sum layers; circular high-pass; circular level riding; "
                                        "scale to -23 dBFS RMS or -1 dBFS peak, whichever is lower; no clipping or limiting"},
                 "measured": stats(pcm)})
ffv = subprocess.run([FFMPEG, "-version"], capture_output=True, text=True).stdout.splitlines()[0]  # noqa: S603  # nosec B603
srcs = [SOURCES[i] for i in used]
json.dump({"built_with": {"script": "build_beds.py", "numpy": np.__version__, "ffmpeg": ffv},
           "source_dataset": "FSD50K (https://zenodo.org/records/4060432); clips from the mirror huggingface.co/datasets/Fhrozen/FSD50k at a pinned revision",
           "sources": srcs, "beds": beds}, open(os.path.join(BASE, "out/manifest.json"), "w"), indent=2)

with open(os.path.join(BASE, "out/ATTRIBUTION.md"), "w") as a:
    a.write("# Noise bed attribution\n\nBeds are built from Freesound clips as distributed in FSD50K. Every clip is used in modified form: "
            "resampled to 24 kHz mono, trimmed, level-adjusted, filtered, cross-faded, looped and (in some beds) layered with other clips.\n"
            "No author endorses this use.\n")
    for b in beds:
        a.write(f"\n## {b['file']}\n\n")
        for i in b["source_clip_ids"]:
            s = SOURCES[i]
            a.write(f"- \"{s['title']}\" by {s['author']} ({s['url']}), [{s['licence']}]({s['licence_url']})\n")
for b in beds:
    print(b["scene"], b["sha256"][:16], b["measured"])
