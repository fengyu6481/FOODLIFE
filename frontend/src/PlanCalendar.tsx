import {useMemo,useState} from 'react';
import {BookOpen,ChevronLeft,ChevronRight} from 'lucide-react';
import type {FoodLog,JournalPlan} from './types';
import './food-log-calendar.css';
import './plan-calendar.css';

type Meal=JournalPlan['context']['revisions'][number]['meals'][number];
type PlanEntry={plan:JournalPlan;meal:Meal;date:string;memberIds:string[]};
const weekdays=['一','二','三','四','五','六','日'];
const mealOrder=['早餐','午餐','晚餐','加餐'];
const allMembers='__all_members__';
const key=(date:Date)=>date.toLocaleDateString('sv-SE');
const format=(value:number)=>Math.round(value).toLocaleString('zh-CN');
export const plannedDate=(start:string,day:number)=>{const date=new Date(start+'T12:00:00');date.setDate(date.getDate()+day-1);return key(date)};
export const mealMembers=(plan:JournalPlan,meal:Meal)=>[...new Set(meal.dishes.flatMap(dish=>dish.portions.map(portion=>portion.member_id)))].map(id=>({id,name:(plan.context.members||plan.context.revisions[0]?.context_snapshot.members)?.find(member=>member.id===id)?.name||'用餐成员'}));

