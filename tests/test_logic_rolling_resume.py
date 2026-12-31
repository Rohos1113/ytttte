import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import nodes


@pytest.mark.asyncio
async def test_logic_rolling_four_resume_and_source_context(monkeypatch,tmp_path):
    frames=[SimpleNamespace(number=i,uuid=str(i),attrs={'персонажи':[],'сцена':f'source{i}'}) for i in range(1,7)]
    frames[0].attrs['логика_сцены']={'таймлайн':[{'existing':True}], 'после_сцены':{'kept':True}}
    started={i:asyncio.Event() for i in range(2,7)}
    release={i:asyncio.Event() for i in range(2,7)}
    active=maximum=dbactive=0
    prompts={}
    written=[]
    saved={}
    def scene(f):
        return {'id':f.uuid,'номер':f.number,'персонажи':[]}
    async def ask(p,key,prompt,accompany):
        nonlocal active,maximum
        if prompt.startswith('review:'):
            return {'ок':True,'проблемы':[]}
        j=json.loads(prompt)
        i=j['scene']['номер']
        prompts[i]=j
        active+=1
        maximum=max(maximum,active)
        started[i].set()
        try:
            await release[i].wait()
            return {'таймлайн':[{'n':i}]}
        finally:
            active-=1
    async def write(s,p,uid,patch):
        nonlocal dbactive
        dbactive+=1
        assert dbactive==1
        await asyncio.sleep(0)
        written.append(int(uid))
        dbactive-=1
    def render(master,**kw):
        if master=='review':
            return 'review:'+kw['ЛОГИКА']
        return json.dumps({'scene':json.loads(kw['СЦЕНА']),'previous':kw['ПРЕДЫДУЩАЯ_СЦЕНА']})
    apply=SimpleNamespace(load_scenes=AsyncMock(return_value=frames),load_characters=AsyncMock(return_value={}),write_scene_attrs=write,save_artifact=lambda p,k,n,v:saved.update(v) or tmp_path/n)
    monkeypatch.setattr(nodes,'_apply',lambda:apply)
    monkeypatch.setattr(nodes,'_scene_dict',scene)
    monkeypatch.setattr(nodes,'_speech_of',lambda f:{'реплики':[]})
    monkeypatch.setattr(nodes,'_read_master',lambda *a:'master')
    monkeypatch.setattr(nodes,'_read_group_prompt',lambda *a:'review')
    monkeypatch.setattr(nodes,'_render',render)
    monkeypatch.setattr(nodes,'_ask_json',ask)
    monkeypatch.setattr(nodes,'_logic_problems',lambda *a:[])
    monkeypatch.setattr(nodes,'_logic_after_states',lambda p:{})
    project=SimpleNamespace(id=4,data_dir=tmp_path)
    session=SimpleNamespace(commit=AsyncMock())
    task=asyncio.create_task(nodes._run_logic(session,project,node_key='logic'))
    try:
        await asyncio.wait_for(asyncio.gather(*(started[i].wait() for i in range(2,6))),1)
        assert maximum==4 and not started[6].is_set()
        assert 'kept' in prompts[2]['previous']
        assert 'source2' in prompts[3]['previous'] and 'логика ещё не готова' in prompts[3]['previous']
        release[3].set()
        await asyncio.wait_for(started[6].wait(),1)
        assert not release[2].is_set()
        for e in release.values():
            e.set()
        await asyncio.wait_for(task,1)
        assert sorted(written)==[2,3,4,5,6]
        assert len(saved['сцены'])==6 and saved['сцены']['1']==frames[0].attrs['логика_сцены']
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task,return_exceptions=True)
