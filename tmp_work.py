import sys,json,os
sys.path.insert(0,'tobacco-prices/scripts')
import update_prices as u
raw=open('pdfs/index.html').read()
try: raw=raw.encode('latin-1')
except UnicodeEncodeError: raw=raw.encode('utf-8')
class R: content=raw
i=raw.find(b'202606011'); print('HTML',raw[i-200:i+200].decode('utf-8','replace').replace('\n',' '))
u.fetch_with_retry=lambda *a,**k:R()
for l in u.fetch_pdf_links():
    items,prob=u.parse_pdf_table(open('pdfs/'+l['filename'],'rb').read(),l['date'])
    print('J '+json.dumps({'f':l['filename'],'d':l['date'],'p':prob,'i':[[x[k] for k in('category','name','product_type','country','price','old_price','date')] for x in items]},ensure_ascii=False,separators=(',',':')))
