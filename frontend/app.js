const API='/api/v1';
const state={access:null,refresh:null,user:null,orgs:[],org:null,docs:[],canManage:false,busy:false,askController:null,mode:'login'};let documentPollTimer=null;let refreshPromise=null;
const $=id=>document.getElementById(id);
const initialMessagesMarkup=$('messages').innerHTML;
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let toastTimer;
function toast(message){const el=$('toast');el.textContent=message;el.classList.add('show');clearTimeout(toastTimer);toastTimer=setTimeout(()=>el.classList.remove('show'),3200)}
function setError(id,msg){$(id).textContent=msg||''}
function assertArray(value,label){if(!Array.isArray(value))throw Error('Unexpected '+label+' response from server.');return value}
function assertObject(value,label){if(!value||typeof value!=='object'||Array.isArray(value))throw Error('Unexpected '+label+' response from server.');return value}
async function refreshSession(){if(!refreshPromise){const refreshToken=state.refresh;refreshPromise=(async()=>{let response;try{response=await fetch(API+'/auth/refresh',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({refresh_token:refreshToken})})}catch{const err=Error('Refresh network error');err.isNetwork=true;throw err}if(!response.ok)throw Error('Refresh failed');const ct=(response.headers.get('content-type')||'').toLowerCase();if(!ct.includes('application/json'))throw Error('Unexpected refresh response');let tokens;try{tokens=await response.json()}catch{throw Error('Invalid refresh response')}if(!tokens||typeof tokens.access_token!=='string'||typeof tokens.refresh_token!=='string')throw Error('Invalid refresh response');if(state.refresh===refreshToken){state.access=tokens.access_token;state.refresh=tokens.refresh_token}})().finally(()=>{refreshPromise=null})}return refreshPromise}
async function api(path,{method='GET',body,form,auth=true,headers={},retryRefresh=true,raw=false,signal}={}){const requestAccess=state.access;const h={...headers};if(body!==undefined)h['Content-Type']='application/json';if(auth&&state.access)h.Authorization='Bearer '+state.access;const response=await fetch(API+path,{method,headers:h,body:form??(body===undefined?undefined:JSON.stringify(body)),signal});if(response.status===401&&auth&&state.refresh&&retryRefresh){try{if(state.access===requestAccess)await refreshSession();if(!state.access)throw Error('No active session after refresh')}catch{signOut(false);throw Error('Your session expired. Please sign in again.')}return api(path,{method,body,form,auth,headers,retryRefresh:false,raw,signal})}if(response.status===401&&auth&&state.refresh&&!retryRefresh){signOut(false);throw Error('Your session expired. Please sign in again.')}if(!response.ok){let msg='Request failed ('+response.status+')';try{const d=await response.json();msg=typeof d.detail==='string'?d.detail:msg}catch{}throw Error(msg)}if(response.status===204)return null;if(raw)return response;const ct=(response.headers.get('content-type')||'').toLowerCase();if(!ct.includes('application/json'))throw Error('Unexpected server response ('+(ct||'missing content-type')+').');try{return await response.json()}catch{throw Error('Invalid JSON response from server.')}}
function showAuth(){ $('auth-screen').classList.remove('hidden');$('app-shell').classList.add('hidden')}
function showApp(){ $('auth-screen').classList.add('hidden');$('app-shell').classList.remove('hidden')}
function resetConversation(){
 const controller=state.askController;
 state.askController=null;
 state.busy=false;
 $('send').disabled=false;
 if(controller)controller.abort();
 $('messages').innerHTML=initialMessagesMarkup;
 bindSuggestions();
 showSources([]);
}
function authMode(mode){state.mode=mode;const reg=mode==='register';$('auth-title').textContent=reg?'Create your account':'Sign in';$('auth-subtitle').textContent=reg?'Set up your identity to create a organization-scoped workspace.':'Continue to your organization knowledge workspace.';$('name-wrap').classList.toggle('hidden',!reg);$('full-name').required=reg;$('password').autocomplete=reg?'new-password':'current-password';$('password').minLength=reg?8:1;$('auth-submit').innerHTML=reg?'Create account <span>↗</span>':'Continue <span>↗</span>';$('auth-switch-copy').textContent=reg?'Already have an account?':'New to NEXORA?';$('auth-switch').textContent=reg?'Sign in':'Create account';setError('auth-error','')}
$('auth-switch').addEventListener('click',()=>authMode(state.mode==='login'?'register':'login'));
$('auth-form').addEventListener('submit',async e=>{e.preventDefault();const button=$('auth-submit');button.disabled=true;setError('auth-error','');try{if(state.mode==='register'){await api('/auth/register',{method:'POST',auth:false,body:{email:$('email').value.trim(),full_name:$('full-name').value.trim(),password:$('password').value}});toast('Account created. Sign in to continue.');authMode('login')}else{const t=assertObject(await api('/auth/login',{method:'POST',auth:false,body:{email:$('email').value.trim(),password:$('password').value}}),'sign-in');if(typeof t.access_token!=='string'||typeof t.refresh_token!=='string')throw Error('Invalid sign-in response from server.');state.access=t.access_token;state.refresh=t.refresh_token;await boot()}}catch(err){setError('auth-error',err.message)}finally{button.disabled=false}});
function signOut(notify=true){resetConversation();if(documentPollTimer){clearTimeout(documentPollTimer);documentPollTimer=null}state.access=null;state.refresh=null;state.user=null;state.org=null;state.docs=[];state.canManage=false;showAuth();if(notify)toast('Signed out.')}
async function boot(){try{state.user=assertObject(await api('/auth/me'),'user profile');$('user-name').textContent=state.user.full_name||'Workspace user';$('user-email').textContent=state.user.email||'';$('user-avatar').textContent=(state.user.full_name||'N').trim().charAt(0).toUpperCase();showApp();await loadOrganizations()}catch(e){signOut(false);setError('auth-error',e.message)}}
async function loadOrganizations(){state.orgs=assertArray(await api('/organizations?limit=200&offset=0'),'workspace list');const select=$('org-select');select.replaceChildren(new Option('Choose workspace',''));state.orgs.forEach(o=>select.add(new Option(o.name+' · #'+o.id,String(o.id))));if(state.org&&state.orgs.some(o=>o.id===state.org.id))select.value=String(state.org.id);else if(state.orgs.length){state.org=state.orgs[0];select.value=String(state.org.id)}else state.org=null;await onOrgChanged()}
async function onOrgChanged(){resetConversation();const has=!!state.org;$('context-org').textContent=state.org?state.org.name:'Not selected';$('indexed-count').textContent='—';if(!has){state.docs=[];renderDocs();return}await loadDocuments()}
$('org-select').addEventListener('change',async e=>{state.org=state.orgs.find(o=>String(o.id)===e.target.value)||null;try{await onOrgChanged()}catch(err){toast(err.message)}});
$('new-org').addEventListener('click',()=>{$('org-dialog').showModal();$('org-name').focus()});
$('org-form').addEventListener('submit',async e=>{e.preventDefault();const name=$('org-name').value.trim();if(!name)return;try{const o=assertObject(await api('/organizations',{method:'POST',body:{name}}),'workspace');$('org-dialog').close();$('org-name').value='';await loadOrganizations();state.org=state.orgs.find(x=>x.id===o.id)||o;$('org-select').value=String(o.id);await onOrgChanged();toast('Workspace created.')}catch(err){toast(err.message)}});
function setView(view){document.querySelectorAll('.nav-item').forEach(b=>b.classList.toggle('active',b.dataset.view===view));$('chat-view').classList.toggle('hidden',view!=='chat');$('library-view').classList.toggle('hidden',view!=='library');$('page-name').textContent=view==='chat'?'Ask NEXORA':'Knowledge library';if(view==='library')loadDocuments().catch(e=>toast(e.message))}
document.querySelectorAll('.nav-item').forEach(b=>b.addEventListener('click',()=>setView(b.dataset.view)));
$('refresh').addEventListener('click',()=>loadOrganizations().then(()=>toast('Workspace refreshed.')).catch(e=>toast(e.message)));
$('reload-docs').addEventListener('click',()=>loadDocuments().catch(e=>toast(e.message)));
function scheduleDocumentPoll(){if(documentPollTimer){clearTimeout(documentPollTimer);documentPollTimer=null}if(!state.org||!state.docs.some(d=>d.status==='pending'||d.status==='processing'))return;const organizationId=state.org.id;documentPollTimer=setTimeout(async()=>{documentPollTimer=null;try{const docs=assertArray(await api('/organizations/'+organizationId+'/documents?limit=200&offset=0'),'document list');if(!state.org||state.org.id!==organizationId)return;state.docs=docs;renderDocs();scheduleDocumentPoll()}catch(error){if(state.org&&state.org.id===organizationId)scheduleDocumentPoll()}},3000)}async function loadDocuments(){if(documentPollTimer){clearTimeout(documentPollTimer);documentPollTimer=null}if(!state.org){state.docs=[];state.canManage=false;renderDocs();return}const organizationId=state.org.id;const userId=state.user.id;const [docsResult,membersResult]=await Promise.all([api('/organizations/'+organizationId+'/documents?limit=200&offset=0'),api('/organizations/'+organizationId+'/members?limit=200&offset=0')]);if(!state.org||state.org.id!==organizationId)return;const docs=assertArray(docsResult,'document list');const members=assertArray(membersResult,'member list');state.docs=docs;const ownMembership=members.find(m=>m.user_id===userId);state.canManage=!!ownMembership&&['owner','admin'].includes(ownMembership.role);renderDocs();scheduleDocumentPoll()}
function renderDocs(){const list=$('document-list');$('doc-count').textContent=state.docs.length;$('indexed-count').textContent=state.docs.filter(d=>d.status==='ready').length;$('doc-subtitle').textContent=state.docs.length+' files in this workspace';if(!state.org){list.innerHTML='<div class="empty-state">Create or select a workspace to manage documents.</div>';return}if(!state.docs.length){list.innerHTML='<div class="empty-state">No documents yet. Upload a PDF or DOCX to start building your knowledge base.</div>';return}list.replaceChildren();state.docs.forEach((d,i)=>{const row=document.createElement('div');row.className='document-row';row.style.animationDelay=(i*35)+'ms';const ext=(d.name.split('.').pop()||'FILE').toUpperCase();const meta=[d.file_size?formatBytes(d.file_size):null,d.page_count?d.page_count+' pages':null,'v'+d.version,d.status==='failed'&&d.failure_reason?d.failure_reason:null].filter(Boolean).join(' · ');row.innerHTML='<div class="file-icon">'+esc(ext.slice(0,4))+'</div><div><div class="doc-name" title="'+esc(d.name)+'">'+esc(d.name)+'</div><div class="doc-meta">'+esc(meta||'Uploaded document')+'</div></div><span class="status-pill '+esc(d.status)+'">'+esc(d.status)+'</span>';const actions=document.createElement('div');actions.className='doc-actions';if(state.canManage){if(d.status==='failed'){const retry=document.createElement('button');retry.type='button';retry.className='doc-action';retry.textContent='Retry';retry.title='Retry document processing';retry.addEventListener('click',()=>retryDocument(d));actions.append(retry)}const replace=document.createElement('button');replace.type='button';replace.className='doc-action';replace.textContent='Replace';replace.title='Upload a new version';replace.addEventListener('click',()=>chooseReplacement(d));const remove=document.createElement('button');remove.type='button';remove.className='doc-action danger';remove.textContent='Remove';remove.title='Delete document';remove.addEventListener('click',()=>deleteDocument(d));actions.append(replace,remove)}row.append(actions);list.append(row)})}
function formatBytes(n){if(n<1024)return n+' B';if(n<1048576)return (n/1024).toFixed(1)+' KB';return (n/1048576).toFixed(1)+' MB'}

