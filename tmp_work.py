import sys,json,glob,os,re,unicodedata
sys.path.insert(0,'tobacco-prices/scripts')
import update_prices as u, pdfplumber
exec(compile(open('tmp_geom.py',encoding='utf-8').read(),'g','exec'),u.__dict__)
def new(path,dt):
    res=[];pr=[];c=None
    with pdfplumber.open(path) as pdf:
        for pg in pdf.pages:
            W=[(w['x0'],w['top'],w['x1'],w['bottom'],u.decode_cids(w['text'])) for w in pg.extract_words()]
            E=[(e['orientation'],e['x0'],e['top'],e['x1'],e['bottom']) for e in pg.edges]
            r,p,c=u.parse_table_by_position(W,E,dt,c); res+=r; pr+=p
    return res,pr
k=lambda p:(p['category'],re.sub(r'[\s・]','',p['name']),re.sub(r'\s','',p['product_type']),p['price'],p['date'])
to=tn=0
out=[]
for path in sorted(glob.glob('pdfs/*.pdf')):
    f=os.path.basename(path); m=re.match(r'(\d{4})(\d\d)(\d\d)',f); dt='-'.join(m.groups())
    if f.startswith('202606011'): dt='2026-06-11'
    try: old=u.parse_pdf_table(open(path,'rb').read(),dt,'henkou' in f)
    except Exception as e: old=[]; print('X OLDERR',f,repr(e)[:80])
    try: nw,pr=new(path,dt)
    except Exception as e: nw,pr=[],['ERR '+repr(e)[:120]]
    O={k(p) for p in old}; N={k(p) for p in nw}; to+=len(old); tn+=len(nw)
    if pr or O!=N or len(nw)<len(old): print('X',f,'old',len(old),'new',len(nw),'only_old',[list(x) for x in sorted(O-N)][:4],'only_new',[list(x) for x in sorted(N-O)][:3],'prob',pr[:4])
    out.append((f,dt,nw))
print('X TOTAL old',to,'new',tn)
