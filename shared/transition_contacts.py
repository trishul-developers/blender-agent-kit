"""Declared contact-surface tracking for generated transition timelines."""
from __future__ import annotations

import math

from shared.motion_constraints import vec3_sub

PHASE_TO_SCOPE = {
    "outgoing": "outgoing_tail",
    "transition": "transition",
    "incoming": "incoming_head",
}


class SurfaceIssue(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _normalize(v):
    length = math.sqrt(sum(float(c) * float(c) for c in v))
    if length <= 1e-12:
        return None
    return tuple(float(c) / length for c in v)


def _dot(a, b):
    return sum(float(x) * float(y) for x, y in zip(a, b))


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


class _Surface:
    def __init__(self, kind, *, origin=None, normal=None, tree=None):
        self.kind = kind
        self.origin = origin
        self.normal = normal
        self.tree = tree

    def query(self, point):
        if self.kind == "plane":
            signed = _dot(vec3_sub(point, self.origin), self.normal)
            closest = tuple(point[i] - self.normal[i] * signed for i in range(3))
            return {
                "signed": signed,
                "gap": abs(signed),
                "closest": closest,
                "normal": self.normal,
            }
        loc, normal, _index, dist = self.tree.find_nearest(point)
        if loc is None:
            raise SurfaceIssue("surface_measurement_unavailable", "No closest point on declared surface.")
        n = _normalize((float(normal[0]), float(normal[1]), float(normal[2]))) if normal else None
        if n is None:
            raise SurfaceIssue("surface_measurement_unavailable", "Nearest surface triangle has no usable normal.")
        p = (float(point[0]), float(point[1]), float(point[2]))
        q = (float(loc[0]), float(loc[1]), float(loc[2]))
        signed = _dot(vec3_sub(p, q), n)
        return {"signed": signed, "gap": float(dist), "closest": q, "normal": n}


def _load_surface(contact: dict, depsgraph) -> _Surface:
    cfg = contact["surface"]
    kind = cfg["kind"]
    from shared.motion_surfaces import SurfaceUnavailable, _geometry

    try:
        # No object tracks or reimport mappings in a transition specification.
        surface = _geometry(cfg, {}, "saved_result", 0.0, depsgraph, {})
    except SurfaceUnavailable as exc:
        raise SurfaceIssue(exc.code, str(exc)) from exc
    if kind == "plane":
        return _Surface(kind, origin=tuple(surface.origin), normal=tuple(surface.normal))
    return _Surface(kind, tree=surface.tree)


class ContactTracker:
    """Stateful drift/twist/gap checker over the combined transition timeline."""

    def __init__(self, contacts: list[dict], *, stage: str = "saved_result"):
        self.contacts = [dict(c) for c in contacts]
        self.stage = stage
        self.state: dict[str, dict] = {}
        self.failures: list[dict] = []
        self.unverified: list[dict] = []
        self.diagnostics: list[dict] = []
        self.worst: dict[str, dict[str, dict]] = {}
        self.coverage: dict[str, dict] = {}
        self.samples: dict[str, list[dict]] = {}
        self._issue_seen: set[tuple[str, str]] = set()
        self._failure_seen: set[tuple[str, str]] = set()

    def _record(self, contact, phase, frame, time_s, check, code, measured, threshold, units, message):
        return {
            "stage": self.stage,
            "clip": "transition",
            "phase": phase,
            "frame": round(float(frame), 6) if frame is not None else None,
            "time_s": round(float(time_s), 6) if time_s is not None else None,
            "target": contact["id"],
            "contact": contact["id"],
            "role": "contact",
            "required": bool(contact.get("required", True)),
            "check": check,
            "code": code,
            "measured": round(float(measured), 6) if isinstance(measured, (int, float)) else measured,
            "threshold": round(float(threshold), 6) if isinstance(threshold, (int, float)) else threshold,
            "units": units,
            "message": message,
        }

    def _issue(self, contact, phase, frame, time_s, issue: SurfaceIssue) -> None:
        required = bool(contact.get("required", True))
        key = (contact["id"], issue.code)
        self.coverage[contact["id"]]["missing_samples"] += 1
        row = self._record(
            contact, phase, frame, time_s, "surface_contact", issue.code,
            None, None, None,
            f"Required contact '{contact['id']}' could not be measured: {issue.message}",
        )
        if required:
            if key not in self._issue_seen:
                self._issue_seen.add(key)
                self.unverified.append(row)
        else:
            self.diagnostics.append(row)

    def update(self, probes: dict, phase: str, frame: float, time_s: float, depsgraph,
               support: set[str] | None = None) -> dict[str, dict]:
        scope_label = PHASE_TO_SCOPE[phase]
        out: dict[str, dict] = {}
        for contact in self.contacts:
            cid = contact["id"]
            cov = self.coverage.setdefault(cid, {
                "samples": 0, "missing_samples": 0, "phases": [], "frame_range": [None, None],
                "skipped_samples": 0,
            })
            if scope_label not in contact.get("scope", []):
                cov["skipped_samples"] += 1
                if cid in self.state:
                    self.state[cid]["active"] = False
                continue
            if (contact.get("require_support_phase") and support is not None
                    and contact["bone"] not in support):
                # Declared planted contact applies only inside declared support phases.
                cov["skipped_samples"] += 1
                if cid in self.state:
                    self.state[cid]["active"] = False
                continue
            cov["phases"] = sorted(set(cov["phases"]) | {phase})
            if cid not in probes:
                self._issue(contact, phase, frame, time_s, SurfaceIssue(
                    "contact_evidence_unverified", f"No bone probe was sampled for contact bone {contact['bone']!r}."))
                continue
            probe = probes[cid]
            point = probe["point"]
            tangent = probe["tangent"]
            try:
                surface = _load_surface(contact, depsgraph)
                hit = surface.query(point)
            except SurfaceIssue as exc:
                self._issue(contact, phase, frame, time_s, exc)
                continue
            except Exception as exc:
                self._issue(contact, phase, frame, time_s, SurfaceIssue(
                    "surface_measurement_unavailable", f"{type(exc).__name__}: {exc}"))
                continue
            normal = hit["normal"]
            signed = hit["signed"]
            # Beyond a finite face edge, plane distance alone misses lateral gaps.
            lateral = math.sqrt(max(0.0, hit["gap"] ** 2 - signed ** 2))
            gap_mm = (hit["gap"] if signed >= 0 else lateral) * 1000.0
            penetration_mm = max(0.0, -signed) * 1000.0
            closest = hit["closest"]
            state = self.state.get(cid)
            if state is None or not state.get("active", True):
                vt = tuple(tangent)
                vt_n = _dot(vt, normal)
                vt_proj = tuple(vt[i] - normal[i] * vt_n for i in range(3))
                vt_unit = _normalize(vt_proj)
                state = self.state[cid] = {
                    "anchor": closest,
                    "normal": normal,
                    "tangent0": vt_unit,
                    "active": True,
                    "episode": int(state.get("episode", 0)) + 1 if state else 1,
                }
            anchor = state["anchor"]
            n0 = state["normal"]
            diff = vec3_sub(point, anchor)
            normal_component = _dot(diff, n0)
            tangential = tuple(diff[i] - n0[i] * normal_component for i in range(3))
            drift_mm = math.sqrt(sum(c * c for c in tangential)) * 1000.0
            twist_deg = 0.0
            twist_note = None
            t0 = state.get("tangent0")
            if t0 is None:
                twist_note = "Initial contact tangent is parallel to the surface normal; twist is unavailable."
            else:
                vt = tuple(tangent)
                vt_proj = tuple(vt[i] - n0[i] * _dot(vt, n0) for i in range(3))
                vt_now = _normalize(vt_proj)
                if vt_now is None:
                    twist_note = "Current contact tangent is parallel to the surface normal; twist is unavailable."
                else:
                    twist_deg = abs(math.degrees(math.atan2(_dot(n0, _cross(t0, vt_now)), _dot(t0, vt_now))))
            metrics = {
                "gap_mm": gap_mm,
                "penetration_mm": penetration_mm,
                "drift_mm": drift_mm,
                "twist_deg": twist_deg if twist_note is None else None,
            }
            cov["samples"] += 1
            lo, hi = cov["frame_range"]
            cov["frame_range"] = [float(frame) if lo is None else min(lo, float(frame)),
                                  float(frame) if hi is None else max(hi, float(frame))]
            self.samples.setdefault(cid, []).append({
                "phase": phase, "frame": float(frame), "time_s": float(time_s), **metrics,
            })
            out[cid] = metrics
            tolerances = contact["tolerances"]
            checks = (
                ("gap_mm", "max_gap_mm", "surface_gap", "mm", "Lost support: contact gap {measured:.4f} mm > {threshold:.4f} mm."),
                ("penetration_mm", "max_penetration_mm", "surface_penetration", "mm",
                 "Contact penetration {measured:.4f} mm > {threshold:.4f} mm."),
                ("drift_mm", "max_drift_mm", "surface_drift", "mm",
                 "Planted contact slid {measured:.4f} mm > {threshold:.4f} mm."),
                ("twist_deg", "max_twist_deg", "surface_twist", "deg",
                 "Contact twisted {measured:.4f} deg > {threshold:.4f} deg."),
            )
            for key, tol_key, code, units, template in checks:
                value = metrics.get(key)
                threshold = float(tolerances[tol_key])
                if value is None:
                    if twist_note:
                        self._issue(contact, phase, frame, time_s, SurfaceIssue(
                            "contact_twist_unavailable", twist_note))
                    continue
                row = self._record(
                    contact, phase, frame, time_s, "surface_contact", code,
                    value, threshold, units,
                    template.format(measured=value, threshold=threshold),
                )
                slot = self.worst.setdefault(cid, {})
                previous = slot.get(key)
                violated = value > threshold + (1e-4 if units == "mm" else 1e-5)
                if not violated:
                    row["message"] = f"{key}: {value:.4f} {units} within limit {threshold:.4f} {units}."
                if previous is None or value > previous["measured"]:
                    slot[key] = {**row, "violated": violated}
                if violated:
                    fkey = (cid, code)
                    if bool(contact.get("required", True)):
                        if fkey not in self._failure_seen:
                            self._failure_seen.add(fkey)
                            self.failures.append(row)
                    else:
                        self.diagnostics.append(row)
        return out

    def summarize(self) -> dict:
        contacts = {}
        for contact in self.contacts:
            cid = contact["id"]
            cov = self.coverage.get(cid, {
                "samples": 0, "missing_samples": 0, "phases": [], "frame_range": [None, None],
                "skipped_samples": 0,
            })
            required = bool(contact.get("required", True))
            worst = self.worst.get(cid, {})
            violated = any(row.get("violated") for row in worst.values())
            issues = [row for row in self.unverified if row.get("contact") == cid]
            if violated:
                status = "fail"
            elif issues:
                status = "unverified"
            elif cov["samples"] == 0:
                status = "unverified" if required else "exempt"
                if required:
                    self.unverified.append(self._record(
                        contact, None, None, None, "surface_contact", "contact_evidence_unverified",
                        cov["samples"], 1, "samples",
                        f"Required contact '{cid}' was not sampled in its declared scope.",
                    ))
                    issues = [self.unverified[-1]]
            else:
                status = "pass"
            contacts[cid] = {
                "status": status,
                "passed": status in ("pass", "exempt") or not required,
                "required": required,
                "bone": contact["bone"],
                "scope": list(contact.get("scope", [])),
                "coverage": cov,
                "support_phases_gated": bool(contact.get("require_support_phase")),
                "worst": worst,
                "unverified": issues,
            }
        return {
            "contacts": contacts,
            "failures": self.failures,
            "unverified": list(self.unverified),
            "diagnostics": self.diagnostics,
            "samples": self.samples,
        }
