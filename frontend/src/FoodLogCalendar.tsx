import {useMemo} from 'react';
import {BookOpen,ChevronLeft,ChevronRight} from 'lucide-react';
import type {FoodLog,Ingredient,Nutrition} from './types';
import './food-log-calendar.css';

const weekdays=['一','二','三','四','五','六','日'];
const mealOrder=['早餐','午餐','晚餐','加餐'];
const dateKey=(date:Date)=>`${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}`;
const format=(value:number)=>Math.round(value).toLocaleString('zh-CN');
const sumNutrition=(logs:FoodLog[],key:keyof Nutrition):number|null=>logs.some(log=>log.nutrition[key]==null||!Number.isFinite(log.nutrition[key]))?null:logs.reduce((sum,log)=>sum+log.nutrition[key]!,0);

export function FoodLogCalendar({logs,catalog,selectedDate,onSelectDate}:{logs:FoodLog[];catalog:Ingredient[];selectedDate:string;onSelectDate:(date:string)=>void}) {
 const today=dateKey(new Date());
 const selected=new Date(`${selectedDate}T12:00:00`);
 const year=selected.getFullYear(),month=selected.getMonth();
 const firstDay=new Date(year,month,1,12);
 const offset=(firstDay.getDay()+6)%7;
 const daysInMonth=new Date(year,month+1,0,12).getDate();
 const cellCount=Math.ceil((offset+daysInMonth)/7)*7;
 const byDate=useMemo(()=>{const groups=new Map<string,FoodLog[]>();for(const log of logs)groups.set(log.date,[...(groups.get(log.date)||[]),log]);return groups},[logs]);
 const ingredients=useMemo(()=>new Map(catalog.map(item=>[item.id,item])),[catalog]);
 const dayLogs=[...(byDate.get(selectedDate)||[])].sort((a,b)=>{const rank=(meal:string)=>{const index=mealOrder.indexOf(meal);return index<0?mealOrder.length:index};return rank(a.meal_type)-rank(b.meal_type)});
 const dailyKcal=sumNutrition(dayLogs,'kcal');
 const monthLogs=logs.filter(log=>log.date.startsWith(`${year}-${String(month+1).padStart(2,'0')}-`));
 const monthDays=new Set(monthLogs.map(log=>log.date)).size;
 const shiftMonth=(delta:number)=>onSelectDate(dateKey(new Date(year,month+delta,1,12)));
 const dateLabel=selected.toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long'});
 return <section className="food-calendar panel" aria-label="饮食日历">
  <div className="food-calendar-heading"><div><h2>我的饮食日历</h2><p>把每一天的饮食，记在日历里。</p></div><span className="mini-badge">实际饮食记录</span></div>
  <div className="food-calendar-toolbar"><h3 aria-live="polite">{year} 年 {month+1} 月</h3><div className="food-calendar-controls"><button type="button" className="icon-btn" aria-label="上个月" onClick={()=>shiftMonth(-1)}><ChevronLeft size={19}/></button><button type="button" className="food-calendar-today" onClick={()=>onSelectDate(today)}>今天</button><button type="button" className="icon-btn" aria-label="下个月" onClick={()=>shiftMonth(1)}><ChevronRight size={19}/></button></div></div>
  <div className="food-calendar-weekdays" aria-hidden="true">{weekdays.map(day=><span key={day}>{day}</span>)}</div>
  <div className="food-calendar-grid" role="group" aria-label={`${year}年${month+1}月，每日记录热量，单位千卡`}>{Array.from({length:cellCount},(_,index)=>{
   const day=index-offset+1;
   if(day<1||day>daysInMonth)return <span className="food-calendar-spacer" key={`empty-${index}`} aria-hidden="true"/>;
   const key=dateKey(new Date(year,month,day,12)),entries=byDate.get(key)||[],kcal=sumNutrition(entries,'kcal');
   const isToday=key===today,isSelected=key===selectedDate;
   return <button type="button" key={key} className={`food-calendar-day${entries.length?' has-records':''}${isToday?' is-today':''}${isSelected?' is-selected':''}`} aria-label={`${key}${isToday?'，今天':''}，${entries.length?`已记录${entries.length}餐，${kcal==null?'热量缺数据':`${format(kcal)}千卡`}`:'无记录，0千卡'}`} aria-pressed={isSelected} aria-current={isToday?'date':undefined} aria-controls="food-calendar-detail" onClick={()=>onSelectDate(key)}><span className="food-calendar-day-number">{day}{isToday&&<i aria-hidden="true"/>}</span><span className="food-calendar-kcal">{kcal==null?'缺数据':format(kcal)}</span><span className="food-calendar-day-unit">kcal</span>{entries.length>0&&<span className="food-calendar-record-mark" aria-hidden="true"/>}</button>;
  })}</div>
  <div className="food-calendar-caption"><span>本月已记录 <strong>{monthDays}</strong> 天 · <strong>{monthLogs.length}</strong> 餐</span><span><i/>有饮食记录</span></div>
  <p className="food-calendar-note">无记录的日期显示 0，不代表实际摄入为零；已有记录的热量缺失时显示“缺数据”。照片记录为估算。</p>
  <div className="food-calendar-detail" id="food-calendar-detail" role="region" aria-label="当天饮食详情" aria-live="polite" aria-atomic="true">
   <div className="food-calendar-detail-heading"><div><h3>{dateLabel}{selectedDate===today&&<span>今天</span>}</h3><p>{dayLogs.length?`已记录 ${dayLogs.length} 餐`:'当天尚无饮食记录'}</p></div><strong className="food-calendar-total">{dailyKcal==null?'缺数据':format(dailyKcal)}<small> kcal</small></strong></div>
   {dayLogs.length?<div className="food-calendar-meals">{dayLogs.map(log=><article className="log-card" key={log.id}><span className="log-icon" aria-hidden="true">{log.meal_type==='早餐'?'🥣':log.meal_type==='加餐'?'🍎':'🥗'}</span><div className="food-calendar-meal-body"><span className="eyebrow">{log.meal_type}{log.source==='照片估算'?' · 照片估算':''}</span><h3>{log.title}</h3><p>{log.source==='照片估算'?log.photo_snapshot?.foods.map(food=>food.name).join('、'):log.items.map(item=>{const ingredient=ingredients.get(item.ingredient_id);return `${ingredient?.name||item.ingredient_id} ${item.quantity}${ingredient?.unit||'g'}`}).join(' · ')}</p></div><strong>{log.nutrition.kcal==null?'缺数据':format(log.nutrition.kcal)}<small> kcal</small></strong></article>)}</div>:<div className="food-calendar-empty"><BookOpen size={26}/><p>这一天还没有记下的一餐</p><span>可以在“手动记一餐”中选择此日期，补记当天饮食。</span></div>}
  </div>
 </section>;
}
