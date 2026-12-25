import sys,json,os
sys.path.insert(0,'tobacco-prices/scripts')
import update_prices as u
class R: text=open('pdfs/index.html').read()
u.fetch_with_retry=lambda *a,**k:R()
for l in u.fetch_pdf_links():
    items,prob=u.parse_pdf_table(open('pdfs/'+l['filename'],'rb').read(),l['date'])
    print('J '+json.dumps({'f':l['filename'],'d':l['date'],'p':prob,'i':[[x[k] for k in('category','name','product_type','country','price','old_price','date')] for x in items]},ensure_ascii=False,separators=(',',':')))
