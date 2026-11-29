from contracts.models import highlight_eligible
"""Pure, atomic plan tools; no arbitrary commands are accepted."""
from collections.abc import Sequence
from contracts.models import EditPlan, Event, Operation, SlowMotion, Transition


def list_events(events: Sequence[Event], plan: EditPlan) -> list[Event]:
    if len({event.id for event in events}) != len(events):
        raise ValueError('事件 ID 重复，无法修改')
    return sorted((event for event in events if highlight_eligible(event)
                   and event.id not in plan.excluded_event_ids), key=lambda event: (event.time, event.id))


def apply_operations(events: Sequence[Event], plan: EditPlan, displayed_event_ids: list[str],
                     operations: Sequence[Operation]) -> EditPlan:
    """Resolve ordinals using one snapshot and validate before returning a new plan."""
    current = [event.id for event in list_events(events, plan)]
    if not current:
        raise ValueError('没有可剪辑的可靠进球')
    if current != displayed_event_ids:
        raise ValueError('当前进球列表与展示列表不一致，请刷新后重试')
    if not operations:
        raise ValueError('没有明确的剪辑操作，请说明需要修改的内容')
    data = plan.model_dump()
    excluded = list(dict.fromkeys(data['excluded_event_ids']))
    for raw in operations:
        operation = Operation.model_validate(raw)
        if operation.op == 'exclude':
            if operation.ordinal > len(displayed_event_ids):
                raise ValueError('进球编号超出当前展示列表，请使用当前列表中的编号')
            event_id = displayed_event_ids[operation.ordinal - 1]
            if event_id not in excluded:
                excluded.append(event_id)
        elif operation.op in ('set_before', 'add_before', 'set_after', 'add_after'):
            field = 'before_seconds' if operation.op.endswith('before') else 'after_seconds'
            data[field] = operation.value if operation.op.startswith('set_') else data[field] + operation.value
        elif operation.op == 'add_slow_motion':
            # Ordinals resolve against the same snapshot as exclude; empty means all.
            ordinals = list(dict.fromkeys(operation.ordinals or []))
            if any(i > len(displayed_event_ids) for i in ordinals):
                raise ValueError('慢动作指定的编号超出当前展示列表，请使用当前列表中的编号')
            ids = [displayed_event_ids[i - 1] for i in ordinals] or None
            # Setting (not toggling) makes repeated identical requests idempotent.
            data['slow_motion'] = SlowMotion(event_ids=ids).model_dump()
        elif operation.op == 'remove_slow_motion':
            data['slow_motion'] = None
        elif operation.op == 'add_transition':
            data['transition'] = Transition(kind=operation.kind or 'fade', duration_seconds=operation.duration_seconds if operation.duration_seconds is not None else 0.3).model_dump()
        elif operation.op == 'remove_transition':
            data['transition'] = None
    data['excluded_event_ids'] = excluded
    try:
        updated = EditPlan.model_validate(data)
    except ValueError:
        raise ValueError('每球前后保留时长必须在 0 到 60 秒之间') from None
    if not list_events(events, updated):
        raise ValueError('修改后没有可剪辑的可靠进球，请至少保留一个进球')
    if updated.before_seconds + updated.after_seconds == 0:
        raise ValueError('前后保留时长不能同时为零')
    if updated.slow_motion and updated.slow_motion.event_ids and not any(
            event.id in updated.slow_motion.event_ids for event in list_events(events, updated)):
        raise ValueError('慢动作指定的进球已不在当前集锦中，请先保留这些进球或移除慢动作')
    return updated
