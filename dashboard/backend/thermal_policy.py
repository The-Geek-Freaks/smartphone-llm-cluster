"""Fail-closed legacy Android worker thermal admission.

This module deliberately never turns a temperature into Android ThermalStatus.
It only supplies a separate, worker-only admission decision when an Android 9
device's legacy HardwareProperties HAL provides a complete fresh snapshot.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
import re
from typing import Mapping


LEGACY_SOURCE = "adb:dumpsys hardware_properties"
REQUIRED_LABELS = ("CPU", "Battery", "Skin")
_LINE = re.compile(
    r"(?m)^\s*(CPU|GPU|Battery|Skin) "
    r"(temperatures|throttling temperatures|shutdown temperatures): "
    r"\[([^]]*)\]\s*$"
)


@dataclass(frozen=True)
class SensorLimits:
    """One vendor-labelled sensor vector and its vendor thresholds."""

    current_c: tuple[float, ...]
    throttle_c: tuple[float, ...] | None
    shutdown_c: tuple[float, ...]


@dataclass(frozen=True)
class LegacyThermalObservation:
    """A typed, non-ThermalStatus legacy observation for worker admission."""

    source: str
    api_level: int | None
    observed_at: str | None
    sensors: Mapping[str, SensorLimits]
    thermal_status: None
    admission_allowed: bool
    reason: str
    guard_margin_c: float
    local_battery_ceiling_c: float | None = None


def _numbers(text: str) -> tuple[float, ...] | None:
    values: list[float] = []
    for part in text.split(","):
        try:
            value = float(part.strip())
        except ValueError:
            return None
        if not math.isfinite(value):
            return None
        values.append(value)
    return tuple(values) if values else None


def parse_hardware_properties(raw: str) -> dict[str, SensorLimits] | None:
    """Parse only the known legacy HAL labels from ``dumpsys hardware_properties``.

    Every returned label has matching current/throttle/shutdown vector lengths,
    finite values, and physically plausible ordered thresholds. Unknown dump
    text is intentionally ignored; a missing required label is handled by the
    caller as a hold.
    """
    if not isinstance(raw, str) or len(raw) > 65536:
        return None
    partial: dict[str, dict[str, tuple[float, ...]]] = {}
    names = {
        "temperatures": "current_c",
        "throttling temperatures": "throttle_c",
        "shutdown temperatures": "shutdown_c",
    }
    for label, kind, values in _LINE.findall(raw):
        parsed = _numbers(values)
        key = names[kind]
        bucket = partial.setdefault(label, {})
        # Ambiguous duplicate vendor labels are not a trustworthy snapshot.
        if parsed is None or key in bucket:
            return None
        bucket[key] = parsed
    result: dict[str, SensorLimits] = {}
    for label, bucket in partial.items():
        if set(bucket) != {"current_c", "throttle_c", "shutdown_c"}:
            continue
        current = bucket["current_c"]
        throttle = bucket["throttle_c"]
        shutdown = bucket["shutdown_c"]
        if not (len(current) == len(throttle) == len(shutdown) and current):
            return None
        if any(not -40.0 <= value <= 150.0 for value in current):
            return None
        if any(not 0.0 < value <= 150.0 for value in throttle + shutdown):
            return None
        if any(not current[i] < throttle[i] < shutdown[i] for i in range(len(current))):
            return None
        result[label] = SensorLimits(current, throttle, shutdown)
    return result


def _parse_timestamp(value: str | None) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        return None
    return stamp.astimezone(timezone.utc)


def observe_legacy_worker_thermal(
    *,
    api_level: int | None,
    hardware_properties: str,
    observed_at: str | None,
    now: datetime | None = None,
    guard_margin_c: float = 10.0,
    max_age_seconds: float = 120.0,
    allow_lg_h930_undefined_battery_throttle: bool = False,
    device_model: str | None = None,
) -> LegacyThermalObservation:
    """Return a fail-closed worker-only decision for API 28 and below.

    ``thermal_status`` is always ``None``. Callers retain the Android 0--6
    gate for regular devices and may use a true decision only for a non-head
    worker after their existing identity, idle, RAM, and runtime checks.
    """
    empty: dict[str, SensorLimits] = {}
    if type(api_level) is not int or not 1 <= api_level <= 28:
        return LegacyThermalObservation(LEGACY_SOURCE, api_level, observed_at, empty, None, False, "api_not_legacy", guard_margin_c)
    if not isinstance(guard_margin_c, (int, float)) or not math.isfinite(guard_margin_c) or guard_margin_c <= 0:
        return LegacyThermalObservation(LEGACY_SOURCE, api_level, observed_at, empty, None, False, "invalid_guard_margin", float(guard_margin_c) if isinstance(guard_margin_c, (int, float)) else 0.0)
    if not isinstance(max_age_seconds, (int, float)) or not math.isfinite(max_age_seconds) or max_age_seconds <= 0:
        return LegacyThermalObservation(LEGACY_SOURCE, api_level, observed_at, empty, None, False, "invalid_max_age", float(guard_margin_c))
    stamp = _parse_timestamp(observed_at)
    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if stamp is None or stamp > current_time or (current_time - stamp).total_seconds() > max_age_seconds:
        return LegacyThermalObservation(LEGACY_SOURCE, api_level, observed_at, empty, None, False, "stale_or_invalid_timestamp", float(guard_margin_c))
    sensors = parse_hardware_properties(hardware_properties)
    if sensors is None and allow_lg_h930_undefined_battery_throttle and api_level == 28 and device_model == 'LG-H930' and guard_margin_c >= 10.0 and isinstance(hardware_properties,str) and len(hardware_properties)<=65536:
        parts={}; duplicate=False
        for label,kind,values in _LINE.findall(hardware_properties):
            if label not in ('CPU','Skin','Battery'): continue
            key={"temperatures":"current_c","throttling temperatures":"throttle_c","shutdown temperatures":"shutdown_c"}[kind]
            if label in parts and key in parts[label]: duplicate=True
            parts.setdefault(label,{})[key]=_numbers(values)
        cpu,skin,battery=(parts.get(x,{}) for x in ('CPU','Skin','Battery'))
        def valid(item):
            a,b,c=item.get('current_c'),item.get('throttle_c'),item.get('shutdown_c')
            return all(isinstance(x,tuple) and x for x in (a,b,c)) and len(a)==len(b)==len(c) and all(-40<=x<=150 for x in a) and all(0<x<=150 for x in b+c) and all(a[i]<b[i]<c[i] for i in range(len(a)))
        sentinel=-3.4028235e38
        bc,bt,bs=battery.get('current_c'),battery.get('throttle_c'),battery.get('shutdown_c')
        if not duplicate and valid(cpu) and valid(skin) and isinstance(bc,tuple) and isinstance(bt,tuple) and isinstance(bs,tuple) and len(bc)==len(bt)==len(bs)==1 and bt[0]==sentinel and -40<=bc[0]<=35 and 0<bs[0]<=150 and bc[0]+10.0<=bs[0]:
            sensors={'CPU':SensorLimits(cpu['current_c'],cpu['throttle_c'],cpu['shutdown_c']),'Skin':SensorLimits(skin['current_c'],skin['throttle_c'],skin['shutdown_c']),'Battery':SensorLimits(bc,None,bs)}
            for label in ('CPU','Skin'):
                limits=sensors[label]
                if any(current+10.0>=throttle for current,throttle in zip(limits.current_c,limits.throttle_c)):
                    return LegacyThermalObservation(LEGACY_SOURCE,api_level,observed_at,sensors,None,False,f'{label.lower()}_within_guard_margin',10.0,35.0)
            return LegacyThermalObservation(LEGACY_SOURCE,api_level,observed_at,sensors,None,True,'legacy_lg_h930_cpu_worker_safe',10.0,35.0)
    if sensors is None or any(label not in sensors for label in REQUIRED_LABELS):
        return LegacyThermalObservation(LEGACY_SOURCE, api_level, observed_at, empty if sensors is None else sensors, None, False, "incomplete_or_invalid_vendor_snapshot", float(guard_margin_c))
    # CPU proves compute-headroom. Battery and skin each independently cap the
    # decision at their vendor-provided throttle point; neither becomes status 0.
    for label in REQUIRED_LABELS:
        limits = sensors[label]
        if any(current + guard_margin_c >= throttle for current, throttle in zip(limits.current_c, limits.throttle_c)):
            return LegacyThermalObservation(LEGACY_SOURCE, api_level, observed_at, sensors, None, False, f"{label.lower()}_within_guard_margin", float(guard_margin_c))
    return LegacyThermalObservation(LEGACY_SOURCE, api_level, observed_at, sensors, None, True, "legacy_worker_safe", float(guard_margin_c))

def public_observation(observation: LegacyThermalObservation) -> dict:
    """Return the safe telemetry shape; never turns it into ThermalStatus."""
    return {'role':'worker_only','source':observation.source,'api_level':observation.api_level,
            'observed_at':observation.observed_at,'thermal_status':None,
            'admission_allowed':observation.admission_allowed,'reason':observation.reason,
            'guard_margin_c':observation.guard_margin_c,'local_battery_ceiling_c':observation.local_battery_ceiling_c,'compatibility':'lg_h930_api28_cpu_worker' if observation.local_battery_ceiling_c is not None else None,'device_model':'LG-H930' if observation.local_battery_ceiling_c is not None else None,
            'sensors':{label:{'current_c':list(item.current_c),'throttle_c':list(item.throttle_c),
                               'shutdown_c':list(item.shutdown_c)} if item.throttle_c is not None else {'current_c':list(item.current_c),'throttle_c':None,'shutdown_c':list(item.shutdown_c)} for label,item in observation.sensors.items()}}

def public_observation_is_admissible(value: object, now: datetime | None = None) -> bool:
    """Strictly validate our own safe payload; a caller-supplied bool is insufficient."""
    if not isinstance(value,dict) or value.get('role')!='worker_only' or value.get('source')!=LEGACY_SOURCE or value.get('thermal_status') is not None or value.get('admission_allowed') is not True:
        return False
    sensors=value.get('sensors')
    if not isinstance(sensors,dict): return False
    lg=value.get('reason')=='legacy_lg_h930_cpu_worker_safe' and value.get('compatibility')=='lg_h930_api28_cpu_worker' and value.get('local_battery_ceiling_c')==35.0 and value.get('device_model')=='LG-H930' and value.get('api_level')==28 and value.get('guard_margin_c')==10.0
    if not lg and value.get('device_model') is not None: return False
    if value.get('reason')!='legacy_worker_safe' and not lg: return False
    rows=[]
    for label in REQUIRED_LABELS:
        item=sensors.get(label)
        if not isinstance(item,dict): return False
        try:
            throttle=item['throttle_c']
            if label=='Battery' and lg:
                if throttle is not None: return False
                throttle=[-3.4028235e38]
            rows.append(f'{label} temperatures: [{",".join(str(float(x)) for x in item["current_c"])}]\n{label} throttling temperatures: [{",".join(str(float(x)) for x in throttle)}]\n{label} shutdown temperatures: [{",".join(str(float(x)) for x in item["shutdown_c"])}]')
        except (KeyError,TypeError,ValueError): return False
    candidate=observe_legacy_worker_thermal(api_level=value.get('api_level'),hardware_properties='\n'.join(rows),observed_at=value.get('observed_at'),now=now,guard_margin_c=value.get('guard_margin_c',0),allow_lg_h930_undefined_battery_throttle=lg,device_model='LG-H930' if lg else None)
    return candidate.admission_allowed and candidate.reason==value.get('reason')
