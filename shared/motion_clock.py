"""Source-frame sample planning; times are independent of the verification density."""
from __future__ import annotations

import math

FRAME_EPS = 5e-6


def set_frame(scene, frame):
    whole = math.floor(frame)
    scene.frame_set(whole, subframe=frame - whole)


def scene_fps(scene):
    return scene.render.fps / scene.render.fps_base


def action_keys(obj, action):
    slot = obj.animation_data.action_slot
    if slot is None:
        return []
    return sorted({
        float(key.co.x)
        for layer in action.layers for strip in layer.strips
        if (bag := strip.channelbag(slot)) is not None
        for curve in bag.fcurves for key in curve.keyframe_points
    })


def interval_window(clip, interval):
    """Effective evaluation window for a surface interval.

    ``buffer_ticks`` handover frames extend the declared window on both ends,
    clamped to the clip range, so buffer frames are planned and sampled even
    at clip boundaries (where the clamped endpoint is the clip edge).
    """
    buffer = interval.get("buffer_ticks", 0) or 0
    return (max(clip["frame_start"], interval["frame_start"] - buffer),
            min(clip["frame_end"], interval["frame_end"] + buffer))


def sample_schedule(clip, fps, density, keys, references):
    lo, hi = clip["frame_start"], clip["frame_end"]
    step = fps * clip.get("sample_step", 1) / density
    count = (hi - lo) / step
    if count > 200_000:
        raise ValueError(f"Clip {clip['name']!r} exceeds the 200,000-point uniform sample budget")
    spans = [tuple(span) for c in clip.get("contacts", []) for span in c["loaded_intervals"]]
    # Plan declared endpoints as well as buffered ones: buffering must not
    # stop guaranteeing exact evidence at the declared boundaries.
    spans += [(c["frame_start"], c["frame_end"]) for c in clip.get("surface_intervals", [])]
    spans += [interval_window(clip, c) for c in clip.get("surface_intervals", [])]
    # Exact declarations win over float32 key times and floating-point grid approximations.
    planned = sorted({lo, hi, *(v for ab in spans for v in ab)})
    # Density is a review preference, not permission to skip a handover
    # tick. Merge overlapping windows before expanding the source grid.
    transfers = {t[k] for t in clip.get("transfers", []) for k in ("from", "to")}
    windows = sorted(interval_window(clip, c) for c in clip.get("surface_intervals", [])
                     if c.get("buffer_ticks") or c.get("rigid_sleeve") or c["id"] in transfers
                     or c["role"] == "transfer" or "max_crossings" in c.get("tolerances", {}))
    ticks = []
    for a, b in windows:
        start = max(math.ceil(a), ticks[-1] + 1 if ticks else math.ceil(a))
        end = math.floor(b)
        if len(ticks) + end - start + 1 > 200_000:
            raise ValueError(f"Clip {clip['name']!r} exceeds the 200,000-point surface tick budget")
        ticks.extend(range(start, end + 1))
    planned = sorted(set(planned).union(ticks))
    regular = [lo + i * step for i in range(1, int(count) + 1) if lo + i * step < hi - FRAME_EPS]
    from bisect import bisect_left, bisect_right

    def distinct(options, priority):
        for frame in options:
            i = bisect_left(priority, frame - FRAME_EPS)
            if i == len(priority) or priority[i] > frame + FRAME_EPS:
                yield frame

    additional = []
    for f in distinct(sorted(v for v in references if lo <= v <= hi), planned):
        if not additional or f - additional[-1] > FRAME_EPS:
            additional.append(f)
    planned = sorted(planned + additional)
    grid = sorted(set(planned + list(distinct(regular, planned))))
    result = sorted(set(grid + list(distinct((f for f in keys if lo < f < hi), grid))))
    midpoints = []
    for a, b in spans:
        i = bisect_right(result, a)
        if a < b and (i == len(result) or result[i] >= b):
            midpoints.append(a + (b - a) / 2)
    return sorted(set(result + midpoints))


def reference_frames(clips):
    """Find precise comparison boundaries before sampling any actions."""
    refs = {c["name"]: set() for c in clips}
    table = {c["name"]: c for c in clips}
    for c in clips:
        for key in ("entry_ref", "exit_ref"):
            ref = c.get(key)
            if ref and ref["clip"] in refs:
                refs[ref["clip"]].add(ref["frame"])
        pm = c.get("prefix_match")
        if pm:
            f = pm["interrupt_frame"]
            refs[c["name"]].add(f)
            primary = table.get(pm["primary_clip"])
            if primary:
                refs[primary["name"]].add(primary["frame_start"] + (f - c["frame_start"]))
            handoff = pm.get("handoff_clip", c["name"])
            if handoff in refs:
                refs[handoff].add(pm.get("handoff_frame", f + 1))
    return refs
