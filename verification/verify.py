from pathlib import Path
import io, time, sys, json, itertools, collections, re
from auditor.web import create_app
app=create_app()
client=app.test_client()
def post(label, files, real=False, mask=True):
    start=time.monotonic()
    fields={role: (io.BytesIO(path.read_bytes()), (f'Вложение {n}'+path.suffix if mask else path.name)) for n,(role,path) in enumerate(files.items(),1)}
    r=client.post('/api/jobs',data=fields)
    if r.status_code != 202:
        print(label,"rejected",r.status_code,flush=True)
        return
    url='/api/jobs/'+r.json['id']
    while True:
        job=client.get(url).json
        if job['status'] in {'failed','partial','done'}:break
        assert time.monotonic()-start<600,label
        time.sleep(0.04)
    if job['status']=='failed':
        print(label,"failed",job.get('error','')[:130] if not real else 'private',flush=True)
    else:
        assert client.get(url+'/result.json').json==job,label
        assert len(job['documents'])==len(files)
        ids=[]
        for d in job['documents']:
            assert client.get(url+'/documents/'+d['id']).data==files[d['id']].read_bytes()
            for f in d['content']:
                for frag in [f,*f.get('cells',[])]:
                    assert frag['location'],label
                    ids.append(frag['id'])
        assert len(ids)==len(set(ids)),label
        out=job['result']
        links=[s for f in out['findings'] for s in f['sources']]
        assert all(f['sources'] for f in out['findings']),label
        assert set(links)<=set(ids),label
        assert set(out['coverage']['unreviewed'])<=set(ids),label
        codes=[f['code'] for f in out['findings'] if f["type"]!='manual']
        manual=[f['code'] for f in out['findings'] if f["type"]=='manual']
        calc=[(f["code"],f['computed'],f['claimed']) for f in out['calculations']] if not real else []
        extra={} if real else {'calc':calc,'reasons':[f.get('explanation','') for f in out['findings']]}
        result=dict(case=label,status=job['status'],time=round(time.monotonic()-start,2),docs=len(files),pages=sum(d['pages'] for d in job['documents']),refs=len(links),frags=len(ids),operations=len(out["calculations"]),unreviewed=len(out["coverage"]["unreviewed"]),ocr=sum(len(d["ocr_pages"]) for d in job["documents"]),ocr_pending=sum(len(d["unverified_raster_pages"]) for d in job["documents"]),codes=codes,manual=manual,**extra)
        print(json.dumps(result,ensure_ascii=False),flush=True)
    assert client.post(url+'/release').status_code==204
def standard(num,quick=False, suite='standard'):
    for n in num:
        base=Path('/new')/suite/n
        for extensions in itertools.product(('xlsx','pdf','docx'),repeat=4):
            if quick and len(set(extensions))!=1:continue
            files={role:base/(role+'.'+ext) for role,ext in zip(['application','specification','budget','report'],extensions)}
            post(suite+'-'+n+'-'+''.join(e[0] for e in extensions),files)
if 'arc' in sys.argv:
    for folder in sorted(Path('/new/archive').glob('[0-9][0-9]')):
        post('archive-'+folder.name,{p.stem:p for p in folder.glob('*.pdf') if not p.name.startswith('.')})
if 'std' in sys.argv:standard(['01','02','03'],'quick' in sys.argv)
if 'hold' in sys.argv:standard(['01','02'],'quick' in sys.argv,'hold')
