"""Relationship scoring v2: evidence first, bounded growth, no intimacy rewards."""
from datetime import datetime, timezone
import hashlib
import unicodedata

VERSION = 2
DIMENSIONS = ('trust_level', 'closeness_level', 'boundary_safety')
ZERO = dict.fromkeys(DIMENSIONS, 0.)
EVENT_WEIGHTS = {
    'shared_context': dict(ZERO, closeness_level=.01),
    'preference_confirmed': dict(ZERO),
    'trust_signal': dict(ZERO, trust_level=.02),
    'emotional_disclosure': dict(ZERO),
    'boundary_respected': dict(ZERO, boundary_safety=.02),
    'negative_feedback': dict(ZERO, trust_level=-.03),
    'boundary_violation': dict(trust_level=-.05, closeness_level=-.02, boundary_safety=-.06),
    'repair': dict(ZERO, boundary_safety=.02),
}
POSITIVE_TYPES = {'shared_context', 'trust_signal', 'boundary_respected'}
NEGATIVE_TYPES = {'negative_feedback', 'boundary_violation'}
CONTEXT_FIELDS = {'stance': 'assertion', 'target': 'current_relationship', 'boundary_fit': 'consistent'}


def parse_time(value):
    try:
        result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def key(text):
    # Normalize extraction boundary punctuation, not meaning-bearing symbols
    # inside evidence (e.g. 1.5 vs 15, C++ vs C).
    normalized = ' '.join(unicodedata.normalize('NFKC', str(text)).casefold().split())
    return normalized.strip(' \"\'“”‘’「」『』。.!！?？,，;；:：…')


def source_fingerprint(text):
    return hashlib.sha256(key(text).encode('utf-8')).hexdigest()


def same_evidence(event, historical):
    if key(event['evidence_text']) == key(historical.get('evidence_text')):
        return True
    current_sources = set(event.get('source_fingerprints', []))
    return bool(current_sources.intersection(historical.get('evaluation', {}).get('source_fingerprints', [])))


def same_source(event, historical):
    return bool(set(event.get('source_fingerprints', [])).intersection(
        historical.get('evaluation', {}).get('source_fingerprints', [])))


def score_events(events, historical, previous, observed_at):
    """Annotate actual per-event deltas, including suppression and numeric bounds."""
    observed = parse_time(observed_at)
    negative_turn = any(e['event_type'] in NEGATIVE_TYPES for e in events)
    wounded = previous['condition_code'] in {'guarded', 'strained'}
    repairing = previous['condition_code'] == 'repairing'
    newest = [e for e in historical if e.get('evaluation', {}).get('policy_version') == VERSION]
    spent_types = {e['event_type'] for e in newest
                   if parse_time(e['evaluation'].get('observed_at')) and observed
                   and parse_time(e['evaluation']['observed_at']).date() == observed.date()
                   and any(v > 0 for v in e.get('applied_delta', {}).values())}
    used_negative = dict(ZERO)
    running = {d: previous[d] for d in DIMENSIONS}
    for event in events:
        kind = event['event_type']
        reason = 'applied'
        weights = dict(EVENT_WEIGHTS[kind])
        if kind in {'preference_confirmed', 'emotional_disclosure'}:
            reason, weights = 'context_only', dict(ZERO)
        elif kind == 'repair' and (not wounded or negative_turn):
            reason, weights = 'repair_without_resolved_harm', dict(ZERO)
        elif kind in POSITIVE_TYPES and (negative_turn or wounded or repairing):
            reason, weights = 'positive_growth_paused', dict(ZERO)
        elif kind in POSITIVE_TYPES | {'repair'}:
            repeated = any((e.get('event_type') == kind and same_evidence(event, e)
                            or kind in POSITIVE_TYPES and e.get('event_type') in POSITIVE_TYPES and same_source(event, e))
                           and observed and parse_time(e['evaluation'].get('observed_at'))
                           and 0 <= (observed - parse_time(e['evaluation']['observed_at'])).total_seconds() < 7 * 86400
                           and any(v > 0 for v in e.get('applied_delta', {}).values()) for e in newest)
            if repeated:
                reason, weights = 'repeated_evidence', dict(ZERO)
            elif kind in spent_types:
                reason, weights = 'daily_event_limit', dict(ZERO)
            else:
                spent_types.add(kind)
        actual = {}
        for dimension in DIMENSIONS:
            change = weights[dimension]
            # Several negative labels in one turn cannot stack penalties or be offset by praise.
            if change < 0:
                change, used_negative[dimension] = min(0., change - used_negative[dimension]), min(change, used_negative[dimension])
            elif event.get('evidence_grade') == 'strong':
                change *= .5
            next_value = max(0., min(1., running[dimension] + change))
            actual[dimension] = round(next_value - running[dimension], 4)
            running[dimension] = next_value
        event['applied_delta'] = actual
        event['evaluation'] = dict(policy_version=VERSION, reason=reason, observed_at=observed_at,
                                   evidence_identity_version=1,
                                   source_fingerprints=event.get('source_fingerprints', []),
                                   resolves_harm=(kind == 'repair' and wounded and not negative_turn),
                                   **{f: event[f] for f in CONTEXT_FIELDS})
    return {d: round(running[d] - previous[d], 4) for d in DIMENSIONS}


def positive_days(events):
    return {stamp.date() for e in events
            if e.get('event_type') in POSITIVE_TYPES and e.get('evaluation', {}).get('policy_version') == VERSION
            and any(v > 0 for v in e.get('applied_delta', {}).values())
            and (stamp := parse_time(e['evaluation'].get('observed_at'))) is not None}


def positive(event):
    return (event.get('event_type') in POSITIVE_TYPES and event.get('accepted', True)
            and any(v > 0 for v in event.get('applied_delta', {}).values()))
