export class APIError extends Error {
 constructor(message:string,public status:number){super(message)}
}
const delay=(ms:number)=>new Promise(resolve=>setTimeout(resolve,ms));
export async function api<T>(path:string,body?:unknown,method?:string):Promise<T>{
 const verb=method||(body?'POST':'GET');
 // Only reads are safe to retry: a lost POST response may already have committed.
 for(let attempt=0;;attempt++){
  try{
   const response=await fetch('/api'+path,{method:verb,credentials:'same-origin',headers:body&&!(body instanceof FormData)?{'Content-Type':'application/json'}:{},body:body?body instanceof FormData?body:JSON.stringify(body):undefined});
   if(!response.ok){const error=await response.json().catch(()=>({detail:'请求失败，请重试'}));throw new APIError(typeof error.detail==='string'?error.detail:response.status===422?'请检查输入内容和数值范围':'请求失败，请重试',response.status)}
   return await response.json();
  }catch(error){
   const transient=error instanceof TypeError||error instanceof APIError&&[502,503,504].includes(error.status);
   if(verb==='GET'&&transient&&attempt<3){await delay(500*2**attempt);continue}
   if(error instanceof TypeError)throw new APIError('网络连接中断，请检查网络后重试；已提交的任务可能仍在处理。',0);
   throw error;
  }
 }
}
export type PlanJob={status:string;stage?:string;error?:string;result?:{reply:string}};
export async function waitForPlanJob(jobId:string,onStage:(stage:string)=>void):Promise<PlanJob>{
 const deadline=Date.now()+300000;
 while(Date.now()<deadline){
  await delay(1000);
  let job:PlanJob;
  try{job=await api<PlanJob>('/jobs/'+jobId)}catch(error){
   if(error instanceof APIError&&[0,502,503,504].includes(error.status)){onStage('网络暂时中断，正在重新连接；无需重复发送…');continue}
   throw error;
  }
  if(job.stage)onStage(job.stage);
  if(job.status==='failed')throw new APIError(job.error||'处理失败，原菜单保留',422);
  if(job.status==='completed')return job;
 }
 throw new Error('暂未取得处理结果，请刷新页面继续查看；无需重复发送。');
}
