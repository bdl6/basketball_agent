from pathlib import Path
import json
import httpx
import pytest
from agent.graph import create_graph
from agent.interpret import Interpretation, OpenAIInterpreter
from agent.tools import apply_operations
from contracts.models import Analysis, EditPlan, Event, Operation, RenderResult, SlowMotion, Transition

EVENTS = [Event(id=f'e{i}', time=i * 10, label='made') for i in range(1, 4)]

def state(tmp_path, **updates):
    return dict(video_path=tmp_path/'in.mp4', work_dir=tmp_path, model_path=tmp_path/'m.pt',
                events=None, plan=EditPlan().model_dump(), displayed_event_ids=[], text=None,
                pending_context=None, on_stage=lambda stage: None, **updates)

def harness(answer):
    calls = {'analysis': 0, 'render': 0, 'texts': []}
    def analyze(*args, **kwargs):
        calls['analysis'] += 1
        return Analysis(events=EVENTS, duration_seconds=50)
    def render(video, events, plan, output):
        calls['render'] += 1
        return RenderResult(path=str(output), duration_seconds=10,
                            event_ids=[e.id for e in events if e.label == 'made' and e.id not in plan.excluded_event_ids])
    def interpret(text, **kwargs):
        calls['texts'].append(text)
        return answer
    return create_graph(interpreter=interpret, analyzer=analyze, renderer=render), calls

def test_initial_and_composite_modification_reuse_analysis(tmp_path):
    graph, calls = harness(Interpretation(status='apply', operations=[
        Operation(op='exclude', ordinal=2), Operation(op='add_before', value=3)]))
    first = graph.invoke(state(tmp_path))
    next_state = state(tmp_path)
    next_state.update({k:first[k] for k in ('events','plan','displayed_event_ids')})
    assert first['result_path'] is None and calls['render'] == 0
    next_state['displayed_event_ids'] = ['e1','e2','e3']
    next_state['text'] = '去掉第二球，每球前面多留三秒'
    result = graph.invoke(next_state)
    assert calls['analysis'] == 1 and calls['render'] == 1
    assert result['plan']['before_seconds'] == 8
    assert result['plan']['excluded_event_ids'] == ['e2']
    assert result['displayed_event_ids'] == ['e1','e3']
    assert first['result_path'] != result['result_path']
    assert set(graph.get_graph().nodes) >= {'interpret','clarify','analyze','plan','render'}

@pytest.mark.parametrize('operations', [
    [Operation(op='exclude',ordinal=4)],
    [Operation(op='add_before',value=60)],
    [Operation(op='exclude',ordinal=i) for i in (1,2,3)],
])
def test_invalid_operations_are_atomic(tmp_path, operations):
    graph, calls = harness(Interpretation(status='apply',operations=operations))
    initial = state(tmp_path)
    initial.update(events=[e.model_dump() for e in EVENTS], displayed_event_ids=['e1','e2','e3'],text='修改')
    result = graph.invoke(initial)
    assert result['result_path'] is None and result['message']
    assert result['plan'] == EditPlan().model_dump()
    assert calls['render'] == calls['analysis'] == 0

def test_ordinals_share_snapshot_and_no_duplicate_exclusions():
    result = apply_operations(EVENTS, EditPlan(), ['e1','e2','e3'],
                              [Operation(op='exclude',ordinal=i) for i in (1,2,1)])
    assert result.excluded_event_ids == ['e1','e2']


def test_clarification_context_and_unavailable(tmp_path):
    graph, calls = harness(Interpretation(status='clarify',message='前面还是后面？'))
    initial = state(tmp_path)
    initial.update(events=[e.model_dump() for e in EVENTS],text='多留三秒',displayed_event_ids=['e1','e2','e3'])
    result = graph.invoke(initial)
    assert result['pending_context']['original_text'] == '多留三秒'
    assert result['result_path'] is None and calls['render'] == 0
    second = dict(initial, text='前面',pending_context=result['pending_context'])
    graph.invoke(second)
    assert '多留三秒' in calls['texts'][-1] and '前面' in calls['texts'][-1]
    graph, calls = harness(Interpretation(status='unsupported',message='暂不支持配乐'))
    result = graph.invoke(initial)
    assert result['result_path'] is None and result['pending_context'] is None
    assert calls['render'] == 0


def test_empty_analysis_is_not_repeated(tmp_path):
    graph, calls = harness(Interpretation(status='apply',operations=[Operation(op='set_before',value=8)]))
    initial = state(tmp_path)
    initial.update(events=[], text='前面八秒')
    result = graph.invoke(initial)
    assert calls['analysis'] == calls['render'] == 0
    assert result['result_path'] is None and '进球' in result['message']


