"""An offline contract between memory retrieval and route feasibility.

Pass server-authorized, normalized records only. No raw conversations or provider secrets.
Examples use walking-only legs measured in seconds. The user defines the walking limit.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil


@dataclass(frozen=True)
class Scope:
    owner: str
    trip: str


@dataclass(frozen=True)
class Preference:
    ref: str
    scope: Scope
    key: str
    value: str | int
    version: int
    usable: bool


@dataclass(frozen=True)
class Leg:
    origin: str
    destination: str
    seconds: int
    status: str
    observed_at: datetime
    source_ref: str
    provider: str


@dataclass(frozen=True)
class Stop:
    ref: str
    label: str
    tags: tuple[str, ...]
    stay_min: int
    outbound: Leg | None
    onward: Leg | None


@dataclass(frozen=True)
class Query:
    scope: Scope
    start: datetime
    locked_at: datetime
    origin: str
    destination: str
    buffer_min: int
    current_walk_max_min: int | None = None
    current_interest: str | None = None


def aware(t):
    return isinstance(t, datetime) and t.tzinfo is not None and t.utcoffset() is not None


def usable_leg(leg, origin, destination, now, ttl, provider):
    return (isinstance(leg, Leg) and leg.status == 'ok' and leg.origin == origin
            and leg.destination == destination and leg.provider == provider
            and type(leg.seconds) is int and leg.seconds > 0
            and isinstance(leg.source_ref, str) and bool(leg.source_ref.strip())
            and aware(leg.observed_at) and timedelta(0) <= now - leg.observed_at <= ttl)


def recommend(query, retrieved, current_versions, candidates, *, as_of, ttl, provider='fixture'):
    """Preference refs and availability must be rechecked against current server state.

    current_versions is a fresh map for the authenticated scope and purpose. Removed or
    superseded preferences are absent or do not match the retrieved versions. Output is
    a read-only recommendation, never a plan commit or permission to write a journal.
    """
    if (not all(aware(t) for t in (query.start, query.locked_at, as_of))
            or query.start < as_of or query.locked_at <= query.start
            or type(query.buffer_min) is not int or query.buffer_min < 0
            or not isinstance(ttl, timedelta) or ttl <= timedelta(0)
            or not isinstance(provider, str) or not provider.strip()):
        raise ValueError('invalid window or route policy')
    found = {'walk_max_min': {}, 'interest': {}}
    for m in retrieved:
        if (m.scope == query.scope and m.usable is True and m.key in found
                and type(m.version) is int and m.version > 0
                and type(current_versions.get(m.ref)) is int and current_versions[m.ref] == m.version):
            found[m.key][(m.ref, m.value)] = m
    refs = []
    limits = dict(walk_max_min=query.current_walk_max_min, interest=query.current_interest)
    for key in limits:
        if limits[key] is None:
            rows = list(found[key].values())
            if len({m.value for m in rows}) > 1:
                return {'status': 'ask', 'slot': key}
            if rows:
                limits[key] = rows[0].value
                refs.extend(m.ref for m in rows)
    cap, interest = limits['walk_max_min'], limits['interest']
    if cap is not None and (type(cap) is not int or cap < 0):
        raise ValueError('invalid walking limit')
    if interest is not None and (not isinstance(interest, str) or not interest.strip()):
        raise ValueError('invalid interest')
    ranked, skipped = [], []
    seen = set()
    for stop in candidates:
        if not stop.ref or stop.ref in seen or type(stop.stay_min) is not int or stop.stay_min <= 0:
            raise ValueError('invalid or duplicate stop')
        seen.add(stop.ref)
        a, b = stop.outbound, stop.onward
        if not (usable_leg(a, query.origin, stop.ref, as_of, ttl, provider)
                and usable_leg(b, stop.ref, query.destination, as_of, ttl, provider)):
            skipped.append([stop.ref, 'route_unverified'])
            continue
        walking = a.seconds + b.seconds
        if cap is not None and walking > cap * 60:
            skipped.append([stop.ref, 'over_walk_limit'])
            continue
        arrival = query.start + timedelta(seconds=walking, minutes=stop.stay_min)
        slack = (query.locked_at - arrival - timedelta(minutes=query.buffer_min)).total_seconds()
        if slack < 0:
            skipped.append([stop.ref, 'return_conflict'])
            continue
        match = bool(interest and interest in stop.tags)
        result = dict(stop=stop.ref, label=stop.label, matches_interest=match,
                      walk_min_ceiling=ceil(walking / 60), walking_seconds=walking,
                      stay_min=stop.stay_min, arrival=arrival.isoformat(), slack_seconds=int(slack),
                      routes=[{'ref': leg.source_ref, 'as_of': leg.observed_at.isoformat(),
                               'seconds': leg.seconds, 'provider': leg.provider} for leg in (a,b)])
        ranked.append(((not match, walking, -slack, stop.ref), result))
    ranked.sort(key=lambda x: x[0])
    status = 'ok' if ranked else ('need_route' if any(x[1]=='route_unverified' for x in skipped) else 'no_fit')
    return dict(status=status, preference_refs=sorted(set(refs)), max_walk_min=cap, skipped=sorted(skipped),
                choices=[item for _, item in ranked], buffer_min=query.buffer_min, locked_at=query.locked_at.isoformat())
