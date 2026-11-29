import json
from pathlib import Path
from fastapi.testclient import TestClient
from backend.app import Settings, create_app


def test_poster_is_private_cached_and_extracts_event_frame(tmp_path,monkeypatch):
    app=create_app(Settings(data_dir=tmp_path),probe=lambda _:10)
    store=app.state.store;store.create('one','token')
    folder=store.tasks/'one';folder.mkdir();(folder/'source.mp4').write_bytes(b'video')
    with store.connect() as db:
        state=json.loads(db.execute('SELECT state FROM jobs').fetchone()[0])
        state['events']=[{'id':'event','time':4.2,'label':'probable'}]
        db.execute('UPDATE jobs SET state=?',(json.dumps(state),))
    calls=[]
    def ffmpeg(args,**kwargs):
        calls.append(args);Path(args[-1]).write_bytes(b'jpeg')
    monkeypatch.setattr('backend.app.subprocess.run',ffmpeg)
    with TestClient(app) as client:
        url='/api/jobs/one/candidates/event/poster'
        assert client.get(url).status_code==404
        assert client.get(url+'?token=wrong').status_code==404
        response=client.get(url+'?token=token')
        assert response.status_code==200 and response.content==b'jpeg'
        assert response.headers['content-type']=='image/jpeg'
        assert client.get(url+'?token=token').status_code==200
        assert len(calls)==1 and calls[0][calls[0].index('-ss')+1]=='4.2'
        assert client.get('/api/jobs/one/candidates/absent/poster?token=token').status_code==404