def test_no_made_events_no_render(tmp_path):
    graph,calls = harness(None)
    initial=state(tmp_path)
    initial['events']=[Event(id='u',time=1,label='uncertain').model_dump()]
    result=graph.invoke(initial)
    assert calls['render']==0 and result['result_path'] is None


def model_client(payload, status=200):
    def respond(request):
        body=json.loads(request.content)
        assert request.url.path == '/v1/chat/completions'
        assert body['response_format']['type']=='json_object'
        assert request.headers['Authorization']=='Bearer secret'
        return httpx.Response(status,json=payload)
    return httpx.Client(transport=httpx.MockTransport(respond))


def test_openai_compatible_structured_parser():
    answer={'status':'apply','operations':[{'op':'exclude','ordinal':2},{'op':'add_before','value':3}]}
    interpreter=OpenAIInterpreter(base_url='https://example.test/v1',api_key='secret',model='model',
            client=model_client({'choices':[{'message':{'content':json.dumps(answer)}}]}))
    result=interpreter('去掉第二球，每球前面多留三秒',events=EVENTS,plan=EditPlan(),displayed_event_ids=['e1','e2','e3'])
    assert result.operations[1].value==3

@pytest.mark.parametrize('payload,status', [({'error':'secret'},401),
    ({'choices':[{'message':{'content':'not JSON'}}]},200),
    ({'choices':[{'message':{'content':'{"status":"apply","operations":[{"op":"shell","value":3}]}'}}]},200),
    ({'choices':[{'message':{'content':'{"status":"apply","operations":[{"op":"set_speed","value":2}]}'}}]},200),
    ({'choices':[{'message':{'content':'{"status":"apply","operations":[{"op":"add_slow_motion","factor":0.25}]}'}}]},200),
    ({'choices':[{'message':{'content':'{"status":"clarify","operations":[{"op":"set_before","value":3}],"message":"?"}'}}]},200)])
def test_model_failures_sanitized(payload,status):
    interpreter=OpenAIInterpreter(base_url='https://example.test/v1',api_key='secret',model='model',client=model_client(payload,status))
    with pytest.raises(RuntimeError) as error:
        interpreter('改一下',events=EVENTS,plan=EditPlan(),displayed_event_ids=['e1'])
    assert 'secret' not in str(error.value)


def test_http_interpreter_runs_core_composite_in_real_graph(tmp_path):
    answer={'status':'apply','operations':[{'op':'exclude','ordinal':2},{'op':'add_before','value':3}]}
    interpreter=OpenAIInterpreter(base_url='https://example.test/v1',api_key='secret',model='model',
        client=model_client({'choices':[{'message':{'content':json.dumps(answer)}}]}))
    outputs=[]
    def render(video, events, plan, output):
        outputs.append(plan)
        return RenderResult(path=str(output),duration_seconds=10,event_ids=['e1','e3'])
    graph=create_graph(interpreter=interpreter, analyzer=lambda *a,**k: pytest.fail('modification analyzed again'),renderer=render)
    initial=state(tmp_path)
    initial.update(events=[e.model_dump() for e in EVENTS],displayed_event_ids=['e1','e2','e3'],
                   text='去掉第二球，每球前面多留三秒')
    result=graph.invoke(initial)
    assert outputs[0].before_seconds==8 and outputs[0].after_seconds==2
    assert result['displayed_event_ids']==['e1','e3']
    assert result['plan']['excluded_event_ids']==['e2']


def test_next_ordinal_uses_new_display_and_set_vs_add():
    first=apply_operations(EVENTS,EditPlan(),['e1','e2','e3'],[Operation(op='exclude',ordinal=2)])
    second=apply_operations(EVENTS,first,['e1','e3'],[
        Operation(op='exclude',ordinal=2), Operation(op='set_before',value=8),
        Operation(op='set_after',value=3),Operation(op='add_after',value=1)])
    assert second.excluded_event_ids==['e2','e3']
    assert second.before_seconds==8 and second.after_seconds==4


def test_transport_timeout_is_bounded_and_sanitized():
    def fail(request):
        assert request.extensions['timeout']['read']==45
        assert request.extensions['timeout']['connect']==10
        raise httpx.ReadTimeout('secret',request=request)
    interpreter=OpenAIInterpreter(base_url='https://example.test/v1',api_key='secret',model='model',
                                client=httpx.Client(transport=httpx.MockTransport(fail)))
    with pytest.raises(RuntimeError,match='模型服务调用失败') as error:
        interpreter('修改',events=EVENTS,plan=EditPlan(),displayed_event_ids=['e1'])
    assert 'secret' not in str(error.value)