function createUploadProgress(filename,onCancel=()=>{}){const wrap=document.createElement('div');wrap.className='upload-progress';wrap.setAttribute('role','status');const label=document.createElement('span');label.textContent='Uploading '+filename;const bar=document.createElement('progress');bar.max=100;bar.value=0;bar.setAttribute('aria-label','Upload progress for '+filename);const cancel=document.createElement('button');cancel.type='button';cancel.className='doc-action';cancel.textContent='Cancel';cancel.setAttribute('aria-label','Cancel upload of '+filename);cancel.addEventListener('click',()=>{cancel.disabled=true;cancel.textContent='Cancelling…';label.textContent='Cancelling upload of '+filename+'…';onCancel()});wrap.append(label,bar,cancel);drop.append(wrap);return{update(percent){bar.value=percent;label.textContent='Uploading '+filename+' · '+percent+'%'},remove(){wrap.remove()}}}
function sendUpload(path,form,onProgress,onRequest=()=>{}){return new Promise((resolve,reject)=>{const xhr=new XMLHttpRequest();xhr.open('POST',API+path);if(state.access)xhr.setRequestHeader('Authorization','Bearer '+state.access);xhr.upload.addEventListener('progress',event=>{if(event.lengthComputable)onProgress(Math.min(100,Math.round(event.loaded/event.total*100)))});xhr.addEventListener('load',()=>{let data=null;if(xhr.status>=200&&xhr.status<300){const ct=(xhr.getResponseHeader('content-type')||'').toLowerCase();if(!ct.includes('application/json')){reject(new Error('Unexpected upload response ('+(ct||'missing content-type')+').'));return}try{data=JSON.parse(xhr.responseText)}catch{reject(new Error('Invalid JSON response from server.'));return}if(!data||typeof data!=='object'||Array.isArray(data)){reject(new Error('Unexpected upload response from server.'));return}resolve(data);return}try{data=xhr.responseText?JSON.parse(xhr.responseText):null}catch{}const error=new Error(typeof data?.detail==='string'?data.detail:'Upload failed ('+xhr.status+')');error.status=xhr.status;reject(error)});xhr.addEventListener('error',()=>reject(new Error('Network error during upload.')));xhr.addEventListener('abort',()=>reject(new Error('Upload was cancelled.')));xhr.send(form);onRequest(xhr)})}
async function uploadWithProgress(path,form,onProgress,onRequest=()=>{}){const requestAccess=state.access;try{return await sendUpload(path,form,onProgress,onRequest)}catch(error){if(error.status!==401||!state.refresh)throw error;try{if(state.access===requestAccess)await refreshSession();if(!state.access)throw Error('No active session after refresh')}catch(refreshError){if(refreshError?.isNetwork)throw new Error('Could not refresh your session. Check your connection and try again.');signOut(false);throw new Error('Your session expired. Please sign in again.')}return sendUpload(path,form,onProgress,onRequest)}}
async function uploadFiles(files){if(!state.org){toast('Create or select a workspace first.');return}const organizationId=state.org.id;for(const file of files){const ext=file.name.toLowerCase().split('.').pop();if(!['pdf','docx'].includes(ext)){toast(file.name+': only PDF and DOCX are supported.');continue}if(file.size>10*1024*1024){toast(file.name+': file exceeds 10 MB.');continue}const form=new FormData();form.append('file',file);let activeRequest=null,cancelled=false;const progress=createUploadProgress(file.name,()=>{cancelled=true;activeRequest?.abort()});try{await uploadWithProgress('/organizations/'+organizationId+'/documents/upload',form,percent=>progress.update(percent),xhr=>{activeRequest=xhr;if(cancelled)xhr.abort()});progress.update(100);toast(file.name+' uploaded. Processing has started.')}catch(err){toast(file.name+': '+err.message+(cancelled?'':' Select the file again to retry.'));if(cancelled)break}finally{progress.remove()}}if(state.org&&state.org.id===organizationId)await loadDocuments()}
$('file-input').addEventListener('change',e=>{uploadFiles([...e.target.files]);e.target.value=''});
const drop=$('drop-zone');['dragenter','dragover'].forEach(n=>drop.addEventListener(n,e=>{e.preventDefault();drop.classList.add('drag')}));['dragleave','drop'].forEach(n=>drop.addEventListener(n,e=>{e.preventDefault();drop.classList.remove('drag')}));drop.addEventListener('drop',e=>uploadFiles([...e.dataTransfer.files]));
async function retryDocument(d){if(!state.canManage)return;try{await api('/organizations/'+state.org.id+'/documents/'+d.id,{method:'PATCH',body:{status:'pending'}});toast('Processing retry queued.');await loadDocuments()}catch(error){toast(error.message)}}
function chooseReplacement(d){if(!state.canManage)return;const input=document.createElement('input');input.type='file';input.accept='.pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document';input.addEventListener('change',async()=>{const file=input.files?.[0];if(!file)return;const ext=file.name.toLowerCase().split('.').pop();if(!['pdf','docx'].includes(ext)){toast('Only PDF and DOCX are supported.');return}if(file.size>10*1024*1024){toast('File exceeds 10 MB.');return}const form=new FormData();form.append('file',file);const organizationId=state.org.id;let activeRequest=null,cancelled=false;const progress=createUploadProgress(file.name,()=>{cancelled=true;activeRequest?.abort()});try{const updated=await uploadWithProgress('/organizations/'+organizationId+'/documents/'+d.id+'/versions',form,percent=>progress.update(percent),xhr=>{activeRequest=xhr;if(cancelled)xhr.abort()});progress.update(100);toast('Uploaded version '+updated.version+'. Processing has started.');if(state.org&&state.org.id===organizationId)await loadDocuments()}catch(error){toast(error.message+(cancelled?'':' Select the file again to retry.'))}finally{progress.remove()}});input.click()}
async function deleteDocument(d){if(!confirm('Remove “'+d.name+'” and its indexed chunks from this workspace?'))return;try{await api('/organizations/'+state.org.id+'/documents/'+d.id,{method:'DELETE'});toast('Document removed.');await loadDocuments()}catch(e){toast(e.message)}}
function addMessage(role,text){const wrap=document.createElement('div');wrap.className='message '+role;const label=document.createElement('div');label.className='message-role';label.textContent=role==='user'?'YOU':'NEXORA';const body=document.createElement('div');body.className='message-body';body.textContent=text;wrap.append(label,body);$('messages').append(wrap);$('messages').scrollTop=$('messages').scrollHeight;return body}
async function openSource(source){try{const chunk=assertObject(await api('/organizations/'+state.org.id+'/documents/'+source.document_id+'/chunks/'+source.chunk_id),'source passage');$('source-heading').textContent=source.document_name||('Document '+source.document_id);$('source-details').textContent='Chunk '+chunk.chunk_index+(chunk.page_start?' · Page '+chunk.page_start+(chunk.page_end&&chunk.page_end!==chunk.page_start?'–'+chunk.page_end:''):'');$('source-content').textContent=chunk.text;$('source-dialog').showModal()}catch(error){toast(error.message)}}
function showSources(sources){const panel=$('sources');panel.replaceChildren();$('context-empty').classList.toggle('hidden',sources.length>0);sources.forEach((s,i)=>{const card=document.createElement('div');card.className='source-card';const title=document.createElement('div');title.className='source-title';title.textContent='['+s.citation_index+'] '+(s.document_name||('Document '+s.document_id));const meta=document.createElement('div');meta.className='source-meta';meta.textContent='CHUNK '+s.chunk_index+(s.page_start?' · PAGE '+s.page_start+(s.page_end&&s.page_end!==s.page_start?'–'+s.page_end:''):'');const score=document.createElement('div');score.className='source-score';score.textContent='Relevance score · '+Number(s.score).toFixed(4);const open=document.createElement('button');open.type='button';open.className='source-open';open.textContent='Open cited passage ↗';open.addEventListener('click',()=>openSource(s));card.append(title,meta,score,open);panel.append(card)})}
function parseSSE(buffer,handler){const blocks=buffer.split(/\r?\n\r?\n/);const rest=blocks.pop();for(const block of blocks){let event='message',data=[];for(const line of block.split(/\r?\n/)){if(line.startsWith('event:'))event=line.slice(6).trim();if(line.startsWith('data:'))data.push(line.slice(5).replace(/^ /,''))}if(data.length){handler(event,JSON.parse(data.join('\n')))}}return rest}
async function ask(question){
 if(!state.org){toast('Choose a workspace before asking a question.');return}
 if(state.busy)return;
 const controller=new AbortController();
 state.askController=controller;
 state.busy=true;
 $('send').disabled=true;
 addMessage('user',question);
 const answer=addMessage('assistant','');
 answer.textContent='Retrieving relevant context…';
 showSources([]);
 let activeReader=null;
 try{
  const response=await api('/organizations/'+state.org.id+'/query/stream',{method:'POST',body:{question},raw:true,signal:controller.signal});
  const ct=(response.headers.get('content-type')||'').toLowerCase();
  if(!ct.includes('text/event-stream'))throw Error('Unexpected streaming response ('+(ct||'missing content-type')+').');
  if(!response.body)throw Error('Streaming is not supported by this connection.');
  const reader=response.body.getReader();
  activeReader=reader;
  const decoder=new TextDecoder();
  let buffer='',receivedToken=false,receivedDone=false;
  const handleEvent=(event,data)=>{
   if(event==='token'){
    if(!receivedToken){answer.textContent='';receivedToken=true}
    answer.textContent+=data.delta;
    $('messages').scrollTop=$('messages').scrollHeight;
   }else if(event==='done'){
    receivedDone=true;
    answer.textContent=data.answer||answer.textContent;
    showSources(Array.isArray(data.sources)?data.sources:[]);
    if(data.timing)toast('Answered in '+Math.round(data.timing.total_ms)+' ms');
   }else if(event==='error'){
    throw Error(data.detail||'Generation failed');
   }
  };
  while(true){
   const {value,done}=await reader.read();
   if(done)break;
   buffer+=decoder.decode(value,{stream:true});
   buffer=parseSSE(buffer,handleEvent);
  }
  buffer+=decoder.decode();
  buffer=parseSSE(buffer+'\n\n',handleEvent);
  if(!receivedDone)answer.textContent=receivedToken?'The answer stream ended before completion. Please try again.':'No answer was returned. Check the selected workspace and document processing status.';
 }catch(error){
  if(activeReader){
   try{await activeReader.cancel()}catch{}
  }
  if(state.askController===controller){
   answer.textContent='I could not complete that request. '+error.message;
   toast(error.message);
  }
 }finally{
  if(state.askController===controller){
   state.askController=null;
   state.busy=false;
   $('send').disabled=false;
   $('question').focus();
  }
 }
}
$('ask-form').addEventListener('submit',e=>{e.preventDefault();const q=$('question').value.trim();if(!q)return;$('question').value='';ask(q)});$('question').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();$('ask-form').requestSubmit()}});
function bindSuggestions(){document.querySelectorAll('.suggestion').forEach(b=>b.addEventListener('click',()=>{if(!state.org){toast('Choose a workspace first.');return}$('question').value=b.textContent;ask($('question').value);$('question').value=''}))}
bindSuggestions();
$('logout').addEventListener('click',async()=>{try{if(state.refresh)await api('/auth/logout',{method:'POST',body:{refresh_token:state.refresh}})}catch{}signOut()});
$('source-close').addEventListener('click',()=>$('source-dialog').close());
showAuth()
