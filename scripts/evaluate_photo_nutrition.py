"""Image-only pilot on Nutrition5k. Never sends annotation/weight to the model.

Run on the server with dedicated vision env loaded. Downloads only 30 RGB
images and public metadata, not the full dataset. This is a convenience sample,
not the official paper protocol and not a Chinese-food or packaged-food test.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import hashlib
import io
import json
from pathlib import Path
import statistics
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from food_agent.photo_nutrition import PhotoProvider, calculate
from food_agent.ingredients import LocalIngredientRepository

BASE='https://storage.googleapis.com/nutrition5k_dataset/'
PREFIX='nutrition5k_dataset/'

def fetch(url):
    with urllib.request.urlopen(url,timeout=45) as r: return r.read()

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',required=True);parser.add_argument('--count',type=int,default=30)
    args=parser.parse_args();folder=Path(args.output);folder.mkdir(parents=True,exist_ok=True)
    metadata={};provenance=[]
    for cafe in (1,2):
        url=BASE+PREFIX+f'metadata/dish_metadata_cafe{cafe}.csv';data=fetch(url)
        (folder/f'cafe{cafe}.csv').write_bytes(data)
        provenance.append({'url':url,'sha256':hashlib.sha256(data).hexdigest()})
        for row in csv.reader(io.StringIO(data.decode())):
            if len(row)<6:continue
            try:
                metadata[row[0]]={'kcal':float(row[1]),'mass_g':float(row[2]),'fat':float(row[3]),'carbs':float(row[4]),'protein':float(row[5]),
                    'ingredients':[row[i+1] for i in range(6,len(row)-6,7)]}
            except (ValueError,IndexError):continue
    listing=fetch(BASE+'?prefix='+PREFIX+'imagery/realsense_overhead/&max-keys=1000')
    (folder/'listing.xml').write_bytes(listing)
    ns={'s':'http://doc.s3.amazonaws.com/2006-03-01'}
    keys=[e.text for e in ET.fromstring(listing).findall('s:Contents/s:Key',ns)]
    keys=[k for k in keys if k.endswith('/rgb.png') and k.split('/')[-2] in metadata]
    # Deterministic spread across dish timestamps, rather than the first plates.
    keys=sorted(keys,key=lambda k:hashlib.sha256(('photo-pilot-v1:'+k).encode()).hexdigest())[:args.count]
    if len(keys)<args.count:raise RuntimeError('Insufficient labelled RGB images')
    rows=[];catalog=LocalIngredientRepository().all()
    def evaluate(key):
        dish=key.split('/')[-2];path=folder/(dish+'.png');data=fetch(BASE+key);path.write_bytes(data)
        truth=metadata[dish];start=time.monotonic()
        row={'dish_id':dish,'image_url':BASE+key,'sha256':hashlib.sha256(data).hexdigest(),'truth':truth}
        try:
            # The label, dish ID, mass and nutritional truth are never model input.
            result=calculate(PhotoProvider().predict(image=data),catalog)
            row.update(status='ok',prediction=result,seconds=round(time.monotonic()-start,2))
            for name in ('kcal','protein','carbs','fat'):
                value=result['nutrition'][name]
                row[name+'_absolute_error']=None if value is None else abs(value-truth[name])
            mass=sum(f['quantity'] for f in result['foods']) if all(f['unit']=='g' for f in result['foods']) else None
            row['predicted_mass_g']=mass;row['mass_absolute_error_g']=None if mass is None else abs(mass-truth['mass_g'])
            row['kcal_percentage_error']=None if result['nutrition']['kcal'] is None else 100*abs(result['nutrition']['kcal']-truth['kcal'])/truth['kcal']
        except Exception as exc:row.update(status='failed',error=str(exc) if type(exc).__name__=='PhotoError' else type(exc).__name__)
        return row
    with ThreadPoolExecutor(max_workers=2) as executor:
        for future in as_completed([executor.submit(evaluate,key) for key in keys]):
            row=future.result();rows.append(row)
            with (folder/'results.jsonl').open('a',encoding='utf-8') as f:f.write(json.dumps(row,ensure_ascii=False)+'\n')
            print(f"{len(rows)}/{len(keys)} {row['dish_id']} {row['status']}",flush=True)
    valid=[r for r in rows if r['status']=='ok' and r['kcal_percentage_error'] is not None]
    masses=[r['mass_absolute_error_g'] for r in rows if r.get('mass_absolute_error_g') is not None]
    summary={'dataset':'Nutrition5k overhead RGB convenience pilot','sample_rule':'sha256(photo-pilot-v1:key) first 30 from first 1000 listed objects',
        'requested':args.count,'analyzed':len(rows),'valid_kcal':len(valid),'failed':sum(r['status']!='ok' for r in rows),
        'kcal_mae':statistics.mean(r['kcal_absolute_error'] for r in valid) if valid else None,
        'kcal_mape_percent':statistics.mean(r['kcal_percentage_error'] for r in valid) if valid else None,
        'kcal_median_ape_percent':statistics.median(r['kcal_percentage_error'] for r in valid) if valid else None,
        'mass_evaluable':len(masses),'mass_mae_g':statistics.mean(masses) if masses else None,
        'hardest_dish_ids':[r['dish_id'] for r in sorted(valid,key=lambda r:r['kcal_percentage_error'],reverse=True)[:5]],
        'provenance':provenance,
        'limits':['No depth, weight or labels provided to model','Not an official Nutrition5k evaluation','No manual food identification accuracy score','Does not establish Chinese mixed-dish, beverage or packaged-food performance','No guaranteed accuracy from this pilot']}
    (folder/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2),flush=True)

if __name__=='__main__':main()