def test_malformed_model_output_never_reaches_render(tmp_path):
    interpreter=OpenAIInterpreter(base_url='https://example.test/v1',api_key='secret',model='model',
          client=model_client({'choices':[{'message':{'content':'{"status":"apply","operations":[]}'}}]}))
    graph=create_graph(interpreter=interpreter, analyzer=lambda *a,**k: pytest.fail('analyze executed'),
                       renderer=lambda *a: pytest.fail('render executed'))
    initial=state(tmp_path)
    initial.update(events=[e.model_dump() for e in EVENTS],text='修改',displayed_event_ids=['e1','e2','e3'])
    with pytest.raises(RuntimeError,match='无效指令'):
        graph.invoke(initial)
    assert initial['plan']==EditPlan().model_dump()


def test_missing_model_configuration_does_not_fallback():
    interpreter=OpenAIInterpreter(base_url='',api_key='',model='')
    with pytest.raises(RuntimeError,match='LLM_BASE_URL'):
        interpreter('前面八秒',events=EVENTS,plan=EditPlan(),displayed_event_ids=['e1'])


def test_initial_upload_calls_no_model_and_uses_real_stages(tmp_path):
    stages=[]
    graph=create_graph(interpreter=lambda *a,**k: pytest.fail('model called on upload'),
        analyzer=lambda *a,**k: Analysis(events=EVENTS,duration_seconds=50),
        renderer=lambda video,events,plan,output: RenderResult(path=str(output),duration_seconds=10,event_ids=['e1','e2','e3']))
    initial=state(tmp_path)
    initial['on_stage']=stages.append
    result=graph.invoke(initial)
    assert stages[0] == 'analyzing'
    assert stages == ['analyzing']
    assert result['result_path'] is None
    assert '确认保留' in result['message']
    assert result['plan']==EditPlan().model_dump()


def test_invalid_base_url_has_clear_configuration_error():
    interpreter=OpenAIInterpreter(base_url='https://[bad',api_key='secret',model='model')
    with pytest.raises(RuntimeError,match='模型服务未配置'):
        interpreter('前面八秒',events=EVENTS,plan=EditPlan(),displayed_event_ids=['e1'])


def test_summary_arrives_before_renderer(tmp_path):
    stages = []
    def render(video, events, plan, output):
        summary = stages[-1]
        assert summary['status'] == 'rendering'
        assert summary['excluded_event_ids'] == ['e2']
        assert summary['excluded_ordinals'] == [2]
        assert summary['before_seconds'] == 8 and summary['after_seconds'] == 2
        assert all(s in summary['message'] for s in ('第 2 球', 'e2', '前 8 秒', '后 2 秒'))
        return RenderResult(path=str(output), duration_seconds=10, event_ids=['e1','e3'])
    graph = create_graph(interpreter=lambda *a, **k: Interpretation(status='apply', operations=[
        Operation(op='exclude',ordinal=2), Operation(op='add_before',value=3)]), renderer=render)
    initial = state(tmp_path)
    initial.update(events=[e.model_dump() for e in EVENTS], displayed_event_ids=['e1','e2','e3'], text='修改', on_stage=stages.append)
    graph.invoke(initial)


def test_effect_operations_update_plan_atomically_and_idempotently():
    plan = EditPlan()
    first = apply_operations(EVENTS, plan, ['e1','e2','e3'],
        [Operation(op='add_slow_motion'), Operation(op='add_transition')])
    assert first.slow_motion == SlowMotion(event_ids=None)
    assert first.transition == Transition()
    # Adding the same effect again, even twice in one request, never stacks it.
    second = apply_operations(EVENTS, plan, ['e1','e2','e3'],
        [Operation(op='add_slow_motion'), Operation(op='add_slow_motion'), Operation(op='add_transition')])
    assert second == first
    # Removal is deterministic, whether or not the effect exists.
    third = apply_operations(EVENTS, first, ['e1','e2','e3'],
        [Operation(op='remove_slow_motion'), Operation(op='remove_transition')])
    assert third.slow_motion is None and third.transition is None
    assert apply_operations(EVENTS, third, ['e1','e2','e3'], [Operation(op='remove_slow_motion')]) == third


def test_slow_motion_ordinals_resolve_one_snapshot():
    result = apply_operations(EVENTS, EditPlan(), ['e1','e2','e3'],
        [Operation(op='add_slow_motion', ordinals=[3, 1, 3])])
    assert result.slow_motion.event_ids == ['e3', 'e1']


@pytest.mark.parametrize('ordinals', [[4], [1, 4]])
def test_invalid_slow_motion_ordinals_are_atomic(ordinals):
    plan = EditPlan()
    with pytest.raises(ValueError, match='编号'):
        apply_operations(EVENTS, plan, ['e1','e2','e3'],
            [Operation(op='add_slow_motion', ordinals=ordinals)])
    assert plan == EditPlan()


