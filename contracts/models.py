"""Shared, JSON-serializable contracts. Times are source-video seconds."""
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

class Event(Contract):
    id: str = Field(min_length=1)
    time: float = Field(ge=0)
    label: Literal["made", "probable", "missed", "uncertain"]
    evidence: dict[str, Any] = Field(default_factory=dict)

class SlowMotion(Contract):
    """Local 0.5x slow motion over source window [event.time-1, event.time).

    The window never extends past the goal; it is clipped to source and clip
    boundaries at render time. ``event_ids=None`` means every selected event;
    a non-empty list limits the effect to those event ids.
    """
    event_ids: list[str] | None = Field(default=None)
    factor: float = Field(default=0.5, gt=0, le=1)

    @model_validator(mode="after")
    def fixed_half_speed(self):
        # First version supports 0.5x only; the factor is never model output.
        if self.factor != 0.5:
            raise ValueError("首版仅支持 0.5 倍慢动作")
        return self


TransitionKind = Literal['fade','dissolve','fadeblack','fadewhite',
    'wipeleft','wiperight','wipeup','wipedown',
    'slideleft','slideright','slideup','slidedown',
    'circleopen','circleclose','pixelize','zoomin']

TRANSITION_LABELS = {
    'fade':'淡入淡出','dissolve':'溶解','fadeblack':'黑场淡入淡出','fadewhite':'白场淡入淡出',
    'wipeleft':'向左擦除','wiperight':'向右擦除','wipeup':'向上擦除','wipedown':'向下擦除',
    'slideleft':'向左滑动','slideright':'向右滑动','slideup':'向上滑动','slidedown':'向下滑动',
    'circleopen':'圆形展开','circleclose':'圆形收拢','pixelize':'像素化','zoomin':'放大'
}

class Transition(Contract):
    """Validated uniform transition between all adjacent output clips."""
    duration_seconds: float = Field(default=0.3, gt=0, le=5)
    kind: TransitionKind = 'fade'


class EditPlan(Contract):
    before_seconds: float = Field(default=5, ge=0, le=60)
    after_seconds: float = Field(default=2, ge=0, le=60)
    excluded_event_ids: list[str] = Field(default_factory=list)
    slow_motion: SlowMotion | None = None
    transition: Transition | None = None

class Operation(Contract):
    op: Literal["set_before", "add_before", "set_after", "add_after", "exclude",
                "add_slow_motion", "remove_slow_motion", "add_transition", "remove_transition"]
    value: float | None = Field(default=None, ge=0, le=60)
    ordinal: int | None = Field(default=None, ge=1)
    ordinals: list[int] | None = Field(default=None)

    kind: TransitionKind | None = None
    duration_seconds: float | None = Field(default=None, gt=0, le=5)

    @model_validator(mode="after")
    def validate_payload(self):
        if self.op != 'add_transition' and (self.kind is not None or self.duration_seconds is not None):
            raise ValueError('transition parameters require add_transition')
        if self.op == "exclude":
            if self.ordinal is None or self.value is not None or self.ordinals is not None:
                raise ValueError("exclude requires ordinal only")
        elif self.op in ("set_before", "add_before", "set_after", "add_after"):
            if self.value is None or self.ordinal is not None or self.ordinals is not None:
                raise ValueError("time operation requires value only")
        elif self.op == "add_slow_motion":
            if self.value is not None or self.ordinal is not None:
                raise ValueError("add_slow_motion accepts ordinals only")
            if self.ordinals is not None and (not self.ordinals or any(i < 1 for i in self.ordinals)):
                raise ValueError("ordinals must be positive one-based display numbers")
        elif self.value is not None or self.ordinal is not None or self.ordinals is not None:
            raise ValueError("effect operation accepts no payload")
        return self

class Analysis(Contract):
    events: list[Event]
    duration_seconds: float = Field(gt=0)
    metadata: dict[str, Any] = Field(default_factory=dict)

class RenderResult(Contract):
    path: str
    duration_seconds: float = Field(gt=0)
    event_ids: list[str]

class Message(Contract):
    id: str
    role: Literal["user", "assistant", "status"]
    text: str
    created_at: str
    request_id: str | None = None

class Result(Contract):
    url: str
    download_url: str
    revision: str

class Job(Contract):
    id: str
    status: Literal["queued", "preparing_roi", "awaiting_roi", "analyzing", "rendering", "completed", "failed", "interrupted"]
    roi: dict[str, Any] | None = None
    events: list[Event] = Field(default_factory=list)
    displayed_event_ids: list[str] = Field(default_factory=list)
    plan: EditPlan = Field(default_factory=EditPlan)
    result: Result | None = None
    error: str | None = None
    candidate_clips: dict[str, dict[str, Any]] = Field(default_factory=dict)


def highlight_eligible(event: Event) -> bool:
    return event.label in ('made','probable') or (event.label=='uncertain' and event.evidence.get('user_selected') is True)
