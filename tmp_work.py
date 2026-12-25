import sys,json,glob,os,re
sys.path.insert(0,'tobacco-prices/scripts')
import update_prices as u, pdfplumber
d=json.load(open('tobacco-prices/data/prices.json'))
z=d['processed_pdfs']+['202606011_kouriteikahenkou.pdf']
print('NPDF',len(glob.glob('pdfs/*.pdf')))
for f in z:
    p='pdfs/'+f
    if not os.path.exists(p): print('MISSING',f); continue
    with pdfplumber.open(p) as pdf:
        for i,pg in enumerate(pdf.pages):
            W=[[round(w['x0']),round(w['top']),round(w['x1']),round(w['bottom']),u.decode_cids(w['text'])] for w in pg.extract_words(keep_blank_chars=False)]
            T=pg.find_tables({"vertical_strategy":"lines","horizontal_strategy":"lines"})
            E=[]
            for e in pg.edges: E.append([e['orientation'],round(e['x0']),round(e['top']),round(e['x1']),round(e['bottom'])])
            E=sorted(set(map(tuple,E)))
            print('PG '+json.dumps({'f':f,'p':i,'n':len(pdf.pages),'cols':[max(len(r) for r in t.extract()) for t in T],'w':W,'e':E},ensure_ascii=False,separators=(',',':')))
