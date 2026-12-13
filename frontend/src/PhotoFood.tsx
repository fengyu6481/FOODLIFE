import {useEffect,useRef,useState} from 'react';
import {Camera,Check,Flame,Leaf,LoaderCircle,Plus,Upload,X} from 'lucide-react';
import {api} from './api';
import type {Nutrition} from './types';

type Food={name:string;state:'raw'|'cooked'|'ready'|'unknown';quantity:number;unit:'g'|'ml';portion:string;per_100:Nutrition;assumptions:string[];source?:string};
type Analysis={id:string;foods:Food[];nutrition:Nutrition;consumed_fraction:number;assumptions:string[];source:string;message:string};
const dateToday=()=>new Date().toLocaleDateString('sv-SE');
const stateNames={raw:'生食材',cooked:'熟食',ready:'即食',unknown:'状态不确定'};

export function PhotoFood({configured,onRecorded}:{configured:boolean;onRecorded:()=>Promise<void>}){
 const [analysis,setAnalysis]=useState<Analysis|null>(null),[foods,setFoods]=useState<Food[]>([]),[preview,setPreview]=useState('');
 const [pending,setPending]=useState(false),[saving,setSaving]=useState(false),[error,setError]=useState(''),[note,setNote]=useState(''),[dirty,setDirty]=useState(false),[fraction,setFraction]=useState(1),[saved,setSaved]=useState(false);
 const [title,setTitle]=useState('我的一餐'),[date,setDate]=useState(dateToday()),[meal,setMeal]=useState('午餐');
 const input=useRef<HTMLInputElement>(null),sequence=useRef(0),saveId=useRef(crypto.randomUUID()),busyRef=useRef(false),saveRef=useRef(false);
 useEffect(()=>()=>{if(preview)URL.revokeObjectURL(preview)},[preview]);
 useEffect(()=>()=>{sequence.current++},[]);
 const accept=(result:Analysis)=>{setAnalysis(result);setFoods(result.foods);setFraction(result.consumed_fraction);setDirty(false);setNote('');setSaved(false);saveId.current=crypto.randomUUID()};
 const upload=async(file:File)=>{
  setError('');
  if(file.size>2*1024*1024){setError('图片最大2MB，请压缩后重试。');return}
  if(!['image/jpeg','image/png','image/webp'].includes(file.type)){setError('请选择JPG、PNG或WEBP图片。');return}
  const request=++sequence.current;busyRef.current=true;setPending(true);
  const nextPreview=URL.createObjectURL(file);
  try{
   const data=new FormData();data.append('file',file);
   const result=await api<Analysis>('/food-images/analyze',data);
   if(request!==sequence.current){URL.revokeObjectURL(nextPreview);return}
   setPreview(nextPreview);accept(result);setTitle(result.foods.map(f=>f.name).join('、').slice(0,100));
  }catch(e){URL.revokeObjectURL(nextPreview);if(request===sequence.current)setError((e as Error).message)}
  finally{if(request===sequence.current){busyRef.current=false;setPending(false)}}
 };
 const refine=async()=>{
  if(!analysis||busyRef.current||saveRef.current)return;
  if(foods.some(f=>!f.name.trim()||!Number.isFinite(f.quantity)||f.quantity<=0||f.quantity>10000)){setError('请填写食物名称和0至10000之间的正数份量。');return}
  const request=++sequence.current;busyRef.current=true;setPending(true);setError('');
  try{
   const result=await api<Analysis>('/food-images/'+analysis.id+'/refine',{note,consumed_fraction:fraction,
    foods:foods.map(({name,state,quantity,unit,portion,per_100,assumptions})=>({name,state,quantity,unit,portion,per_100,assumptions}))});
   if(request===sequence.current)accept(result);
  }catch(e){if(request===sequence.current)setError((e as Error).message)}
  finally{if(request===sequence.current){busyRef.current=false;setPending(false)}}
 };
 const record=async()=>{
  if(!analysis||dirty||pending||saveRef.current||saved)return;
  saveRef.current=true;setSaving(true);setError('');
  try{
   await api('/food-logs',{title,date,meal_type:meal,image_estimate_id:analysis.id,request_id:saveId.current});
   setSaved(true);await onRecorded();
  }catch(e){setError((e as Error).message)}finally{saveRef.current=false;setSaving(false)}
 };
 const edit=(index:number,patch:Partial<Food>)=>{setFoods(rows=>rows.map((r,i)=>i===index?{...r,...patch}:r));setDirty(true)};
 return <div className="two-column photo-layout">
  <section className="panel photo-main">
   <div className="panel-title"><h2><Camera size={20}/>看见食物，了解营养</h2><span className="mini-badge">拍照即估算</span></div>
   <div className="stepper"><span className="current">1 拍照上传</span><span>›</span><span>2 自动估算</span><span>›</span><span>3 可选修改并记录</span></div>
   {!configured&&<div className="notice" role="status">识图服务尚未配置专用密钥，请联系管理员。</div>}
   <button className="upload-area" disabled={!configured||saving} onClick={()=>input.current?.click()}>
    {preview?<><img src={preview} alt="当前估算对应的食物照片"/><p>重新拍照 / 更换图片</p></>:<><span className="upload-icon"><Upload size={30}/></span><h3>上传这一餐的照片</h3><p>自动识别食物、估计份量和热量，无需先填克数</p><small>JPG / PNG / WEBP · 最大2MB</small></>}
   </button>
   <input ref={input} aria-label="上传食物照片" type="file" accept="image/jpeg,image/png,image/webp" hidden onChange={e=>{const f=e.target.files?.[0];e.target.value='';if(f)void upload(f)}}/>
   {pending&&<div className="notice" role="status"><LoaderCircle className="spin" size={16}/>{analysis?'正在更新估算，此前结果仍保留…':'正在识别食物并估算营养…'}</div>}
   {error&&<div className="notice photo-error" role="alert">{error}</div>}
   {analysis&&<>
    <div className="section-title"><h3>这一餐里有什么</h3><span className="mini-badge">{analysis.foods.length}种食物</span></div>
    {analysis.foods.map((food,index)=><article className="photo-food" key={index}><div><strong>{food.name}</strong><p>{food.portion||'估计份量'} · 约{food.quantity}{food.unit} · {stateNames[food.state]}</p><small>{food.source?.startsWith('食品库')?'食品库基准 × 估计份量':'模型估算'}</small></div></article>)}
    <details className="photo-details"><summary>调整食物与份量（可选）</summary>
     <p className="form-note">份量是照片中整份食物的估计值；摄入比例在右侧单独选择。</p>
     {foods.map((food,index)=><div className="photo-edit" key={index}>
      <label className="field">食物名称<input aria-label={'食物名称'+(index+1)} value={food.name} disabled={pending||saving} onChange={e=>edit(index,{name:e.target.value})}/></label>
      <div className="input-grid"><label className="field">整份数量<input aria-label={'估计份量'+(index+1)} type="number" min="0.1" max="10000" step="any" value={food.quantity} disabled={pending||saving} onChange={e=>edit(index,{quantity:Number(e.target.value)})}/></label>
      <label className="field">单位<select value={food.unit} disabled={pending||saving} onChange={e=>edit(index,{unit:e.target.value as Food['unit']})}><option value="g">克 g</option><option value="ml">毫升 ml</option></select></label></div>
      <div className="panel-title"><label className="field">食物状态<select value={food.state} disabled={pending||saving} onChange={e=>edit(index,{state:e.target.value as Food['state']})}>{Object.entries(stateNames).map(([key,value])=><option key={key} value={key}>{value}</option>)}</select></label><button className="text-button" aria-label={'移除'+food.name} disabled={foods.length===1||pending||saving} onClick={()=>{setFoods(foods.filter((_,i)=>i!==index));setDirty(true)}}><X size={15}/>移除</button></div>
     </div>)}
     <button className="text-button" disabled={pending||saving||foods.length>=30} onClick={()=>{setFoods([...foods,{name:'新增食物',state:'unknown',quantity:1,unit:'g',portion:'请填写整份数量或在补充说明中描述',per_100:{kcal:null,protein:null,carbs:null,fat:null},assumptions:[]}]);setDirty(true)}}><Plus size={15}/>添加食物</button>
    </details>
    <label className="field">补充一句，让估算更贴近实际<textarea value={note} maxLength={2000} disabled={pending||saving} onChange={e=>{setNote(e.target.value);setDirty(true)}} placeholder="例如：米饭只有半碗、少油、这是两人份"/></label>
    <button className="secondary" disabled={pending||saving||!dirty} onClick={()=>void refine()}>{pending?<LoaderCircle className="spin" size={16}/>:<Check size={16}/>}应用修改，重新估算</button>
   </>}
   <div className="notice subtle"><Leaf size={18}/><p>照片估算仅供日常记录，份量和烹调用油可能存在偏差。</p></div>
  </section>
  <section className="panel photo-summary"><h2><Flame size={20}/>这一餐的营养</h2>
   {analysis?<>
    <p className="muted">{analysis.consumed_fraction===1?'按照片中整份估算':`按整份的${Math.round(analysis.consumed_fraction*100)}%估算`} · 照片估算</p>
    <div className="nutrient-grid">{([['热量','kcal','kcal'],['蛋白质','protein','g'],['碳水','carbs','g'],['脂肪','fat','g']] as const).map(([label,key,unit])=><div key={key}><strong>{analysis.nutrition[key]===null?'待补':Math.round(analysis.nutrition[key]!)}<small>{unit}</small></strong><span>{label}</span></div>)}</div>
    <label className="field">这份食物吃了多少<select aria-label="摄入比例" value={fraction} disabled={pending||saving} onChange={e=>{setFraction(Number(e.target.value));setDirty(true)}}>{[[1,'整份'],[.75,'四分之三'],[.5,'一半 / 两人均分'],[1/3,'三分之一'],[.25,'四分之一']].map(([v,label])=><option key={v} value={v}>{label}</option>)}</select></label>
    {dirty&&<div className="notice">修改尚未应用，请先点击“应用修改，重新估算”。</div>}
    <details className="photo-details"><summary>估算依据与假设</summary><p className="form-note">份量由照片估计，营养基准见每项食物来源。熟食不按生食材重量计算。</p>{[...analysis.assumptions,...analysis.foods.flatMap(f=>f.assumptions)].map((text,i)=><p className="form-note" key={i}>{text}</p>)}</details>
    <label className="field">这顿饭叫什么<input maxLength={100} value={title} disabled={saving||saved} onChange={e=>setTitle(e.target.value)}/></label>
    <div className="input-grid"><label className="field">日期<input type="date" value={date} disabled={saving||saved} onChange={e=>setDate(e.target.value)}/></label><label className="field">餐次<select value={meal} disabled={saving||saved} onChange={e=>setMeal(e.target.value)}>{['早餐','午餐','晚餐','加餐'].map(value=><option key={value}>{value}</option>)}</select></label></div>
    <button className="primary full" disabled={pending||saving||dirty||saved||!title.trim()||!date} onClick={()=>void record()}>{saving?<LoaderCircle className="spin" size={17}/>:<Check size={17}/>} {saved?'已记入饮食手记':saving?'正在保存…':'记入饮食手记'}</button>
    <p className="form-note">保存的是照片估算，不代表已经称重确认。</p>
   </>:<div className="empty"><span><Camera size={28}/></span><h3>拍下这一餐，自动了解营养</h3><p>上传后就能看到估算结果，无需手动填写食材。</p></div>}
  </section>
 </div>
}
