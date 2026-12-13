import type {CSSProperties} from 'react';
import type {Nutrition} from './types';
import './weekly-intake.css';

type Day = Nutrition & {date:string;count:number};

export function WeeklyIntakeChart({days}:{days:Day[]}) {
 const values=days.filter(d=>d.count>0&&d.kcal!=null&&Number.isFinite(d.kcal));
 const peak=Math.max(...values.map(d=>d.kcal!),0);
 const roughStep=(peak||2000)/4;
 const magnitude=10**Math.floor(Math.log10(roughStep));
 const step=([1,2,2.5,5,10].find(n=>n*magnitude>=roughStep)??10)*magnitude;
 const ceiling=step*4;
 const format=(value:number)=>value.toLocaleString('zh-CN',{maximumFractionDigits:1});
 const today=new Date().toLocaleDateString('sv-SE');
 return <div className="weekly-intake">
  <div className="intake-meta"><span>热量摄入 <small>kcal</small></span><span className="intake-legend"><i/>实际记录<span className="intake-count">{values.length} / {days.length} 天有热量数据</span></span></div>
  <div className="intake-chart" role="group" aria-label="最近七天实际记录热量，单位千卡；未记录不代表零摄入">
   <div className="intake-y-axis" aria-hidden="true">{[4,3,2,1,0].map(n=><span key={n} style={{top:`${(4-n)*25}%`}}>{format(step*n)}</span>)}</div>
   <div className="intake-plot">
    <div className="intake-grid" aria-hidden="true">{[0,1,2,3,4].map(n=><i key={n} style={{top:`${n*25}%`}}/>)}</div>
    <div className="intake-columns" style={{'--day-count':Math.max(days.length,1)} as CSSProperties}>{days.map(day=>{
     const known=day.count>0&&day.kcal!=null&&Number.isFinite(day.kcal);
     const state=!day.count?'未记录':known?`${format(day.kcal!)} kcal`:'缺数据';
     const isToday=day.date===today;
     return <div className={`intake-column${isToday?' is-today':''}${known?' has-value':' is-missing'}`} key={day.date} tabIndex={0} aria-label={`${day.date}，${state}，${day.count} 餐`}>
      <div className="intake-bar-area">{known?<div className="intake-bar" style={{height:`${Math.max(0,day.kcal!)/ceiling*100}%`}}><span className="intake-value">{format(Math.round(day.kcal!))}</span></div>:<><span className="intake-missing-label">{state}</span><span className="intake-missing-mark"/></>}</div>
      <span className="intake-date">{day.date.slice(5).replace('-','/')}<small>{isToday?'今天':['日','一','二','三','四','五','六'][new Date(`${day.date}T12:00:00`).getDay()]}</small></span>
      <div className="intake-tooltip" role="tooltip"><strong>{day.date}{isToday?' · 今天':''}</strong><span>{state}</span><small>{day.count?`已记录 ${day.count} 餐`:'当天尚无饮食记录'}</small></div>
     </div>;
    })}</div>
   </div>
  </div>
 </div>;
}
