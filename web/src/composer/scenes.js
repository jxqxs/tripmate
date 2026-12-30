// Book JSON only supplies finite choices. The application owns all coordinates and photo bindings.
(function(C,J){
  'use strict';
  const trio=[
    ['head','head','index',57,43,960,125,0],
    ['hero','hero','polaroid',62,208,423,355,-4],
    ['copy1','first','pencil',537,243,482,252,1.1],
    ['copy2','first','letter',65,610,466,317,-1.8],
    ['near','near','postcard',561,550,451,368,3.8],
    ['copy3','first','memo',515,1010,493,289,1.3],
    ['roll','roll','collage',82,986,371,298,-3.6],
    ['mark','decor','stamp',354,1214,154,154,-15],
    ['spark','decor','stars',944,928,85,65,-6]
  ];
  const solo=[
    ['head','head','press',68,53,943,142,0],
    ['hero','hero','postcard',63,245,957,624,-2.2],
    ['copy1','first','letter',162,937,848,273,.4],
    ['pass','pass','stub',103,1219,512,173,-4],
    ['mark','decor','sticker',765,1181,262,186,8],
    ['seal','decor','stamp',849,778,180,180,10],
    ['strip','decor','tape',65,237,229,63,-15],
    ['spark','decor','stars',658,1234,98,76,-18]
  ];
  const frames=['collage','portrait','polaroid','postcard','magazine'];
  const motifs=['river','coffee','street','night','tree','book'];
  const styles=['pencil','letter','column','memo'];
  const headers=['script','press','index'];
  const capacity={solo:1,walk:2,mail:2,archive:2,transit:2,folio:2,negative:2,trio:3};
  function clip(str,n){return Array.from(String(str||'')).slice(0,n).join('')}
  function shown(section){
    if(section.showPolished)return {heading:section.title,body:section.content};
    return {heading:section.title,body:section.originalText||section.content};
  }
  function canScene(page){
    return !!(page&&page.plan&&capacity[page.plan]=== (page.sections||[]).length);
  }
  function scene(page){
    if(!canScene(page))throw Error('这一页还不是整页构图');
    if(!J.getPack(page.pack))throw Error('未知素材包');
    const layout=page.plan;
    const alt=layout==='solo'?solo:layout==='trio'?trio:null;
    const blocks=alt?alt.map(([id,kind,style,x,y,w,h,a])=>({id,kind,style,x,y,w,h,a})):C.blank(layout).blocks;
    const photos=[],groups={hero:[],near:[],roll:[]};
    const block=(id)=>blocks.find(b=>b.id===id);
    const header=headers.includes(page.header)?page.header:'script';
    block('head').style=header;
    const add=(section,key,group,photoId,hint)=>{
      const id=section.id+'-'+key;
      groups[group].push(photos.length);
      photos.push({
        id:photoId||id,
        hint:hint||clip(section.caption||section.title||page.place||'这一段',12),
        motif:motifs.includes(section.motif)?section.motif:'street',
        crop:J.normalizeCrop(section.crop),
        section:section.id
      });
    };
    page.sections.forEach((section,i)=>{
      const copy=block(alt?'copy'+(i+1):i?'last':'first');
      const view=shown(section);
      copy.section={heading:clip(view.heading,8),body:clip(view.body,80)};
      copy.style=styles.includes(section.style)?section.style:(i?'letter':'pencil');
      const group=['hero','near','roll'][i];
      block(group).style=frames.includes(section.frame)?section.frame:['collage','polaroid','postcard'][i]||'collage';
      const hints=Array.isArray(section.hints)?section.hints.filter(Boolean):[];
      const ids=Array.isArray(section.photoIds)?section.photoIds.filter(Boolean):[];
      if(ids.length){
        ids.forEach((photoId,k)=>add(section,k,group,photoId,hints[k]||''));
      }else{
        add(section,0,group,'',hints[0]||clip(section.caption||section.title||page.place||'这一段',12));
        if(!alt&&hints.length===2)add(section,1,'roll','',hints[1]);
      }
    });
    const stops=(page.sections.map(s=>clip(s.title||'',6)).filter(Boolean)).slice(0,3);
    while(stops.length<3)stops.push('');
    return {
      version:3,
      plan:layout,
      pack:page.pack,
      title:clip(page.pageTitle||'这一页',12),
      place:clip(page.place||'',12),
      date:clip(page.date||'',10),
      stops,
      blocks,
      photos,
      groups,
      sections:page.sections
    };
  }
  function imagesOf(model,images){
    return model.photos.map(photo=>photo.id&&images[photo.id]?images[photo.id]:null);
  }
  function render(canvas,page,images={},options={}){
    const model=scene(page);
    const result=C.draw(canvas,model,imagesOf(model,images),options);
    result.slots.forEach(slot=>{
      const photo=model.photos[slot.index];
      slot.key=photo.id;
      slot.hint=photo.hint;
      slot.section=photo.section;
      slot.filled=!!(photo.id&&images[photo.id]);
    });
    result.model=model;
    return result;
  }
  function hit(page,x,y){
    if(!canScene(page))return null;
    const model=scene(page);
    const canvas=typeof document!=='undefined'?document.createElement('canvas'):null;
    if(!canvas)return page.sections[0]?.id||null;
    const result=C.draw(canvas,model,model.photos.map(()=>null),{scale:1,print:true});
    const picked=C.pick(result,x,y);
    if(!picked)return null;
    if(picked.index>=0)return model.photos[picked.index]?.section||null;
    const block=model.blocks.find(item=>item.id===picked.id);
    if(block&&/^copy\d$/.test(block.id))return page.sections[Number(block.id.slice(4))-1]?.id||null;
    if(block&&block.id==='first')return page.sections[0]?.id||null;
    if(block&&block.id==='last')return page.sections[1]?.id||null;
    if(block&&['hero','near','roll'].includes(block.kind)){
      const index=['hero','near','roll'].indexOf(block.kind);
      return page.sections[index]?.id||null;
    }
    return page.sections[0]?.id||null;
  }
  Object.assign(C,{scene,render,canScene,hitScene:hit,solo,trio});
})(globalThis.TripComposer,globalThis.TripJournal);
