"""Bounded target repair: resolve IDs only; never rewrite the proposed changes."""
from .parsing import AnalysisFormatError, analysis_json


def missing_targets(changes):
    return {index: item for index, item in enumerate(changes)
            if item.get('operation') in ('replace', 'retract', 'restore', 'share', 'unshare')
            and not item.get('target_memory_id')}


def bind_targets(text, changes, context):
    missing = missing_targets(changes)
    snapshots = {item['id']: item for item in context.get('memories', [])}
    bindings = analysis_json(text, list)
    resolved = [dict(item) for item in changes]
    seen = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise AnalysisFormatError('Invalid memory target binding')
        index, target_id = binding.get('index'), binding.get('target_memory_id')
        if type(index) is not int or index not in missing or index in seen:
            raise AnalysisFormatError('Invalid memory target index')
        seen.add(index)
        # An unresolved/ambiguous target stays missing and is rejected by the writer.
        if target_id is None:
            continue
        if not isinstance(target_id, str) or target_id not in snapshots:
            raise AnalysisFormatError('Unknown memory target')
        if snapshots[target_id]['memory_type'] != missing[index]['memory_type']:
            raise AnalysisFormatError('Incompatible memory target')
        resolved[index]['target_memory_id'] = target_id
    return resolved
