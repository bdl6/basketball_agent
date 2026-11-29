import importlib
import os
from pathlib import Path
from backend import env


def test_default_env_is_project_root_not_working_directory(tmp_path,monkeypatch):
    root=tmp_path/'project';root.mkdir()
    (root/'.env').write_text('ENV_TEST_ROOT=from_file\n',encoding='utf8')
    elsewhere=tmp_path/'elsewhere';elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr(env,'PROJECT_ROOT',root,raising=False)
    monkeypatch.delenv('ENV_FILE',raising=False)
    monkeypatch.delenv('ENV_TEST_ROOT',raising=False)
    env.load_env()
    assert os.environ['ENV_TEST_ROOT']=='from_file'
    monkeypatch.delenv('ENV_TEST_ROOT')


def test_bom_quotes_and_process_values_win(tmp_path,monkeypatch):
    path=tmp_path/'.env'
    path.write_text('ENV_TEST_BOM="value=with equals"\nENV_TEST_EXISTING=file\n',encoding='utf-8-sig')
    monkeypatch.delenv('ENV_TEST_BOM',raising=False)
    monkeypatch.setenv('ENV_TEST_EXISTING','process')
    assert env.load_env(path)==1
    assert os.environ['ENV_TEST_BOM']=='value=with equals'
    assert os.environ['ENV_TEST_EXISTING']=='process'
    monkeypatch.delenv('ENV_TEST_BOM')


def test_relative_override_is_resolved_from_project_root(tmp_path,monkeypatch):
    (tmp_path/'custom.env').write_text('ENV_TEST_OVERRIDE=yes\n',encoding='utf8')
    monkeypatch.setattr(env,'PROJECT_ROOT',tmp_path,raising=False)
    monkeypatch.setenv('ENV_FILE','custom.env')
    monkeypatch.delenv('ENV_TEST_OVERRIDE',raising=False)
    env.load_env()
    assert os.environ['ENV_TEST_OVERRIDE']=='yes'
    monkeypatch.delenv('ENV_TEST_OVERRIDE')


def test_entrypoints_invoke_shared_loader(monkeypatch):
    calls=[]
    monkeypatch.setattr(env,'load_env',lambda *a,**k:calls.append(True))
    import backend.app, backend.worker, backend.runner
    for module in (backend.app,backend.worker,backend.runner):importlib.reload(module)
    assert len(calls)>=3