export function PlanCalendar({plans,logs,selectedDate,onSelectDate,onRecord,onSource}:{plans:JournalPlan[];logs:FoodLog[];selectedDate:string;onSelectDate:(date:string)=>void;onRecord:(plan:JournalPlan,meal:Meal,memberId:string)=>void;onSource:(cid:string,rid:string)=>void}){
 const [member,setMember]=useState('');
 const entries=useMemo(()=>plans.flatMap(plan=>{
  const revision=plan.context.revisions.find(revision=>revision.id===plan.revision_id)||plan.context.revisions[0];
  return (revision?.meals||[]).map(meal=>({plan,meal,date:plannedDate(plan.start_date,meal.day),memberIds:mealMembers(plan,meal).map(member=>member.id)}));
 }),[plans]);
 const members=useMemo(()=>{const map=new Map<string,string>();entries.forEach(entry=>mealMembers(entry.plan,entry.meal).forEach(member=>map.set(member.id,member.name)));return [...map].map(([id,name])=>({id,name}))},[entries]);
 const selectedMember=member===allMembers||members.some(item=>item.id===member)?member:members[0]?.id||allMembers;
 const memberName=selectedMember===allMembers?'全部成员合计':members.find(item=>item.id===selectedMember)?.name||'用餐成员';
 const visible=entries.filter(entry=>selectedMember===allMembers||entry.memberIds.includes(selectedMember));
 const groups=new Map<string,PlanEntry[]>();visible.forEach(entry=>groups.set(entry.date,[...(groups.get(entry.date)||[]),entry]));
 const kcal=(entry:PlanEntry):number|null=>{
  const revision=entry.plan.context.revisions.find(revision=>revision.id===entry.plan.revision_id)||entry.plan.context.revisions[0];
  const values=(selectedMember===allMembers?entry.memberIds:[selectedMember]).map(id=>revision?.audit.meal_nutrition?.[entry.meal.id]?.[id]?.[0]);
  return !values.length||values.some(value=>value==null||!Number.isFinite(value))?null:values.reduce<number>((sum,value)=>sum+value!,0);
 };
 const total=(rows:PlanEntry[])=>{const values=rows.map(kcal);return values.some(value=>value==null)?null:values.reduce<number>((sum,value)=>sum+value!,0)};
 const today=key(new Date()),selected=new Date(selectedDate+'T12:00:00'),year=selected.getFullYear(),month=selected.getMonth();
 const offset=(new Date(year,month,1,12).getDay()+6)%7,days=new Date(year,month+1,0,12).getDate(),cells=Math.ceil((offset+days)/7)*7;
 const monthPrefix=selectedDate.slice(0,7),monthEntries=visible.filter(entry=>entry.date.startsWith(monthPrefix)),monthDays=new Set(monthEntries.map(entry=>entry.date)).size;
 const dayEntries=[...(groups.get(selectedDate)||[])].sort((a,b)=>{const rank=(meal:Meal)=>{const index=mealOrder.indexOf(meal.meal_type);return index<0?mealOrder.length:index};return rank(a.meal)-rank(b.meal)});
 const dayPlans=new Set(dayEntries.map(entry=>entry.plan.id)).size;
 const sum=total(dayEntries);
 const recorded=(entry:PlanEntry,id:string)=>logs.some(log=>log.source_plan_id===entry.plan.id&&log.meal_id===entry.meal.id&&log.member_id===id);
 const changeMonth=(delta:number)=>onSelectDate(key(new Date(year,month+delta,1,12)));
 return <section className="food-calendar plan-calendar panel" aria-label="饮食计划日历">
  <div className="food-calendar-heading"><div><h2>我的饮食计划日历</h2><p>点击日期，查看当天菜单与食用状态。</p></div><span className="mini-badge">计划热量 · 不计入实际摄入</span></div>
  <div className="plan-calendar-member"><label>查看成员<select aria-label="查看计划成员" value={selectedMember} onChange={event=>setMember(event.target.value)}>{members.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}<option value={allMembers}>全部成员合计</option></select></label><span>热量口径：{memberName}</span></div>
  <div className="food-calendar-toolbar"><h3 aria-live="polite">{year} 年 {month+1} 月</h3><div className="food-calendar-controls"><button type="button" className="icon-btn" aria-label="上个月" onClick={()=>changeMonth(-1)}><ChevronLeft size={19}/></button><button type="button" className="food-calendar-today" onClick={()=>onSelectDate(today)}>今天</button><button type="button" className="icon-btn" aria-label="下个月" onClick={()=>changeMonth(1)}><ChevronRight size={19}/></button></div></div>
  <div className="food-calendar-weekdays" aria-hidden="true">{weekdays.map(day=><span key={day}>{day}</span>)}</div>
  <div className="food-calendar-grid" role="group" aria-label={year+'年'+(month+1)+'月，每日计划热量，单位千卡'}>{Array.from({length:cells},(_,index)=>{
   const day=index-offset+1;if(day<1||day>days)return <span className="food-calendar-spacer" key={'empty-'+index} aria-hidden="true"/>;
   const date=key(new Date(year,month,day,12)),rows=groups.get(date)||[],value=total(rows),isToday=date===today;
   return <button type="button" key={date} className={'food-calendar-day'+(rows.length?' has-records':'')+(date===selectedDate?' is-selected':'')+(isToday?' is-today':'')} aria-label={date+(isToday?'，今天':'')+'，'+(rows.length?rows.length+'餐计划，'+(value==null?'热量缺数据':format(value)+'千卡'):'无计划，0千卡')} aria-pressed={date===selectedDate} aria-current={isToday?'date':undefined} aria-controls="plan-calendar-detail" onClick={()=>onSelectDate(date)}><span className="food-calendar-day-number">{day}</span><span className="food-calendar-kcal">{value==null?'缺数据':format(value)}</span><span className="food-calendar-day-unit">kcal</span>{rows.length>0&&<span className="food-calendar-record-mark" aria-hidden="true"/>}</button>;
  })}</div>
  <div className="food-calendar-caption"><span>本月有计划 <strong>{monthDays}</strong> 天 · <strong>{monthEntries.length}</strong> 餐</span><span><i/>有饮食计划</span></div>
  <p className="food-calendar-note">无计划的日期显示 0；热量使用方案保存时的营养核算，缺失时显示“缺数据”。同一天多份计划合并展示并合计；确认实际食用后才纳入实际摄入统计。</p>
  <div className="food-calendar-detail" id="plan-calendar-detail" role="region" aria-label="当天饮食计划" aria-live="polite">
   <div className="food-calendar-detail-heading"><div><h3>{selected.toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long'})}{selectedDate===today&&<span>今天</span>}</h3><p>{dayEntries.length?dayPlans+' 份计划 · '+dayEntries.length+' 餐 · '+memberName:'当天尚无饮食计划'}</p></div><strong className="food-calendar-total">{sum==null?'缺数据':format(sum)}<small> kcal</small></strong></div>
   {dayEntries.length?<div className="plan-calendar-meals">{dayEntries.map(entry=>{
    const people=mealMembers(entry.plan,entry.meal).filter(item=>selectedMember===allMembers||item.id===selectedMember),value=kcal(entry),done=people.every(item=>recorded(entry,item.id));
    const target=people.find(item=>!recorded(entry,item.id))?.id||people[0]?.id;
    return <article className="planned-meal" key={entry.plan.id+':'+entry.meal.id}><div><span className="eyebrow">{entry.meal.meal_type} · {entry.plan.start_date} 起的计划</span><h3>{entry.meal.dishes.map(dish=>dish.name).join(' · ')}</h3><p className="plan-calendar-meal-kcal">计划热量 {value==null?'缺数据':format(value)+' kcal'}<span> · {memberName}</span></p><small>{people.map(item=>item.name+'：'+(recorded(entry,item.id)?'已记录':'待确认食用')).join(' · ')}</small><button type="button" className="text-button plan-calendar-source" onClick={()=>onSource(entry.plan.conversation_id,entry.plan.revision_id)}>查看来源对话</button></div><button type="button" className="secondary" disabled={done||!target} onClick={()=>target&&onRecord(entry.plan,entry.meal,target)}>{done?'已记录实际食用':'记录实际食用'}</button></article>;
   })}</div>:<div className="food-calendar-empty"><BookOpen size={26}/><p>{plans.length?'这一天还没有安排菜单':'还没有饮食计划'}</p><span>在智能膳食中生成菜单后，点击“加入饮食手记”，选择开始日期即可加入日历。</span></div>}
  </div>
 </section>;
}