def test_slow_motion_targets_removed_by_exclusion_are_rejected():
    plan = apply_operations(EVENTS, EditPlan(), ['e1','e2','e3'],
        [Operation(op='add_slow_motion', ordinals=[2])])
    assert plan.slow_motion.event_ids == ['e2']
    with pytest.raises(ValueError, match='慢动作'):
        apply_operations(EVENTS, plan, ['e1','e2','e3'], [Operation(op='exclude', ordinal=2)])


def test_effect_operations_render_with_explanation_before_renderer(tmp_path):
    stages = []
    def render(video, events, plan, output):
        summary = stages[-1]
        assert summary['slow_motion'] == plan.slow_motion.model_dump()
        assert summary['transition'] == plan.transition.model_dump()
        assert '慢动作' in summary['message'] and '淡入淡出' in summary['message']
        assert '第 2 球' in summary['message']
        return RenderResult(path=str(output), duration_seconds=9.7, event_ids=['e1','e2','e3'])
    graph = create_graph(
        interpreter=lambda *a, **k: Interpretation(status='apply', operations=[
            Operation(op='add_slow_motion', ordinals=[2]), Operation(op='add_transition')]),
        analyzer=lambda *a, **k: pytest.fail('effects re-ran recognition'),
        renderer=render)
    initial = state(tmp_path)
    initial.update(events=[e.model_dump() for e in EVENTS], displayed_event_ids=['e1','e2','e3'],
                   text='第2球进球前1秒慢放，添加淡入淡出', on_stage=stages.append)
    result = graph.invoke(initial)
    assert result['plan']['slow_motion'] == {'event_ids': ['e2'], 'factor': 0.5}
    assert result['plan']['transition'] == {'duration_seconds': 0.3, 'kind': 'fade'}
    assert '慢动作' in result['message'] and '淡入淡出' in result['message']


def test_effect_removal_is_explained_and_renders_without_effects(tmp_path):
    plans = []
    def render(video, events, plan, output):
        plans.append(plan)
        return RenderResult(path=str(output), duration_seconds=8, event_ids=['e1','e2','e3'])
    graph = create_graph(interpreter=lambda *a, **k: Interpretation(status='apply', operations=[
        Operation(op='remove_slow_motion'), Operation(op='remove_transition')]), renderer=render)
    initial = state(tmp_path)
    initial['plan'] = EditPlan(slow_motion=SlowMotion(event_ids=['e2']), transition=Transition()).model_dump()
    initial.update(events=[e.model_dump() for e in EVENTS], displayed_event_ids=['e1','e2','e3'],
                   text='去掉慢动作和转场')
    result = graph.invoke(initial)
    assert result['plan']['slow_motion'] is None and result['plan']['transition'] is None
    assert plans[0].slow_motion is None and plans[0].transition is None
    assert result['message'].startswith('已移除慢动作。已移除转场。')


def test_openai_structured_parser_accepts_effect_operations():
    answer = {'status': 'apply', 'operations': [
        {'op': 'add_slow_motion', 'ordinals': [2]}, {'op': 'add_transition'},
        {'op': 'remove_slow_motion'}, {'op': 'remove_transition'}]}
    interpreter = OpenAIInterpreter(base_url='https://example.test/v1', api_key='secret', model='model',
        client=model_client({'choices': [{'message': {'content': json.dumps(answer)}}]}))
    result = interpreter('第2球慢放并添加转场', events=EVENTS, plan=EditPlan(), displayed_event_ids=['e1','e2','e3'])
    assert [op.op for op in result.operations] == ['add_slow_motion', 'add_transition',
                                                   'remove_slow_motion', 'remove_transition']
    assert result.operations[0].ordinals == [2]


def test_custom_uniform_transition_is_applied_and_reported(tmp_path):
    operation=Operation(op='add_transition',kind='slideleft',duration_seconds=.5)
    updated=apply_operations(EVENTS,EditPlan(),['e1','e2','e3'],[operation])
    assert updated.transition == Transition(kind='slideleft',duration_seconds=.5)
    graph,calls=harness(Interpretation(status='apply',operations=[operation]))
    initial=state(tmp_path)
    initial.update(events=[e.model_dump() for e in EVENTS],displayed_event_ids=['e1','e2','e3'],text='用半秒向左滑动转场')
    result=graph.invoke(initial)
    assert result['plan']['transition']=={'kind':'slideleft','duration_seconds':.5}
    assert '向左滑动' in result['message'] and '0.5' in result['message']


@pytest.mark.parametrize('fields',[
    {'op':'add_transition','kind':'arbitrary_command'},
    {'op':'add_transition','duration_seconds':0},
    {'op':'add_transition','duration_seconds':6},
    {'op':'remove_transition','kind':'fade'},
    {'op':'set_before','value':5,'duration_seconds':.5},
])
def test_invalid_transition_parameters_are_rejected(fields):
    with pytest.raises(ValueError):
        Operation.model_validate(fields)
